from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from work_manager.persistence.models import Base

if TYPE_CHECKING:
    from work_manager.core.shared import JsonObject, JsonValue
else:
    JsonObject = dict[str, object]
    JsonValue = object


class HistoryOperationRow(Base):
    __tablename__ = "history_operations"
    __table_args__ = (
        UniqueConstraint("id", name="uq_history_operation_id"),
        {"sqlite_autoincrement": True},
    )

    sequence: Mapped[int] = mapped_column(primary_key=True)
    id: Mapped[UUID]
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    partial: Mapped[bool] = mapped_column(server_default=false())


class RevisionRow(Base):
    __tablename__ = "history_revisions"
    __table_args__ = (
        UniqueConstraint("id", name="uq_history_revision_id"),
        UniqueConstraint(
            "workspace_id",
            "target_kind",
            "target_id",
            "revision_kind",
            "revision_number",
            name="uq_history_target_revision",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "recorded_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_history_revision_actor",
        ),
        CheckConstraint(
            "revision_number > 0 AND (resource_version IS NULL OR resource_version > 0)"
            " AND snapshot_schema_version > 0",
            name="ck_history_revision_numbers",
        ),
        CheckConstraint(
            "revision_kind IN ('resource_state', 'work_definition', "
            "'knowledge_content', 'domain_baseline')",
            name="ck_history_revision_kind",
        ),
        CheckConstraint(
            "snapshot_source IN ('inline', 'work_baseline', 'decision_content', "
            "'accepted_decision')",
            name="ck_history_snapshot_source",
        ),
        Index("ix_history_scope_time", "workspace_id", "recorded_at", "sequence"),
        Index(
            "ix_history_target_time",
            "workspace_id",
            "target_kind",
            "target_id",
            "revision_kind",
            "recorded_at",
            "sequence",
        ),
        Index(
            "ix_history_semantic",
            "workspace_id",
            "target_kind",
            "target_id",
            "definition_revision",
            "content_revision",
            "resource_version",
        ),
        Index("ix_history_operation", "workspace_id", "operation_id"),
        Index("ix_history_restoration", "workspace_id", "restored_from_revision_id"),
        Index(
            "ix_history_revision_actor", "workspace_id", "recorded_by", "recorded_at"
        ),
        Index("ix_history_revision_correlation", "workspace_id", "correlation_id"),
        {"sqlite_autoincrement": True},
    )

    sequence: Mapped[int] = mapped_column(primary_key=True)
    id: Mapped[UUID]
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    target_kind: Mapped[str] = mapped_column(Text)
    target_id: Mapped[UUID]
    revision_kind: Mapped[str] = mapped_column(Text)
    revision_number: Mapped[int]
    resource_version: Mapped[int | None]
    definition_revision: Mapped[int | None]
    content_revision: Mapped[int | None]
    snapshot_schema_version: Mapped[int]
    snapshot_source: Mapped[str] = mapped_column(Text)
    snapshot: Mapped[JsonObject | None] = mapped_column(JSON(none_as_null=True))
    changes: Mapped[list[JsonValue]] = mapped_column(JSON)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_by: Mapped[UUID | None]
    reason: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(Text)
    operation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("history_operations.id")
    )
    restored_from_revision_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("history_revisions.id")
    )
    backfilled: Mapped[bool]
