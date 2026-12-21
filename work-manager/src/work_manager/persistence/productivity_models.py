from datetime import datetime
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
)
from sqlalchemy.orm import Mapped, mapped_column

from work_manager.core.productivity import ProductivityRecord
from work_manager.core.shared import JsonValue, ResourceKind, ResourceRef
from work_manager.persistence.models import Base, optional_stored_utc, stored_utc


class ProductivityRow(Base):
    __tablename__ = "productivity_resources"
    __table_args__ = (
        UniqueConstraint("workspace_id", "kind", "id", name="uq_productivity_target"),
        UniqueConstraint("workspace_id", "kind", "key", name="uq_productivity_key"),
        UniqueConstraint(
            "workspace_id",
            "kind",
            "parent_id",
            "scheduled_for",
            name="uq_recurrence_occurrence",
        ),
        CheckConstraint(
            "version > 0 AND (content_revision IS NULL OR content_revision > 0)",
            name="ck_productivity_versions",
        ),
        CheckConstraint(
            "(parent_kind IS NULL) = (parent_id IS NULL)", name="ck_productivity_parent"
        ),
        CheckConstraint(
            "(parent_revision IS NULL AND parent_revision_kind IS NULL) OR "
            "(parent_revision IS NOT NULL AND parent_revision_kind IS NOT NULL "
            "AND parent_revision_kind = 'domain_baseline' AND parent_kind IS NOT NULL "
            "AND parent_kind = 'work_template' AND parent_id IS NOT NULL)",
            name="ck_productivity_revision_ref",
        ),
        CheckConstraint(
            "kind != 'recurrence' OR parent_revision IS NOT NULL",
            name="ck_recurrence_template_pin",
        ),
        CheckConstraint(
            "kind IN ('work_template', 'work_instantiation', 'recurrence', "
            "'recurrence_occurrence', 'saved_view', 'bulk_operation')",
            name="ck_productivity_kind",
        ),
        CheckConstraint(
            "(kind = 'recurrence_occurrence' AND parent_kind = 'recurrence' "
            "AND parent_id IS NOT NULL AND scheduled_for IS NOT NULL) OR "
            "(kind != 'recurrence_occurrence' AND scheduled_for IS NULL)",
            name="ck_productivity_occurrence",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_productivity_actor",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "parent_kind", "parent_id"],
            [
                "productivity_resources.workspace_id",
                "productivity_resources.kind",
                "productivity_resources.id",
            ],
            name="fk_productivity_parent",
        ),
        ForeignKeyConstraint(
            [
                "workspace_id",
                "parent_kind",
                "parent_id",
                "parent_revision_kind",
                "parent_revision",
            ],
            [
                "history_revisions.workspace_id",
                "history_revisions.target_kind",
                "history_revisions.target_id",
                "history_revisions.revision_kind",
                "history_revisions.revision_number",
            ],
            name="fk_productivity_template_revision",
        ),
        Index(
            "ix_productivity_state", "workspace_id", "kind", "state", "updated_at", "id"
        ),
        Index(
            "ix_productivity_parent",
            "workspace_id",
            "parent_kind",
            "parent_id",
            "kind",
            "updated_at",
        ),
        Index("ix_productivity_schedule", "workspace_id", "kind", "scheduled_for"),
        Index(
            "ix_productivity_template_pin",
            "workspace_id",
            "parent_kind",
            "parent_id",
            "parent_revision",
        ),
        Index("ix_productivity_actor", "workspace_id", "kind", "created_by"),
        Index("ix_productivity_correlation", "workspace_id", "correlation_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    kind: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    key: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    version: Mapped[int]
    content_revision: Mapped[int | None]
    parent_kind: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[UUID | None]
    parent_revision_kind: Mapped[str | None] = mapped_column(Text)
    parent_revision: Mapped[int | None]
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    correlation_id: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, JsonValue]] = mapped_column(JSON)

    def to_domain(self) -> ProductivityRecord:
        return ProductivityRecord(
            target=ResourceRef(ResourceKind(self.kind), self.id),
            workspace_id=self.workspace_id,
            name=self.name,
            state=self.state,
            key=self.key,
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            version=self.version,
            content_revision=self.content_revision,
            parent=ResourceRef(ResourceKind(self.parent_kind), self.parent_id)
            if self.parent_kind and self.parent_id
            else None,
            parent_revision=self.parent_revision,
            scheduled_for=optional_stored_utc(self.scheduled_for),
            correlation_id=self.correlation_id,
            payload=self.payload,
        )
