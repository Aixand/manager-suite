from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from work_manager.application.access import (
    Capability,
    CredentialInfo,
    Principal,
    VerifiedCaller,
    WorkspaceGrant,
    credential_components,
    verify_credential,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.queries import Page
from work_manager.core.shared import Workspace, utc_now
from work_manager.persistence.access_models import (
    AccessAuditRow,
    CredentialRow,
    PrincipalRow,
    WorkspaceGrantRow,
)
from work_manager.persistence.models import (
    ActorRow,
    WorkspaceRow,
    optional_stored_utc,
    stored_utc,
)


def _principal(row: PrincipalRow) -> Principal:
    return Principal(row.id, row.name, row.active, row.installation_admin)


def _credential(row: CredentialRow) -> CredentialInfo:
    return CredentialInfo(
        row.id,
        row.principal_id,
        stored_utc(row.created_at),
        optional_stored_utc(row.expires_at),
        optional_stored_utc(row.revoked_at),
    )


def _grant(row: WorkspaceGrantRow) -> WorkspaceGrant:
    return WorkspaceGrant(
        row.principal_id,
        row.workspace_id,
        row.actor_id,
        tuple(Capability(value) for value in row.capabilities),
    )


class AccessRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def principal(self, identifier: UUID) -> Principal | None:
        row = self._session.get(PrincipalRow, identifier)
        return _principal(row) if row is not None else None

    def authenticate_bearer(self, raw: str | None) -> VerifiedCaller:
        identifier, supplied = credential_components(raw)
        result = self._session.execute(
            select(CredentialRow, PrincipalRow)
            .join(
                PrincipalRow,
                PrincipalRow.id == CredentialRow.principal_id,
            )
            .where(CredentialRow.id == identifier)
        ).one_or_none()
        if result is None:
            return verify_credential(supplied, None, None, None)
        credential, principal = result
        return verify_credential(
            supplied,
            credential.verifier,
            _credential(credential),
            _principal(principal),
        )

    def grant(self, principal: UUID, workspace: UUID) -> WorkspaceGrant | None:
        value = self._session.get(WorkspaceGrantRow, (principal, workspace))
        return _grant(value) if value is not None else None

    def grants(
        self, principal: UUID, *, limit: int = 100, offset: int = 0
    ) -> tuple[WorkspaceGrant, ...]:
        return tuple(
            _grant(value)
            for value in self._session.scalars(
                select(WorkspaceGrantRow)
                .where(WorkspaceGrantRow.principal_id == principal)
                .order_by(WorkspaceGrantRow.workspace_id)
                .limit(limit)
                .offset(offset)
            )
        )

    def visible_workspaces(
        self, principal: UUID, limit: int, offset: int
    ) -> Page[Workspace]:
        capabilities = func.json_each(WorkspaceGrantRow.capabilities).table_valued(
            "value"
        )
        reader = (
            select(1)
            .select_from(capabilities)
            .where(capabilities.c.value == Capability.READ.value)
            .correlate(WorkspaceGrantRow)
            .exists()
        )
        query = (
            select(WorkspaceRow)
            .join(
                WorkspaceGrantRow,
                WorkspaceGrantRow.workspace_id == WorkspaceRow.id,
            )
            .join(
                ActorRow,
                and_(
                    ActorRow.id == WorkspaceGrantRow.actor_id,
                    ActorRow.workspace_id == WorkspaceRow.id,
                ),
            )
            .where(
                WorkspaceGrantRow.principal_id == principal,
                reader,
                ActorRow.active.is_(True),
                WorkspaceRow.archived_at.is_(None),
            )
        )
        total = (
            self._session.scalar(select(func.count()).select_from(query.subquery()))
            or 0
        )
        items = [
            row.to_domain()
            for row in self._session.scalars(
                query.order_by(WorkspaceRow.id).limit(limit).offset(offset)
            )
        ]
        return Page(items, total, limit, offset)

    def create_principal(self, value: Principal, administrator: str) -> None:
        self._session.add(
            PrincipalRow(
                id=value.id,
                name=value.name,
                active=value.active,
                installation_admin=value.installation_admin,
            )
        )
        self._session.flush()
        self._audit(value.id, administrator, "principal.created")

    def set_principal_active(
        self, identifier: UUID, active: bool, administrator: str
    ) -> Principal:
        row = self._session.get(PrincipalRow, identifier)
        if row is None:
            raise WorkManagerError(
                ErrorCode.RESOURCE_NOT_FOUND, "Principal is unavailable"
            )
        if row.active != active:
            row.active = active
            self._audit(
                identifier,
                administrator,
                "principal.activated" if active else "principal.deactivated",
            )
        return _principal(row)

    def save_grant(self, grant: WorkspaceGrant, administrator: str) -> WorkspaceGrant:
        row = self._session.get(
            WorkspaceGrantRow, (grant.principal_id, grant.workspace_id)
        )
        capabilities = [value.value for value in grant.capabilities]
        if row is None:
            self._session.add(
                WorkspaceGrantRow(
                    principal_id=grant.principal_id,
                    workspace_id=grant.workspace_id,
                    actor_id=grant.actor_id,
                    capabilities=capabilities,
                )
            )
        elif row.actor_id == grant.actor_id and row.capabilities == capabilities:
            return grant
        else:
            row.actor_id = grant.actor_id
            row.capabilities = capabilities
        self._audit(
            grant.principal_id,
            administrator,
            "grant.saved",
            workspace=grant.workspace_id,
        )
        return grant

    def delete_grant(
        self, principal: UUID, workspace: UUID, administrator: str
    ) -> bool:
        row = self._session.get(WorkspaceGrantRow, (principal, workspace))
        if row is None:
            return False
        self._session.delete(row)
        self._audit(principal, administrator, "grant.revoked", workspace=workspace)
        return True

    def issue(self, info: CredentialInfo, verifier: bytes, administrator: str) -> None:
        self._session.add(
            CredentialRow(
                id=info.id,
                principal_id=info.principal_id,
                verifier=verifier,
                created_at=info.created_at,
                expires_at=info.expires_at,
                revoked_at=info.revoked_at,
            )
        )
        self._session.flush()
        self._audit(
            info.principal_id, administrator, "credential.issued", credential=info.id
        )

    def revoke(
        self, identifier: UUID, at: datetime, administrator: str
    ) -> CredentialInfo:
        row = self._session.get(CredentialRow, identifier)
        if row is None:
            raise WorkManagerError(
                ErrorCode.RESOURCE_NOT_FOUND, "Credential is unavailable"
            )
        if row.revoked_at is None:
            row.revoked_at = at
            self._audit(
                row.principal_id, administrator, "credential.revoked", credential=row.id
            )
        return _credential(row)

    def _audit(
        self,
        principal: UUID,
        administrator: str,
        action: str,
        *,
        workspace: UUID | None = None,
        credential: UUID | None = None,
    ) -> None:
        self._session.add(
            AccessAuditRow(
                principal_id=principal,
                administrator=administrator,
                action=action,
                workspace_id=workspace,
                credential_id=credential,
                occurred_at=utc_now(),
            )
        )
