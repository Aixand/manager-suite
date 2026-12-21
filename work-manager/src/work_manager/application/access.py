from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from hashlib import sha256
from hmac import compare_digest
from re import compile as compile_pattern
from secrets import token_urlsafe
from uuid import UUID

from pydantic import SecretStr

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.validation import CallerContext
from work_manager.core.shared import new_id, utc_now


class Capability(StrEnum):
    READ = "workspace.read"
    WRITE = "workspace.write"
    HISTORY_READ = "workspace.history.read"
    EXPORT = "workspace.export"
    IMPORT = "workspace.import"
    EVENTS_READ = "workspace.events.read"
    EVENTS_MANAGE = "workspace.events.manage"
    INSTALLATION_ADMIN = "installation.admin"


@dataclass(frozen=True, slots=True)
class Principal:
    id: UUID
    name: str
    active: bool
    installation_admin: bool


@dataclass(frozen=True, slots=True)
class WorkspaceGrant:
    principal_id: UUID
    workspace_id: UUID
    actor_id: UUID
    capabilities: tuple[Capability, ...]


@dataclass(frozen=True, slots=True)
class CredentialInfo:
    id: UUID
    principal_id: UUID
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class IssuedCredential:
    credential: CredentialInfo
    token: SecretStr = field(repr=False)


@dataclass(frozen=True, slots=True)
class VerifiedCaller:
    principal: Principal
    credential_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class RequestContext:
    request_id: UUID
    correlation_id: str | None = None
    reason: str | None = None

    def canonical(self, grant: WorkspaceGrant) -> CallerContext:
        result: CallerContext = {
            "workspace_id": grant.workspace_id,
            "actor_id": grant.actor_id,
        }
        if self.correlation_id is not None:
            result["correlation_id"] = self.correlation_id
        if self.reason is not None:
            result["reason"] = self.reason
        return result


_TOKEN = compile_pattern(r"wm1\.([a-f0-9]{32})\.[A-Za-z0-9_-]{43}", flags=0)
_MISSING_VERIFIER = bytes(32)


def new_credential(
    principal_id: UUID, expires_at: datetime | None
) -> tuple[IssuedCredential, bytes]:
    now = utc_now()
    if expires_at is not None and expires_at <= now:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "Credential expiry must be in the future"
        )
    info = CredentialInfo(new_id(), principal_id, now, expires_at)
    value = f"wm1.{info.id.hex}.{token_urlsafe(32)}"
    return IssuedCredential(info, SecretStr(value)), sha256(
        value.encode("ascii")
    ).digest()


def credential_components(raw_token: str | None) -> tuple[UUID, bytes]:
    if not raw_token:
        raise WorkManagerError(
            ErrorCode.AUTHENTICATION_REQUIRED, "A bearer credential is required"
        )
    match = _TOKEN.fullmatch(raw_token)
    if match is None:
        raise WorkManagerError(
            ErrorCode.INVALID_CREDENTIAL, "The bearer credential is invalid"
        )
    return UUID(hex=match[1]), sha256(raw_token.encode("ascii")).digest()


def verify_credential(
    presented: bytes,
    verifier: bytes | None,
    info: CredentialInfo | None,
    principal: Principal | None,
) -> VerifiedCaller:
    valid = compare_digest(
        presented, _MISSING_VERIFIER if verifier is None else verifier
    )
    if (
        not valid
        or verifier is None
        or info is None
        or principal is None
        or not principal.active
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_CREDENTIAL, "The bearer credential is invalid"
        )
    if info.revoked_at is not None:
        raise WorkManagerError(
            ErrorCode.CREDENTIAL_REVOKED, "The bearer credential has been revoked"
        )
    if info.expires_at is not None and info.expires_at <= utc_now():
        raise WorkManagerError(
            ErrorCode.CREDENTIAL_EXPIRED, "The bearer credential has expired"
        )
    return VerifiedCaller(principal, info.id)


def authorize_grant(
    grant: WorkspaceGrant | None, required: frozenset[Capability]
) -> WorkspaceGrant:
    if grant is None:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_ACCESS_DENIED, "The requested workspace is unavailable"
        )
    if not required.issubset(grant.capabilities):
        raise WorkManagerError(
            ErrorCode.CAPABILITY_REQUIRED,
            "The caller lacks permission for this operation",
        )
    return grant
