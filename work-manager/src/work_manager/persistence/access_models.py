from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from work_manager.persistence.models import Base


class PrincipalRow(Base):
    __tablename__ = "access_principals"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    active: Mapped[bool]
    installation_admin: Mapped[bool]


class CredentialRow(Base):
    __tablename__ = "access_credentials"
    __table_args__ = (Index("ix_access_credentials_principal", "principal_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("access_principals.id"))
    verifier: Mapped[bytes] = mapped_column(LargeBinary(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceGrantRow(Base):
    __tablename__ = "access_workspace_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_access_grant_actor",
        ),
        Index("ix_access_workspace_grants_workspace", "workspace_id", "principal_id"),
    )

    principal_id: Mapped[UUID] = mapped_column(
        ForeignKey("access_principals.id"), primary_key=True
    )
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id"), primary_key=True
    )
    actor_id: Mapped[UUID]
    capabilities: Mapped[list[str]] = mapped_column(JSON)


class AccessAuditRow(Base):
    __tablename__ = "access_audit"
    __table_args__ = (Index("ix_access_audit_principal", "principal_id", "sequence"),)

    sequence: Mapped[int] = mapped_column(primary_key=True)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("access_principals.id"))
    administrator: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    workspace_id: Mapped[UUID | None] = mapped_column(ForeignKey("workspaces.id"))
    credential_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("access_credentials.id")
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OperationAttributionRow(Base):
    __tablename__ = "access_operation_attribution"
    __table_args__ = (Index("ix_access_operation_request", "request_id"),)

    operation_id: Mapped[UUID] = mapped_column(
        ForeignKey("history_operations.id"), primary_key=True
    )
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("access_principals.id"))
    credential_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("access_credentials.id")
    )
    request_id: Mapped[UUID]
