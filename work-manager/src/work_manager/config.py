from os import environ
from pathlib import Path

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from work_manager.application.errors import ErrorCode, WorkManagerError


def database_url(database: str | Path | None = None) -> URL:
    if database is None:
        database = environ.get("WORK_MANAGER_DATABASE_URL", "work-manager.db")
    if isinstance(database, str) and "://" in database:
        try:
            return make_url(database)
        except ArgumentError as exc:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Invalid database URL"
            ) from exc
    return URL.create("sqlite", database=str(database))
