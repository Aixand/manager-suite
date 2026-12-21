from collections.abc import Generator
from contextlib import contextmanager
from sqlite3 import Connection as SQLiteConnection
from threading import Lock

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import WorkRepository
from work_manager.persistence.errors import storage_error
from work_manager.persistence.repository import SqlAlchemyWorkRepository

# Alembic uses process-global context proxies while running migration scripts.
_MIGRATION_LOCK = Lock()


def migration_config() -> Config:
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    return config


def _configure_sqlite(connection: SQLiteConnection, _: object) -> None:
    # SQLAlchemy controls BEGIN for read snapshots, writes and migration DDL.
    connection.isolation_level = None
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute("PRAGMA busy_timeout = 5000")
    finally:
        cursor.close()


def _begin(connection: Connection) -> None:
    if connection.get_execution_options().get("work_manager_write"):
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        connection.exec_driver_sql("BEGIN")


def create_database_engine(url: URL) -> Engine:
    if url.drivername not in {"sqlite", "sqlite+pysqlite"}:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "This release requires a SQLite database"
        )
    engine = create_engine(url)
    event.listen(engine, "connect", _configure_sqlite)
    event.listen(engine, "begin", _begin)
    return engine


class SqlAlchemyStorage:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def ready(self) -> bool:
        try:
            head = ScriptDirectory.from_config(migration_config()).get_current_head()
            with self._engine.connect() as connection, connection.begin():
                versions = (
                    connection.exec_driver_sql(
                        "SELECT version_num FROM alembic_version"
                    )
                    .scalars()
                    .all()
                )
                initialized = connection.exec_driver_sql(
                    "SELECT 1 FROM installation WHERE id = 1"
                ).scalar()
                return versions == [head] and initialized == 1
        except (SQLAlchemyError, CommandError):
            return False

    @contextmanager
    def initialize(self) -> Generator[WorkRepository, None, None]:
        config = migration_config()
        try:
            with (
                _MIGRATION_LOCK,
                self._engine.connect().execution_options(
                    work_manager_write=True
                ) as connection,
                connection.begin(),
            ):
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
                with Session(connection) as session, session.begin():
                    repository = SqlAlchemyWorkRepository(session)
                    yield repository
                    repository.assert_history_recorded()
        except (SQLAlchemyError, CommandError, ValidationError) as exc:
            raise storage_error(exc) from exc

    @contextmanager
    def transaction(
        self, *, write: bool = False
    ) -> Generator[SqlAlchemyWorkRepository, None, None]:
        try:
            with (
                self._engine.connect().execution_options(
                    work_manager_write=write
                ) as connection,
                Session(connection) as session,
                session.begin(),
            ):
                session.connection()
                repository = SqlAlchemyWorkRepository(session)
                yield repository
                repository.assert_history_recorded()
        except (SQLAlchemyError, ValidationError) as exc:
            raise storage_error(exc) from exc
