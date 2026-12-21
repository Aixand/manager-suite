from dataclasses import asdict, dataclass
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.events import (
    DomainEvent,
    DomainEventType,
    EventFilter,
    EventOutboxEntry,
    EventPayload,
    EventStreamState,
    EventSubscription,
    StoredConsumerPosition,
    SubscriptionAuditEntry,
    SubscriptionState,
)
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.persistence.event_models import (
    EventOutboxRow,
    EventPositionRow,
    EventStreamRow,
    EventSubscriptionAuditRow,
    EventSubscriptionRow,
)
from work_manager.persistence.models import stored_utc

_PAYLOAD = TypeAdapter(EventPayload)
_FILTER = TypeAdapter(EventFilter)


def _event(row: EventOutboxRow) -> EventOutboxEntry:
    if row.event_schema_version != 1:
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_EVENT_SCHEMA, "Event schema version is unsupported"
        )
    try:
        return EventOutboxEntry(
            row.sequence,
            DomainEvent(
                row.event_id,
                DomainEventType(row.event_type),
                1,
                row.workspace_id,
                ResourceRef(ResourceKind(row.subject_kind), row.subject_id),
                stored_utc(row.occurred_at),
                stored_utc(row.published_at),
                row.actor_id,
                row.operation_id,
                row.correlation_id,
                row.resource_version,
                row.definition_revision,
                row.content_revision,
                _PAYLOAD.validate_python(row.payload),
            ),
        )
    except (ValueError, ValidationError) as error:
        raise WorkManagerError(
            ErrorCode.EVENT_STREAM_INTEGRITY_ERROR, "Stored event is invalid"
        ) from error


def _subscription(row: EventSubscriptionRow) -> EventSubscription:
    return EventSubscription(
        row.id,
        row.workspace_id,
        row.name,
        _FILTER.validate_python(row.event_filter),
        DiscoveryVisibility(row.visibility),
        SubscriptionState(row.state),
        row.created_by,
        stored_utc(row.created_at),
        stored_utc(row.updated_at),
        row.version,
    )


@dataclass(slots=True)
class EventRepository:
    _session: Session

    def add_domain_event(
        self, event: DomainEvent, activity_id: UUID | None = None
    ) -> None:
        # Flush existing activity/operation foreign keys before queuing the outbox row.
        self._session.flush()
        self._session.add(
            EventOutboxRow(
                event_id=event.event_id,
                activity_id=activity_id,
                workspace_id=event.workspace_id,
                event_type=event.event_type.value,
                event_schema_version=event.event_schema_version,
                subject_kind=event.subject.kind.value,
                subject_id=event.subject.id,
                occurred_at=event.occurred_at,
                published_at=event.published_at,
                actor_id=event.actor_id,
                operation_id=event.operation_id,
                correlation_id=event.correlation_id,
                resource_version=event.resource_version,
                definition_revision=event.definition_revision,
                content_revision=event.content_revision,
                payload=asdict(event.payload),
            )
        )

    def event_stream(self, scope: UUID) -> EventStreamState:
        row = self._session.get(EventStreamRow, 1)
        if row is None:
            raise WorkManagerError(
                ErrorCode.EVENT_STREAM_INTEGRITY_ERROR, "Event stream is unavailable"
            )
        latest = self._session.scalar(
            select(func.max(EventOutboxRow.sequence)).where(
                EventOutboxRow.workspace_id == scope
            )
        )
        return EventStreamState(
            row.generation,
            row.cursor_key,
            row.earliest_sequence,
            max(row.earliest_sequence, latest or 0),
        )

    def domain_event(self, scope: UUID, identifier: UUID) -> EventOutboxEntry | None:
        row = self._session.scalar(
            select(EventOutboxRow).where(
                EventOutboxRow.workspace_id == scope,
                EventOutboxRow.event_id == identifier,
            )
        )
        return _event(row) if row is not None else None

    def event_scan_window(
        self, scope: UUID, after: int, through: int, limit: int
    ) -> int:
        boundary = self._session.scalar(
            select(EventOutboxRow.sequence)
            .where(
                EventOutboxRow.workspace_id == scope,
                EventOutboxRow.sequence > after,
                EventOutboxRow.sequence <= through,
            )
            .order_by(EventOutboxRow.sequence)
            .limit(1)
            .offset(limit - 1)
        )
        return through if boundary is None else boundary

    def scan_domain_events(
        self, scope: UUID, after: int, through: int, filters: EventFilter, limit: int
    ) -> tuple[EventOutboxEntry, ...]:
        statement = select(EventOutboxRow).where(
            EventOutboxRow.workspace_id == scope,
            EventOutboxRow.sequence > after,
            EventOutboxRow.sequence <= through,
        )
        for column, values in (
            (EventOutboxRow.event_type, filters.event_types),
            (EventOutboxRow.subject_kind, filters.subject_kinds),
            (EventOutboxRow.subject_id, filters.subject_ids),
            (EventOutboxRow.operation_id, filters.operation_ids),
            (EventOutboxRow.correlation_id, filters.correlation_ids),
        ):
            if values:
                statement = statement.where(column.in_(values))
        return tuple(
            _event(row)
            for row in self._session.scalars(
                statement.order_by(EventOutboxRow.sequence).limit(limit)
            )
        )

    def event_subscription(
        self, scope: UUID, identifier: UUID
    ) -> EventSubscription | None:
        row = self._session.scalar(
            select(EventSubscriptionRow).where(
                EventSubscriptionRow.workspace_id == scope,
                EventSubscriptionRow.id == identifier,
            )
        )
        return _subscription(row) if row is not None else None

    def event_subscriptions(
        self,
        scope: UUID,
        state: SubscriptionState | None,
        limit: int,
        offset: int,
        *,
        available_only: bool = False,
    ) -> tuple[EventSubscription, ...]:
        statement = select(EventSubscriptionRow).where(
            EventSubscriptionRow.workspace_id == scope
        )
        if state is not None:
            statement = statement.where(EventSubscriptionRow.state == state)
        if available_only:
            statement = statement.where(
                EventSubscriptionRow.visibility == DiscoveryVisibility.AVAILABLE
            )
        return tuple(
            _subscription(row)
            for row in self._session.scalars(
                statement.order_by(EventSubscriptionRow.id).limit(limit).offset(offset)
            )
        )

    def add_event_subscription(
        self, value: EventSubscription, position: StoredConsumerPosition
    ) -> None:
        self._session.add(
            EventSubscriptionRow(
                id=value.id,
                workspace_id=value.workspace_id,
                name=value.name,
                event_filter=structured_document(value.filter),
                visibility=value.visibility.value,
                state=value.state.value,
                created_by=value.created_by,
                created_at=value.created_at,
                updated_at=value.updated_at,
                version=value.version,
            )
        )
        self._session.flush()
        self._session.add(
            EventPositionRow(
                subscription_id=value.id,
                acknowledged_sequence=position.acknowledged_sequence,
                version=position.version,
            )
        )

    def save_event_subscription(self, value: EventSubscription, expected: int) -> bool:
        return (
            self._session.scalar(
                update(EventSubscriptionRow)
                .where(
                    EventSubscriptionRow.workspace_id == value.workspace_id,
                    EventSubscriptionRow.id == value.id,
                    EventSubscriptionRow.version == expected,
                )
                .values(
                    name=value.name,
                    event_filter=structured_document(value.filter),
                    visibility=value.visibility.value,
                    state=value.state.value,
                    updated_at=value.updated_at,
                    version=value.version,
                )
                .returning(EventSubscriptionRow.id)
            )
            is not None
        )

    def event_position(self, subscription: UUID) -> StoredConsumerPosition:
        row = self._session.get(EventPositionRow, subscription)
        if row is None:
            raise WorkManagerError(
                ErrorCode.EVENT_STREAM_INTEGRITY_ERROR,
                "Subscription position is unavailable",
            )
        return StoredConsumerPosition(
            row.subscription_id, row.acknowledged_sequence, row.version
        )

    def save_event_position(self, value: StoredConsumerPosition, expected: int) -> bool:
        return (
            self._session.scalar(
                update(EventPositionRow)
                .where(
                    EventPositionRow.subscription_id == value.subscription_id,
                    EventPositionRow.version == expected,
                )
                .values(
                    acknowledged_sequence=value.acknowledged_sequence,
                    version=value.version,
                )
                .returning(EventPositionRow.subscription_id)
            )
            is not None
        )

    def record_subscription_change(self, audit: SubscriptionAuditEntry) -> None:
        self._session.add(
            EventSubscriptionAuditRow(
                subscription_id=audit.subscription.id,
                actor_id=audit.actor_id,
                occurred_at=audit.occurred_at,
                action=audit.action,
                reason=audit.reason,
                configuration=structured_document(audit.subscription),
                acknowledged_sequence=audit.acknowledged_sequence,
                position_version=audit.position_version,
            )
        )
