from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.shared import ResourceKind, ResourceRef


class DomainEventType(StrEnum):
    WORKSPACE_CREATED = "workspace.created"
    WORKSPACE_UPDATED = "workspace.updated"
    WORKSPACE_ARCHIVED = "workspace.archived"
    WORKSPACE_UNARCHIVED = "workspace.unarchived"
    WORK_ITEM_CREATED = "work_item.created"
    WORK_ITEM_UPDATED = "work_item.updated"
    WORK_ITEM_TRIAGED = "work_item.triaged"
    WORK_ITEM_MATURITY_CHANGED = "work_item.maturity_changed"
    WORK_ITEM_DEFINITION_CHANGED = "work_item.definition_changed"
    WORK_ITEM_DEFINITION_RESTORED = "work_item.definition_restored"
    WORK_ITEM_DISPOSITION_CHANGED = "work_item.disposition_changed"
    WORK_ITEM_LIFECYCLE_CHANGED = "work_item.lifecycle_changed"
    WORK_ITEM_STARTED = "work_item.started"
    WORK_ITEM_PAUSED = "work_item.paused"
    WORK_ITEM_RESUMED = "work_item.lifecycle_resumed"
    WORK_ITEM_COMPLETED = "work_item.completed"
    WORK_ITEM_CANCELLED = "work_item.cancelled"
    WORK_ITEM_REOPENED = "work_item.reopened"
    WORK_ITEM_MOVED = "work_item.moved"
    WORK_ITEM_REORDERED = "work_item.reordered"
    WORK_ITEM_ARCHIVED = "work_item.archived"
    WORK_ITEM_UNARCHIVED = "work_item.unarchived"
    WORK_ITEM_DELETED = "work_item.deleted"
    WORK_ITEM_RESTORED = "work_item.restored"
    WORK_ITEM_PLANNING_UPDATED = "work_item.planning_updated"
    WORK_ITEM_PLANNING_CLEARED = "work_item.planning_cleared"
    WORK_ITEM_PRIORITY_CHANGED = "work_item.priority_changed"
    WORK_ITEM_PLANNING_WINDOW_CHANGED = "work_item.planning_window_changed"
    WORK_ITEM_DUE_DATE_CHANGED = "work_item.due_date_changed"
    COLLECTION_CREATED = "collection.created"
    COLLECTION_UPDATED = "collection.updated"
    COLLECTION_ARCHIVED = "collection.archived"
    COLLECTION_UNARCHIVED = "collection.unarchived"
    COLLECTION_DELETED = "collection.deleted"
    COLLECTION_RESTORED = "collection.restored"
    COLLECTION_MOVED = "collection.moved"
    MEMBERSHIP_ADDED = "membership.added"
    MEMBERSHIP_REMOVED = "membership.removed"
    MEMBERSHIP_RESTORED = "membership.restored"
    MEMBERSHIP_REORDERED = "membership.reordered"
    RELATIONSHIP_CREATED = "relationship.created"
    RELATIONSHIP_UPDATED = "relationship.updated"
    RELATIONSHIP_REMOVED = "relationship.removed"
    RELATIONSHIP_RESTORED = "relationship.restored"
    DEPENDENCY_ADDED = "dependency.added"
    DEPENDENCY_REMOVED = "dependency.removed"
    DEPENDENCY_REPLACED = "dependency.replaced"
    WORK_BLOCKER_CREATED = "work_blocker.created"
    WORK_BLOCKER_UPDATED = "work_blocker.updated"
    WORK_BLOCKER_RESOLVED = "work_blocker.resolved"
    WORK_BLOCKER_REOPENED = "work_blocker.reopened"
    ACTOR_DEACTIVATED = "actor.deactivated"
    ACTOR_REACTIVATED = "actor.reactivated"
    ASSIGNMENT_CREATED = "assignment.created"
    ASSIGNMENT_UPDATED = "assignment.updated"
    ASSIGNMENT_ENDED = "assignment.ended"
    ASSIGNMENT_REASSIGNED = "assignment.reassigned"
    ASSIGNMENT_DELEGATED = "assignment.delegated"
    KNOWLEDGE_CREATED = "knowledge_record.created"
    KNOWLEDGE_UPDATED = "knowledge_record.updated"
    KNOWLEDGE_ARCHIVED = "knowledge_record.archived"
    KNOWLEDGE_UNARCHIVED = "knowledge_record.unarchived"
    KNOWLEDGE_DELETED = "knowledge_record.deleted"
    KNOWLEDGE_RESTORED = "knowledge_record.restored"
    KNOWLEDGE_SCOPE_CHANGED = "knowledge_record.scope_changed"
    DECISION_PROPOSED = "decision.proposed"
    DECISION_ACCEPTED = "decision.accepted"
    DECISION_REJECTED = "decision.rejected"
    DECISION_REOPENED = "decision.reopened"
    DECISION_SUPERSEDED = "decision.superseded"
    DECISION_CORRECTED = "decision.corrected"
    CRITERION_CREATED = "acceptance_criterion.created"
    CRITERION_UPDATED = "acceptance_criterion.updated"
    CRITERION_REMOVED = "acceptance_criterion.removed"
    CRITERION_RESTORED = "acceptance_criterion.restored"
    CRITERION_REORDERED = "acceptance_criterion.reordered"
    WORK_RESULT_RECORDED = "work_result.recorded"
    WORK_RESULT_SUPERSEDED = "work_result.superseded"
    EVIDENCE_REGISTERED = "evidence.registered"
    EVIDENCE_REASSOCIATED = "evidence.reassociated"
    EVIDENCE_WITHDRAWN = "evidence.withdrawn"
    EVIDENCE_INVALIDATED = "evidence.invalidated"
    CRITERION_ASSESSED = "criterion.assessed"
    OUTCOME_ASSESSED = "outcome.assessed"
    OUTCOME_ACCEPTED = "outcome.accepted"
    OUTCOME_ACCEPTED_WITH_EXCEPTION = "outcome.accepted_with_exception"
    OUTCOME_REJECTED = "outcome.rejected"
    OUTCOME_ACCEPTANCE_WITHDRAWN = "outcome.acceptance_withdrawn"
    TEMPLATE_CREATED = "work_template.created"
    TEMPLATE_UPDATED = "work_template.updated"
    TEMPLATE_DEACTIVATED = "work_template.deactivated"
    TEMPLATE_REACTIVATED = "work_template.reactivated"
    TEMPLATE_INSTANTIATED = "work_template.instantiated"
    RECURRENCE_CREATED = "recurrence.created"
    RECURRENCE_UPDATED = "recurrence.updated"
    RECURRENCE_PAUSED = "recurrence.paused"
    RECURRENCE_RESUMED = "recurrence.resumed"
    RECURRENCE_RETIRED = "recurrence.retired"
    OCCURRENCE_MATERIALIZED = "recurrence.occurrence_materialized"
    OCCURRENCE_SKIPPED = "recurrence.occurrence_skipped"
    IMPORT_COMPLETED = "portability.import_completed"


@dataclass(frozen=True, slots=True)
class EventPayload:
    previous_resource_version: int | None = None
    previous_definition_revision: int | None = None
    previous_content_revision: int | None = None


@dataclass(frozen=True, slots=True)
class DomainEvent:
    event_id: UUID
    event_type: DomainEventType
    event_schema_version: Literal[1]
    workspace_id: UUID
    subject: ResourceRef
    occurred_at: datetime
    published_at: datetime
    actor_id: UUID
    operation_id: UUID
    correlation_id: str | None
    resource_version: int | None
    definition_revision: int | None
    content_revision: int | None
    payload: EventPayload


@dataclass(frozen=True, slots=True)
class EventOutboxEntry:
    committed_sequence: int
    event: DomainEvent


@dataclass(frozen=True, slots=True)
class EventStreamState:
    generation: UUID
    cursor_key: bytes = field(repr=False)
    earliest_sequence: int
    latest_sequence: int


@dataclass(frozen=True, slots=True)
class EventFilter:
    event_types: tuple[DomainEventType, ...] = ()
    subject_kinds: tuple[ResourceKind, ...] = ()
    subject_ids: tuple[UUID, ...] = ()
    operation_ids: tuple[UUID, ...] = ()
    correlation_ids: tuple[str, ...] = ()


class SubscriptionState(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    RETIRED = "retired"


@dataclass(frozen=True, slots=True)
class EventSubscription:
    id: UUID
    workspace_id: UUID
    name: str
    filter: EventFilter
    visibility: DiscoveryVisibility
    state: SubscriptionState
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    version: int


@dataclass(frozen=True, slots=True)
class StoredConsumerPosition:
    subscription_id: UUID
    acknowledged_sequence: int
    version: int


@dataclass(frozen=True, slots=True)
class EventConsumerPosition:
    subscription_id: UUID
    stream_generation: UUID
    cursor: str
    version: int


@dataclass(frozen=True, slots=True)
class EventStreamBoundaries:
    stream_generation: UUID
    earliest_cursor: str
    latest_cursor: str


@dataclass(frozen=True, slots=True)
class DomainEventPage:
    events: tuple[DomainEvent, ...]
    next_cursor: str | None
    has_more: bool
    position_cursor: str


@dataclass(frozen=True, slots=True)
class EventConsumptionBatch:
    subscription_id: UUID
    subscription_version: int
    events: tuple[DomainEvent, ...]
    from_cursor: str
    next_cursor: str
    acknowledgement: str | None
    has_more: bool


@dataclass(frozen=True, slots=True)
class SubscriptionAuditEntry:
    subscription: EventSubscription
    actor_id: UUID
    occurred_at: datetime
    action: str
    reason: str | None
    acknowledged_sequence: int
    position_version: int
