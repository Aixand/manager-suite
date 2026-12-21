from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED

from sqlalchemy.exc import DBAPIError

from work_manager.application.errors import ErrorCode, WorkManagerError


def storage_error(exc: Exception) -> WorkManagerError:
    if isinstance(exc, DBAPIError):
        code = getattr(exc.orig, "sqlite_errorcode", None)
        if isinstance(code, int) and code & 0xFF in {SQLITE_BUSY, SQLITE_LOCKED}:
            return WorkManagerError(
                ErrorCode.PERSISTENCE_ERROR, "Database is busy", {"retryable": True}
            )
    return WorkManagerError(ErrorCode.PERSISTENCE_ERROR, "Storage operation failed")
