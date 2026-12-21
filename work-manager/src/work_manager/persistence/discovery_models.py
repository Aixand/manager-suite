from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from work_manager.core.labels import Label, LabelLink
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.persistence.models import Base, optional_stored_utc, stored_utc


class LabelRow(Base):
    __tablename__ = "labels"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_label_scope"),
        UniqueConstraint("workspace_id", "key", name="uq_label_workspace_key"),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_label_actor",
        ),
        CheckConstraint(
            "version > 0 AND length(trim(name)) > 0", name="ck_label_values"
        ),
        Index("ix_label_scope_archive", "workspace_id", "archived_at", "name", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    color: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int]

    def to_domain(self) -> Label:
        return Label(
            id=self.id,
            workspace_id=self.workspace_id,
            key=self.key,
            name=self.name,
            description=self.description,
            color=self.color,
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            archived_at=optional_stored_utc(self.archived_at),
            version=self.version,
        )


class LabelLinkRow(Base):
    __tablename__ = "label_links"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_label_link_scope"),
        UniqueConstraint(
            "workspace_id",
            "label_id",
            "target_kind",
            "target_id",
            name="uq_label_link_pair",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "label_id"],
            ["labels.workspace_id", "labels.id"],
            name="fk_link_label",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_label_work_item",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_knowledge_id"],
            ["knowledge_records.workspace_id", "knowledge_records.id"],
            name="fk_label_knowledge",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_label_link_actor",
        ),
        CheckConstraint(
            "(target_kind = 'work_item' AND target_work_item_id IS NOT NULL "
            "AND target_work_item_id = target_id AND target_knowledge_id IS NULL) OR "
            "(target_kind = 'knowledge_record' AND target_knowledge_id IS NOT NULL "
            "AND target_knowledge_id = target_id AND target_work_item_id IS NULL)",
            name="ck_label_target",
        ),
        CheckConstraint("version > 0", name="ck_label_link_version"),
        Index(
            "ix_label_link_target",
            "workspace_id",
            "target_kind",
            "target_id",
            "detached_at",
        ),
        Index(
            "ix_label_link_label",
            "workspace_id",
            "label_id",
            "detached_at",
            "target_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    label_id: Mapped[UUID]
    target_kind: Mapped[str] = mapped_column(Text)
    target_id: Mapped[UUID]
    target_work_item_id: Mapped[UUID | None]
    target_knowledge_id: Mapped[UUID | None]
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    detached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int]

    def to_domain(self) -> LabelLink:
        return LabelLink(
            id=self.id,
            workspace_id=self.workspace_id,
            label_id=self.label_id,
            target=ResourceRef(ResourceKind(self.target_kind), self.target_id),
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            version=self.version,
            detached_at=optional_stored_utc(self.detached_at),
        )


class DiscoveryGenerationRow(Base):
    __tablename__ = "discovery_generations"
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id"), primary_key=True
    )
    generation: Mapped[int]


class DiscoveryConfigRow(Base):
    __tablename__ = "discovery_configuration"
    id: Mapped[int] = mapped_column(primary_key=True)
    cursor_key: Mapped[bytes] = mapped_column(LargeBinary)
