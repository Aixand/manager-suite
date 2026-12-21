from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from work_manager.access_admin import AccessAdmin, open_access_admin
from work_manager.application import ErrorCode, WorkManager, WorkManagerError
from work_manager.application.access import Capability, CredentialInfo, IssuedCredential
from work_manager.application.context import DEFAULT_MAX_BATCH_SIZE
from work_manager.config import database_url
from work_manager.persistence.database import SqlAlchemyStorage, create_database_engine
from work_manager.persistence.installation_backup import InstallationAdmin

__version__ = "0.1.0a1"

__all__ = [
    "__version__",
    "AccessAdmin",
    "Capability",
    "CredentialInfo",
    "ErrorCode",
    "InstallationAdmin",
    "IssuedCredential",
    "WorkManager",
    "WorkManagerError",
    "open_access_admin",
    "open_work_manager",
]


@contextmanager
def open_work_manager(
    database: str | Path | None = None,
    *,
    max_batch_size: int = DEFAULT_MAX_BATCH_SIZE,
) -> Generator[WorkManager, None, None]:
    """Open a local database for standalone programmatic use."""
    engine = create_database_engine(database_url(database))
    try:
        yield WorkManager(SqlAlchemyStorage(engine), max_batch_size=max_batch_size)
    finally:
        engine.dispose()
