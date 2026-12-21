"""Streamable HTTP with an externally operated OAuth authorization server."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from time import time
from typing import Annotated, Self
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from mcp.server.auth.middleware.auth_context import (
    AuthContextMiddleware,
    get_access_token,
)
from mcp.server.auth.middleware.bearer_auth import (
    BearerAuthBackend,
    RequireAuthMiddleware,
)
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.routes import (
    build_resource_metadata_url,
    create_protected_resource_routes,
)
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    model_validator,
)
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.validation import Identifier
from work_manager.interfaces.execution import (
    VerifiedOAuthIdentity,
    open_public_application,
)
from work_manager.interfaces.http_limits import RequestLimits
from work_manager.interfaces.mcp import Runtime, create_server
from work_manager.interfaces.settings import ServerSettings

_CLAIM_BYTES = 16_384
_TOKEN_BYTES = 8192
_Scope = Annotated[str, Field(pattern=r"^[A-Za-z0-9:_./-]{1,128}$")]
_Subject = Annotated[str, Field(min_length=1, max_length=255)]


class OAuthSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer_url: AnyHttpUrl
    resource_url: AnyHttpUrl
    introspection_url: AnyHttpUrl
    subject_principals: Annotated[
        dict[_Subject, Identifier], Field(min_length=1, max_length=1000)
    ]
    required_scope: _Scope = "work-manager.mcp"

    @model_validator(mode="after")
    def require_secure_urls(self) -> Self:
        for url in (self.issuer_url, self.resource_url, self.introspection_url):
            if (
                url.scheme != "https"
                or url.username is not None
                or url.query is not None
                or url.fragment is not None
            ):
                raise ValueError("OAuth endpoints must be clean HTTPS URLs")
        if self.resource_url.path != "/mcp":
            raise ValueError("The protected resource URL must end in /mcp")
        return self


class _Claims(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    active: bool
    iss: str
    sub: _Subject
    aud: str | list[str]
    exp: int
    scope: Annotated[str, Field(max_length=2048)]
    client_id: Annotated[str, Field(min_length=1, max_length=255)]


def load_oauth_settings(path: Path) -> OAuthSettings:
    try:
        with path.open("rb") as source:
            body = source.read(262_145)
        if len(body) > 262_144:
            raise ValueError("OAuth configuration exceeds the byte limit")
        return OAuthSettings.model_validate_json(body)
    except (OSError, ValueError, ValidationError):
        raise WorkManagerError(
            ErrorCode.INVALID_SERVER_CONFIGURATION, "Invalid MCP OAuth configuration"
        ) from None


class IntrospectionVerifier:
    def __init__(self, settings: OAuthSettings) -> None:
        self._settings = settings
        self.client: httpx.AsyncClient | None = None

    async def verify_token(self, token: str) -> AccessToken | None:
        if (
            self.client is None
            or not token
            or len(token) > _TOKEN_BYTES
            or not token.isascii()
        ):
            return None
        try:
            async with self.client.stream(
                "POST",
                str(self._settings.introspection_url),
                data={"token": token, "token_type_hint": "access_token"},
            ) as response:
                if response.status_code != 200:
                    return None
                payload = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(payload) + len(chunk) > _CLAIM_BYTES:
                        return None
                    payload.extend(chunk)
            claims = _Claims.model_validate_json(payload)
        except (httpx.HTTPError, ValidationError):
            return None
        audience = (claims.aud,) if isinstance(claims.aud, str) else claims.aud
        resource = str(self._settings.resource_url)
        if (
            not claims.active
            or claims.iss != str(self._settings.issuer_url)
            or resource not in audience
            or claims.exp <= time()
            or claims.sub not in self._settings.subject_principals
        ):
            return None
        return AccessToken(
            token=token,
            client_id=claims.client_id,
            scopes=claims.scope.split(),
            expires_at=claims.exp,
            resource=resource,
            subject=claims.sub,
        )


def create_http_app(
    settings: ServerSettings,
    oauth: OAuthSettings,
    client_id: str,
    client_secret: SecretStr,
    *,
    introspection_transport: httpx.AsyncBaseTransport | None = None,
) -> Starlette:
    if not client_id or not client_secret.get_secret_value():
        raise WorkManagerError(
            ErrorCode.INVALID_SERVER_CONFIGURATION,
            "MCP introspection requires client credentials",
        )
    verifier = IntrospectionVerifier(oauth)
    manager: StreamableHTTPSessionManager | None = None

    def identity() -> VerifiedOAuthIdentity:
        token = get_access_token()
        principal: UUID | None = (
            oauth.subject_principals.get(token.subject)
            if token is not None and token.subject is not None
            else None
        )
        if principal is None:
            raise WorkManagerError(
                ErrorCode.INVALID_CREDENTIAL, "OAuth identity is unavailable"
            )
        return VerifiedOAuthIdentity(principal)

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncGenerator[None, None]:
        nonlocal manager
        with open_public_application(
            settings.database, maximum_bulk_commands=settings.maximum_bulk_commands
        ) as gateway:
            if not gateway.ready():
                raise WorkManagerError(
                    ErrorCode.PERSISTENCE_NOT_READY,
                    "Initialize or migrate storage before serving",
                )
            published = urlsplit(str(oauth.resource_url))
            security = TransportSecuritySettings(
                allowed_hosts=[published.netloc],
                allowed_origins=[f"{published.scheme}://{published.netloc}"],
            )
            server = create_server(Runtime(gateway, settings), identity)
            session = StreamableHTTPSessionManager(
                app=server,
                json_response=True,
                stateless=True,
                security_settings=security,
                max_request_body_size=settings.maximum_request_bytes,
            )
            async with (
                httpx.AsyncClient(
                    auth=(client_id, client_secret.get_secret_value()),
                    timeout=min(10.0, settings.request_timeout),
                    transport=introspection_transport,
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                session.run(),
            ):
                verifier.client = client
                manager = session
                try:
                    yield
                finally:
                    verifier.client = None
                    manager = None

    async def handle(scope: Scope, receive: Receive, send: Send) -> None:
        if manager is None:
            raise WorkManagerError(
                ErrorCode.PERSISTENCE_NOT_READY, "MCP is unavailable"
            )
        await manager.handle_request(scope, receive, send)

    route = Route(
        "/mcp",
        endpoint=RequireAuthMiddleware(
            handle,
            [oauth.required_scope],
            build_resource_metadata_url(oauth.resource_url),
        ),
        methods=["GET", "POST", "DELETE"],
    )
    metadata = create_protected_resource_routes(
        oauth.resource_url, [oauth.issuer_url], [oauth.required_scope], "Work Manager"
    )
    return Starlette(
        routes=[route, *metadata],
        lifespan=lifespan,
        middleware=[
            Middleware(RequestLimits, settings=settings),
            Middleware(
                AuthenticationMiddleware,
                backend=BearerAuthBackend(
                    verifier, resource_server_url=oauth.resource_url
                ),
            ),
            Middleware(AuthContextMiddleware),
        ],
    )
