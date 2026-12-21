from uuid import UUID

from pydantic import JsonValue as PublicJsonValue
from pydantic import TypeAdapter, ValidationError
from typing_extensions import TypedDict

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.shared import JsonObject, JsonValue


class ErrorDetails(TypedDict):
    code: str
    message: str
    details: dict[str, PublicJsonValue]
    request_id: str
    retryable: bool


class ErrorResponse(TypedDict):
    error: ErrorDetails


class RemoteError(Exception):
    """A structured application failure returned by the remote installation."""

    def __init__(self, status_code: int, error: ErrorDetails) -> None:
        super().__init__(error["message"])
        self.status_code = status_code
        self.code = error["code"]
        self.details = error["details"]
        self.request_id = error["request_id"]
        self.retryable = error["retryable"]


ERROR_RESPONSE = TypeAdapter(ErrorResponse)
CORRELATION_PATTERN = r"^[A-Za-z0-9_-]{1,255}$"
AUTH_ERRORS = frozenset(
    {
        ErrorCode.AUTHENTICATION_REQUIRED,
        ErrorCode.INVALID_CREDENTIAL,
        ErrorCode.CREDENTIAL_EXPIRED,
        ErrorCode.CREDENTIAL_REVOKED,
    }
)
ACCESS_ERRORS = frozenset(
    {
        ErrorCode.ACCESS_DENIED,
        ErrorCode.WORKSPACE_ACCESS_DENIED,
        ErrorCode.CAPABILITY_REQUIRED,
        ErrorCode.ACTOR_MAPPING_REQUIRED,
    }
)

_STATUS = {
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.CONFLICTING_PRECONDITIONS: 400,
    ErrorCode.RESOURCE_NOT_FOUND: 404,
    ErrorCode.PRECONDITION_FAILED: 412,
    ErrorCode.PRECONDITION_REQUIRED: 428,
    ErrorCode.REQUEST_PAYLOAD_TOO_LARGE: 413,
    ErrorCode.PACKAGE_LIMIT_EXCEEDED: 413,
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ErrorCode.REQUEST_LIMIT_EXCEEDED: 429,
    ErrorCode.PERSISTENCE_NOT_READY: 503,
    ErrorCode.SERVICE_UNAVAILABLE: 503,
    ErrorCode.INTERNAL_ERROR: 500,
}
_CONFLICTS = frozenset(
    {
        ErrorCode.IMPORT_PLAN_STALE,
        ErrorCode.STALE_CURSOR,
        ErrorCode.EVENT_STREAM_GENERATION_MISMATCH,
        ErrorCode.EVENT_CURSOR_EXPIRED,
        ErrorCode.SUBSCRIPTION_INACTIVE,
        ErrorCode.DEPENDENCY_CYCLE,
        ErrorCode.DEFINITION_REVISION_MISMATCH,
    }
)


def error_status(error: WorkManagerError, *, http_precondition: bool = False) -> int:
    code = error.code
    if code in AUTH_ERRORS:
        return 401
    if code in ACCESS_ERRORS:
        return 403
    if http_precondition and code in (
        ErrorCode.VERSION_CONFLICT,
        ErrorCode.SUBSCRIPTION_VERSION_CONFLICT,
    ):
        return 412
    if code is ErrorCode.PERSISTENCE_ERROR:
        return 503 if (error.details or {}).get("retryable") is True else 500
    if code in _STATUS:
        return _STATUS[code]
    if code.value.endswith(("_NOT_FOUND", "_UNAVAILABLE")):
        return 404
    if code in _CONFLICTS or code.value.endswith(("_CONFLICT", "_ALREADY_EXISTS")):
        return 409
    return 422


def _validation_details(error: ValidationError) -> list[JsonValue]:
    return [
        {"location": [str(part) for part in value["loc"]], "type": value["type"]}
        for value in error.errors(
            include_input=False, include_context=False, include_url=False
        )[:25]
    ]


def validation_error(error: ValidationError) -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.VALIDATION_ERROR,
        "Request validation failed",
        {"errors": _validation_details(error)},
    )


_DETAIL_FIELDS = frozenset(
    {
        "expected",
        "actual",
        "expected_version",
        "current_version",
        "limit",
        "index",
        "error_code",
        "field",
        "path",
        "retryable",
    }
)


def public_error(error: WorkManagerError, request_id: UUID) -> ErrorResponse:
    status = error_status(error)
    supplied = error.details or {}
    details: JsonObject = {
        key: value
        for key, value in supplied.items()
        if key in _DETAIL_FIELDS
        and (
            value is None
            or isinstance(value, (int, bool))
            or (isinstance(value, str) and len(value) <= 200)
        )
    }
    if isinstance(errors := supplied.get("errors"), list):
        locations: list[JsonValue] = []
        for entry in errors[:25]:
            if isinstance(entry, dict) and isinstance(
                location := entry.get("location"), list
            ):
                path: list[JsonValue] = [
                    str(part)[:80]
                    for part in location[:12]
                    if isinstance(part, (str, int))
                ]
                locations.append(
                    {"location": path, "type": str(entry.get("type", "invalid"))[:80]}
                )
        details["errors"] = locations
    if status >= 500:
        details.clear()
    return ERROR_RESPONSE.validate_python(
        {
            "error": {
                "code": error.code.value,
                "message": "The operation could not be completed"
                if status >= 500
                else error.message,
                "details": details,
                "request_id": str(request_id),
                "retryable": supplied.get("retryable") is True
                or error.code is ErrorCode.REQUEST_LIMIT_EXCEEDED,
            }
        }
    )
