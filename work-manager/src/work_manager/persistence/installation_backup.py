import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from hashlib import file_digest
from importlib.metadata import version
from os import link
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.backup import BackupManifest, RecoveryValidationResult
from work_manager.core.shared import utc_now
from work_manager.persistence.database import create_database_engine
from work_manager.persistence.models import WorkspaceRow
from work_manager.persistence.repository import SqlAlchemyWorkRepository

_MANIFEST = "manifest.json"
_DATABASE = "installation.sqlite3"


def _open_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only = ON")
    connection.execute("PRAGMA trusted_schema = OFF")
    return connection


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _revision(db: sqlite3.Connection) -> str:
    revisions = db.execute("SELECT version_num FROM alembic_version").fetchall()
    if len(revisions) != 1 or not isinstance(value := revisions[0][0], str):
        raise WorkManagerError(
            ErrorCode.BACKUP_VERSION_UNSUPPORTED,
            "Database migration state is unsupported",
        )
    return value


def _generation(db: sqlite3.Connection) -> UUID:
    row = db.execute("SELECT generation FROM event_stream WHERE id = 1").fetchone()
    if row is None or not isinstance(row[0], str):
        raise WorkManagerError(
            ErrorCode.BACKUP_INTEGRITY_ERROR, "Event stream generation is missing"
        )
    return UUID(row[0])


def _check_revision(revision: str) -> None:
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    if revision != ScriptDirectory.from_config(config).get_current_head():
        raise WorkManagerError(
            ErrorCode.BACKUP_VERSION_UNSUPPORTED,
            "Backup requires a different Work Manager migration revision",
        )


def _audit(path: Path) -> tuple[int, int]:
    with closing(_open_readonly(path)) as db:
        if db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
            raise WorkManagerError(
                ErrorCode.BACKUP_INTEGRITY_ERROR, "SQLite integrity check failed"
            )
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise WorkManagerError(
                ErrorCode.RECOVERY_VALIDATION_FAILED,
                "Backup has invalid canonical references",
            )
        if (
            db.execute(
                "SELECT 1 FROM event_outbox AS e JOIN history_operations AS h "
                "ON h.id = e.operation_id "
                "WHERE e.workspace_id != h.workspace_id LIMIT 1"
            ).fetchone()
            is not None
        ):
            raise WorkManagerError(
                ErrorCode.RECOVERY_VALIDATION_FAILED,
                "Backup contains a cross-workspace event operation",
            )
        if db.execute(
            "SELECT COUNT(*) FROM event_stream WHERE id = 1 AND length(cursor_key) = 32"
        ).fetchone() != (1,):
            raise WorkManagerError(
                ErrorCode.RECOVERY_VALIDATION_FAILED,
                "Backup event stream configuration is invalid",
            )
        (count,) = db.execute("SELECT COUNT(*) FROM event_outbox").fetchone()
        if not isinstance(count, int):
            raise WorkManagerError(
                ErrorCode.BACKUP_INTEGRITY_ERROR, "Stored event count is invalid"
            )

    engine = create_database_engine(
        URL.create(
            "sqlite",
            database=path.resolve().as_uri(),
            query={"mode": "ro", "uri": "true"},
        )
    )
    try:
        with Session(engine) as session, session.begin():
            repo = SqlAlchemyWorkRepository(session)
            scopes = tuple(
                session.scalars(select(WorkspaceRow.id).order_by(WorkspaceRow.id))
            )
            if any(not repo.audit_history(scope, 1).valid for scope in scopes):
                raise WorkManagerError(
                    ErrorCode.RECOVERY_VALIDATION_FAILED,
                    "Backup history integrity check failed",
                )
            return len(scopes), count
    finally:
        engine.dispose()


def _validate(manifest: BackupManifest, database: Path) -> RecoveryValidationResult:
    _check_revision(manifest.migration_revision)
    if (
        database.stat().st_size != manifest.size_bytes
        or _digest(database) != manifest.sha256
    ):
        raise WorkManagerError(
            ErrorCode.BACKUP_INTEGRITY_ERROR, "Backup size or checksum does not match"
        )
    with closing(_open_readonly(database)) as db:
        if (
            _revision(db) != manifest.migration_revision
            or _generation(db) != manifest.stream_generation
        ):
            raise WorkManagerError(
                ErrorCode.BACKUP_INTEGRITY_ERROR,
                "Backup metadata does not match the database",
            )
    workspaces, events = _audit(database)
    return RecoveryValidationResult(manifest, workspaces, events)


class InstallationAdmin:
    """Administrative operations for an explicitly selected local installation."""

    def __init__(self, database: Path) -> None:
        self._database = database.resolve()

    def create_backup(self, destination: Path) -> BackupManifest:
        try:
            destination.mkdir(mode=0o700)
        except OSError as exc:
            raise WorkManagerError(
                ErrorCode.RECOVERY_TARGET_UNAVAILABLE,
                "Backup destination must be a new directory",
            ) from exc
        database = destination / _DATABASE
        manifest_path = destination / _MANIFEST
        try:
            with (
                closing(_open_readonly(self._database)) as source,
                closing(sqlite3.connect(database)) as backup,
            ):
                source.backup(backup)
                backup.execute("PRAGMA journal_mode = DELETE").fetchone()
                revision = _revision(backup)
                generation = _generation(backup)
            manifest = BackupManifest(
                backup_id=uuid4(),
                created_at=utc_now(),
                producer_version=version("aixand-work-manager"),
                sqlite_version=sqlite3.sqlite_version,
                migration_revision=revision,
                size_bytes=database.stat().st_size,
                sha256=_digest(database),
                stream_generation=generation,
            )
            _validate(manifest, database)
            with manifest_path.open("x", encoding="utf-8") as stream:
                stream.write(manifest.model_dump_json(indent=2) + "\n")
            return manifest
        except (OSError, sqlite3.Error, ValueError, WorkManagerError) as exc:
            manifest_path.unlink(missing_ok=True)
            database.unlink(missing_ok=True)
            destination.rmdir()
            if isinstance(exc, WorkManagerError):
                raise
            raise WorkManagerError(
                ErrorCode.BACKUP_INTEGRITY_ERROR, "Installation backup failed"
            ) from exc

    def inspect_backup(self, package: Path) -> BackupManifest:
        try:
            with (package / _MANIFEST).open("rb") as stream:
                payload = stream.read(16_385)
            if len(payload) > 16_384:
                raise ValueError("Backup manifest exceeds its size limit")
            return BackupManifest.model_validate_json(payload)
        except FileNotFoundError as exc:
            raise WorkManagerError(
                ErrorCode.BACKUP_NOT_FOUND, "Backup is unavailable"
            ) from exc
        except (OSError, ValueError, ValidationError) as exc:
            raise WorkManagerError(
                ErrorCode.BACKUP_INTEGRITY_ERROR, "Backup manifest is invalid"
            ) from exc

    def validate_backup(self, package: Path) -> RecoveryValidationResult:
        manifest = self.inspect_backup(package)
        try:
            return _validate(manifest, package / _DATABASE)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise WorkManagerError(
                ErrorCode.BACKUP_INTEGRITY_ERROR, "Backup database is unreadable"
            ) from exc

    def restore_backup(self, package: Path, target: Path) -> RecoveryValidationResult:
        manifest = self.inspect_backup(package)
        if target.resolve() == self._database or target.exists() or target.is_symlink():
            raise WorkManagerError(
                ErrorCode.RECOVERY_TARGET_UNAVAILABLE,
                "Recovery requires a new database path",
            )
        try:
            with TemporaryDirectory(
                prefix=".work-manager-recovery-", dir=target.parent
            ) as temporary:
                database = Path(temporary) / _DATABASE
                shutil.copyfile(package / _DATABASE, database)
                database.chmod(0o600)
                validated = _validate(manifest, database)
                generation = uuid4()
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("PRAGMA journal_mode = DELETE").fetchone()
                    db.execute(
                        "UPDATE event_stream SET generation = ? WHERE id = 1",
                        (generation.hex,),
                    )
                # Publish only a fully validated staged database. link is exclusive
                # even if another process creates the requested target meanwhile.
                link(database, target)
                return replace(validated, restored_stream_generation=generation)
        except FileExistsError as exc:
            raise WorkManagerError(
                ErrorCode.RECOVERY_TARGET_UNAVAILABLE, "Recovery target already exists"
            ) from exc
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise WorkManagerError(
                ErrorCode.RECOVERY_VALIDATION_FAILED, "Backup could not be restored"
            ) from exc
