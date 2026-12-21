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
    LargeBinary,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from work_manager.persistence.models import Base

if TYPE_CHECKING:
    from work_manager.core.shared import JsonObject
else:
    JsonObject = dict[str, object]


class EventStreamRow(Base):
    __tablename__ = "event_stream"
    __table_args__ = (
        CheckConstraint("id = 1 AND earliest_sequence >= 0", name="ck_event_stream"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    generation: Mapped[UUID]
    cursor_key: Mapped[bytes] = mapped_column(LargeBinary(32))
    earliest_sequence: Mapped[int]


class EventOutboxRow(Base):
    __tablename__ = "event_outbox"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_event_outbox_actor",
        ),
        Index("ix_event_outbox_order", "workspace_id", "sequence"),
        Index("ix_event_outbox_type", "workspace_id", "event_type", "sequence"),
        Index("ix_event_outbox_subject", "workspace_id", "subject_kind", "subject_id"),
        Index("ix_event_outbox_operation", "workspace_id", "operation_id"),
        Index("ix_event_outbox_correlation", "workspace_id", "correlation_id"),
        Index("ix_event_outbox_schema", "event_schema_version"),
        {"sqlite_autoincrement": True},
    )

    sequence: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[UUID] = mapped_column(unique=True)
    activity_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("activity_events.id"), unique=True
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    event_type: Mapped[str] = mapped_column(Text)
    event_schema_version: Mapped[int]
    subject_kind: Mapped[str] = mapped_column(Text)
    subject_id: Mapped[UUID]
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_id: Mapped[UUID]
    operation_id: Mapped[UUID] = mapped_column(ForeignKey("history_operations.id"))
    correlation_id: Mapped[str | None] = mapped_column(Text)
    resource_version: Mapped[int | None]
    definition_revision: Mapped[int | None]
    content_revision: Mapped[int | None]
    payload: Mapped[JsonObject] = mapped_column(JSON)


class EventSubscriptionRow(Base):
    __tablename__ = "event_subscriptions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_event_subscription_creator",
        ),
        CheckConstraint(
            "version > 0 AND state IN ('active', 'paused', 'retired')",
            name="ck_event_subscription_state",
        ),
        Index("ix_event_subscriptions_scope", "workspace_id", "state", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    name: Mapped[str] = mapped_column(Text)
    event_filter: Mapped[JsonObject] = mapped_column(JSON)
    visibility: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    version: Mapped[int]


class EventPositionRow(Base):
    __tablename__ = "event_consumer_positions"
    __table_args__ = (
        CheckConstraint(
            "acknowledged_sequence >= 0 AND version > 0", name="ck_event_position"
        ),
    )

    subscription_id: Mapped[UUID] = mapped_column(
        ForeignKey("event_subscriptions.id"), primary_key=True
    )
    acknowledged_sequence: Mapped[int]
    version: Mapped[int]


class EventSubscriptionAuditRow(Base):
    __tablename__ = "event_subscription_history"
    __table_args__ = (
        Index("ix_event_subscription_history", "subscription_id", "sequence"),
    )

    sequence: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[UUID] = mapped_column(ForeignKey("event_subscriptions.id"))
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("actors.id"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    action: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    configuration: Mapped[JsonObject] = mapped_column(JSON)
    acknowledged_sequence: Mapped[int]
    position_version: Mapped[int]


class ImportReceiptRow(Base):
    __tablename__ = "portability_import_receipts"
    __table_args__ = (
        Index("ix_portability_import_package", "workspace_id", "package_id"),
    )

    operation_id: Mapped[UUID] = mapped_column(
        ForeignKey("history_operations.id"), primary_key=True
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    package_id: Mapped[UUID]
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    result: Mapped[JsonObject] = mapped_column(JSON)
