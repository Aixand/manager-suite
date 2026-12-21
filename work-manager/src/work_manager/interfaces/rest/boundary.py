from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from re import compile as compile_pattern
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, Header, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from work_manager.application.access import Capability, RequestContext
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.shared import new_id
from work_manager.interfaces.contracts import CORRELATION_PATTERN, ErrorResponse
from work_manager.interfaces.execution import AuthorizedApplication, PublicApplication
from work_manager.interfaces.settings import ServerSettings

BEARER = HTTPBearer(
    scheme_name="WorkManagerBearer",
    description="A Work Manager credential issued by the installation administrator.",
    auto_error=False,
)
VERSION_HEADER = Annotated[
    str | None,
    Header(
        alias="If-Match",
        max_length=24,
        description='Strong resource ETag, such as "3".',
    ),
]
IDEMPOTENCY_HEADER = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        description="Retry key scoped to the caller, workspace, and operation.",
    ),
]
_VERSION = compile_pattern(r'"([1-9][0-9]{0,18})"')
READ = frozenset({Capability.READ})
WRITE = frozenset({Capability.WRITE})
HISTORY = frozenset({Capability.READ, Capability.HISTORY_READ})
ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    400: {
        "model": ErrorResponse,
        "description": "Malformed request or conflicting preconditions",
    },
    401: {"model": ErrorResponse, "description": "Credentials required or rejected"},
    403: {"model": ErrorResponse, "description": "Workspace or capability denied"},
    404: {"model": ErrorResponse, "description": "Resource unavailable"},
    409: {"model": ErrorResponse, "description": "Application conflict"},
    412: {"model": ErrorResponse, "description": "If-Match failed"},
    413: {"model": ErrorResponse, "description": "Payload too large"},
    415: {"model": ErrorResponse, "description": "Unsupported media type"},
    422: {"model": ErrorResponse, "description": "Invalid input or domain command"},
    428: {"model": ErrorResponse, "description": "Expected resource version required"},
    429: {"model": ErrorResponse, "description": "Request capacity exhausted"},
    500: {"model": ErrorResponse, "description": "Unexpected internal failure"},
    503: {"model": ErrorResponse, "description": "Service unavailable"},
}


@dataclass(frozen=True, slots=True)
class HttpCaller:
    gateway: PublicApplication
    context: RequestContext
    token: str = field(repr=False)
    settings: ServerSettings
    deadline: float | None = None

    def workspace(
        self,
        workspace_id: UUID,
        required: frozenset[Capability],
        *,
        write: bool = False,
    ) -> AbstractContextManager[AuthorizedApplication]:
        return self.gateway.workspace(
            self.token,
            workspace_id,
            required,
            self.context,
            write=write,
            deadline=self.deadline,
        )

    def page_size(self, value: int | None, *, default: int = 50) -> int:
        maximum = self.settings.maximum_page_size
        if value is None:
            return min(default, maximum)
        if not 1 <= value <= maximum:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Page size exceeds the configured range",
                {"limit": maximum},
            )
        return value


def request_id(request: Request) -> UUID:
    identifier: object = getattr(request.state, "request_id", None)
    return identifier if isinstance(identifier, UUID) else new_id()


def get_gateway(request: Request) -> PublicApplication:
    return cast(PublicApplication, request.app.state.gateway)


def get_caller(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(BEARER)],
    correlation_id: Annotated[
        str | None, Header(alias="X-Correlation-ID", pattern=CORRELATION_PATTERN)
    ] = None,
    reason: Annotated[
        str | None, Header(alias="X-Change-Reason", max_length=4000)
    ] = None,
) -> HttpCaller:
    if credentials is None:
        raise WorkManagerError(
            ErrorCode.AUTHENTICATION_REQUIRED, "A bearer credential is required"
        )
    deadline: object = getattr(request.state, "deadline", None)
    return HttpCaller(
        get_gateway(request),
        RequestContext(request_id(request), correlation_id, reason),
        credentials.credentials,
        cast(ServerSettings, request.app.state.settings),
        deadline if isinstance(deadline, float) else None,
    )


Caller = Annotated[HttpCaller, Depends(get_caller)]


def expected_version(request: Request, header: str | None, body: int | None) -> int:
    if header is None:
        if body is not None:
            return body
        raise WorkManagerError(
            ErrorCode.PRECONDITION_REQUIRED,
            "Supply If-Match or an expected_version",
        )
    match = _VERSION.fullmatch(header)
    if match is None or (version := int(match[1])) > 2**63 - 1:
        raise WorkManagerError(
            ErrorCode.INVALID_REQUEST, "If-Match must be one strong version ETag"
        )
    if body is not None and body != version:
        raise WorkManagerError(
            ErrorCode.CONFLICTING_PRECONDITIONS,
            "If-Match and expected_version disagree",
        )
    request.state.http_precondition = True
    return version


def set_etag(response: Response, version: int) -> None:
    response.headers["ETag"] = f'"{version}"'
