from collections.abc import Generator
from contextlib import contextmanager
from typing import cast
from uuid import UUID

from work_manager.application.errors import ErrorCode, WorkManagerError


@contextmanager
def batch_command(index: int) -> Generator[None, None, None]:
    try:
        yield
    except WorkManagerError as exc:
        raise WorkManagerError(
            ErrorCode.BATCH_OPERATION_FAILED,
            "A batch command failed",
            {
                "index": index,
                "error_code": exc.code.value,
                "message": exc.message,
                "details": exc.details,
            },
        ) from exc


def check_batch_size(values: object, limit: int) -> None:
    if not isinstance(values, list) or not values:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "Provide a nonempty list of commands"
        )
    count = len(cast(list[object], values))
    if count > limit:
        raise WorkManagerError(
            ErrorCode.BATCH_LIMIT_EXCEEDED,
            "Batch exceeds its configured limit",
            {"limit": limit, "count": count},
        )


def ensure_batch_scope(scope: UUID, command_scope: UUID | None) -> None:
    if command_scope is not None and command_scope != scope:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_MISMATCH, "All batch entries must use one workspace"
        )
