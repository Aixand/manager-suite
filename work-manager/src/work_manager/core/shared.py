from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, TypeAlias
from uuid import UUID

if TYPE_CHECKING:
    from work_manager.core.history import FieldChange

_generate_id: Callable[[], UUID] = getattr(uuid, "uuid7", uuid.uuid4)

JsonValue: TypeAlias = (
    str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]
)
JsonObject: TypeAlias = dict[str, JsonValue]


def new_id() -> UUID:
    return _generate_id()


def utc_now() -> datetime:
    return datetime.now(UTC)


def empty_metadata() -> JsonObject:
    return {}


@dataclass(frozen=True, slots=True)
class Title:
    value: str

    def __post_init__(self) -> None:
        cleaned = self.value.strip()
        if not cleaned:
            raise ValueError("Name or title must contain text")
        object.__setattr__(self, "value", cleaned)


class ActorKind(StrEnum):
    HUMAN = "human"
    AGENT = "agent"
    SYSTEM = "system"
    GROUP = "group"


@dataclass(frozen=True, slots=True, kw_only=True)
class Actor:
    id: UUID
    workspace_id: UUID
    key: str
    name: Title
    kind: ActorKind
    created_at: datetime
    updated_at: datetime
    description: str = ""
    external_ref: str | None = None
    active: bool = True
    version: int = 1
    metadata: JsonObject = field(default_factory=empty_metadata)


@dataclass(frozen=True, slots=True, kw_only=True)
class Workspace:
    id: UUID
    name: Title
    created_at: datetime
    updated_at: datetime
    created_by: UUID
    description: str = ""
    version: int = 1
    metadata: JsonObject = field(default_factory=empty_metadata)
    archived_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceDefaults:
    workspace_id: UUID
    system_actor_id: UUID
    work_type_id: UUID
    status_id: UUID


class ResourceKind(StrEnum):
    WORKSPACE = "workspace"
    WORK_ITEM = "work_item"
    COLLECTION = "collection"
    MEMBERSHIP = "membership"

    STATUS_DEFINITION = "status_definition"
    STATUS_TRANSITION = "status_transition"
    RELATIONSHIP = "relationship"
    WORK_BLOCKER = "work_blocker"
    ACTOR = "actor"
    ASSIGNMENT = "assignment"
    KNOWLEDGE_RECORD = "knowledge_record"
    ACCEPTANCE_CRITERION = "acceptance_criterion"
    WORK_RESULT = "work_result"
    EVIDENCE = "evidence"
    CRITERION_ASSESSMENT = "criterion_assessment"
    OUTCOME_ASSESSMENT = "outcome_assessment"
    OUTCOME_ACCEPTANCE = "outcome_acceptance"
    LABEL = "label"
    LABEL_LINK = "label_link"
    REVISION = "revision"
    ACTIVITY_EVENT = "activity_event"
    WORK_TEMPLATE = "work_template"
    WORK_INSTANTIATION = "work_instantiation"
    RECURRENCE = "recurrence"
    RECURRENCE_OCCURRENCE = "recurrence_occurrence"
    SAVED_VIEW = "saved_view"
    BULK_OPERATION = "bulk_operation"


@dataclass(frozen=True, slots=True)
class ResourceRef:
    kind: ResourceKind
    id: UUID


class ActivityType(StrEnum):
    WORKSPACE_CREATED = "workspace.created"
    WORKSPACE_UPDATED = "workspace.updated"
    WORKSPACE_ARCHIVED = "workspace.archived"
    WORKSPACE_UNARCHIVED = "workspace.unarchived"
    WORK_ITEM_CREATED = "work_item.created"
    WORK_ITEM_UPDATED = "work_item.updated"
    WORK_ITEM_ARCHIVED = "work_item.archived"
    WORK_ITEM_UNARCHIVED = "work_item.unarchived"
    WORK_ITEM_DELETED = "work_item.deleted"
    WORK_ITEM_RESTORED = "work_item.restored"
    WORK_ITEM_MOVED = "work_item.moved"
    WORK_ITEM_REORDERED = "work_item.reordered"
    WORK_ITEM_TYPE_CHANGED = "work_item.type_changed"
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

    WORK_ITEM_CAPTURED = "work_item.captured"
    WORK_ITEM_DISCOVERED = "work_item.discovered"
    WORK_ITEM_FOLLOW_UP_CREATED = "work_item.follow_up_created"
    WORK_ITEM_TRIAGED = "work_item.triaged"
    WORK_ITEM_REFINED = "work_item.refined"
    WORK_ITEM_MATURITY_CHANGED = "work_item.maturity_changed"
    WORK_ITEM_DISPOSITION_CHANGED = "work_item.disposition_changed"
    WORK_ITEM_DEFERRED = "work_item.deferred"
    WORK_ITEM_RESUMED = "work_item.resumed"
    WORK_ITEM_SELECTED = "work_item.selected"
    WORK_ITEM_UNSELECTED = "work_item.unselected"
    WORK_ITEM_DECOMPOSED = "work_item.decomposed"
    WORK_ITEM_DUPLICATE_MARKED = "work_item.duplicate_marked"
    WORK_ITEM_DUPLICATE_UNMARKED = "work_item.duplicate_unmarked"
    WORK_ITEM_SUPERSEDED = "work_item.superseded"

    STATUS_CREATED = "status_definition.created"
    STATUS_UPDATED = "status_definition.updated"
    STATUS_DEACTIVATED = "status_definition.deactivated"
    STATUS_REACTIVATED = "status_definition.reactivated"
    TRANSITION_CREATED = "status_transition.created"
    TRANSITION_UPDATED = "status_transition.updated"
    TRANSITION_REMOVED = "status_transition.removed"
    WORKSPACE_TRANSITION_MODE_CHANGED = "workspace.transition_mode_changed"
    WORKSPACE_LIFECYCLE_DEFAULTS_CHANGED = "workspace.lifecycle_defaults_changed"
    WORK_ITEM_STATUS_CHANGED = "work_item.status_changed"
    WORK_ITEM_STARTED = "work_item.started"
    WORK_ITEM_PAUSED = "work_item.paused"
    WORK_ITEM_RESUMED_LIFECYCLE = "work_item.lifecycle_resumed"
    WORK_ITEM_COMPLETED = "work_item.completed"
    WORK_ITEM_CANCELLED = "work_item.cancelled"
    WORK_ITEM_REOPENED = "work_item.reopened"
    WORK_ITEM_STATUS_MIGRATED = "work_item.status_migrated"
    WORK_ITEM_SUPERSESSION_REMOVED = "work_item.supersession_removed"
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

    WORK_ITEM_PLANNING_UPDATED = "work_item.planning_updated"
    WORK_ITEM_PLANNING_CLEARED = "work_item.planning_cleared"
    WORK_ITEM_PRIORITY_CHANGED = "work_item.priority_changed"
    WORK_ITEM_PLANNING_WINDOW_CHANGED = "work_item.planning_window_changed"
    WORK_ITEM_DUE_DATE_CHANGED = "work_item.due_date_changed"
    WORK_ITEM_EFFORT_ESTIMATE_CHANGED = "work_item.effort_estimate_changed"
    WORK_ITEM_ACTUAL_EFFORT_RECORDED = "work_item.actual_effort_recorded"
    WORK_ITEM_ACTUAL_EFFORT_CORRECTED = "work_item.actual_effort_corrected"
    WORK_ITEM_PROGRESS_REPORTED = "work_item.progress_reported"
    WORK_ITEM_PROGRESS_CORRECTED = "work_item.progress_corrected"
    WORK_ITEM_PROGRESS_CLEARED = "work_item.progress_cleared"

    ACTOR_CREATED = "actor.created"
    ACTOR_UPDATED = "actor.updated"
    ACTOR_DEACTIVATED = "actor.deactivated"
    ACTOR_REACTIVATED = "actor.reactivated"
    ACTOR_EXTERNAL_IDENTITY_ADDED = "actor.external_identity_added"
    ACTOR_EXTERNAL_IDENTITY_REMOVED = "actor.external_identity_removed"
    WORKSPACE_SYSTEM_ACTOR_CHANGED = "workspace.system_actor_changed"
    ASSIGNMENT_CREATED = "assignment.created"
    ASSIGNMENT_UPDATED = "assignment.updated"
    ASSIGNMENT_ENDED = "assignment.ended"
    ASSIGNMENT_REASSIGNED = "assignment.reassigned"
    ASSIGNMENT_DELEGATED = "assignment.delegated"
    WORK_ITEM_OWNER_CHANGED = "work_item.owner_changed"
    WORK_ITEM_OWNER_CLEARED = "work_item.owner_cleared"

    KNOWLEDGE_CREATED = "knowledge_record.created"
    KNOWLEDGE_UPDATED = "knowledge_record.updated"
    KNOWLEDGE_ARCHIVED = "knowledge_record.archived"
    KNOWLEDGE_UNARCHIVED = "knowledge_record.unarchived"
    KNOWLEDGE_DELETED = "knowledge_record.deleted"
    KNOWLEDGE_RESTORED = "knowledge_record.restored"
    KNOWLEDGE_SCOPE_CHANGED = "knowledge_record.scope_changed"
    KNOWLEDGE_REFERENCE_ADDED = "knowledge_record.reference_added"
    KNOWLEDGE_REFERENCE_REMOVED = "knowledge_record.reference_removed"
    DECISION_PROPOSED = "decision.proposed"
    DECISION_ACCEPTED = "decision.accepted"
    DECISION_REJECTED = "decision.rejected"
    DECISION_REOPENED = "decision.reopened"
    DECISION_SUPERSEDED = "decision.superseded"
    DECISION_CORRECTED = "decision.corrected"
    FINDING_RECORDED = "finding.recorded"
    FINDING_UPDATED = "finding.updated"
    ASSUMPTION_CREATED = "assumption.created"
    ASSUMPTION_ASSESSED = "assumption.assessed"
    RISK_CREATED = "risk.created"
    RISK_UPDATED = "risk.updated"
    RISK_STATUS_CHANGED = "risk.status_changed"
    WORK_REFERENCE_ADDED = "work_item.reference_added"
    WORK_REFERENCE_REMOVED = "work_item.reference_removed"

    WORK_ITEM_EXPECTED_OUTCOME_CHANGED = "work_item.expected_outcome_changed"
    CRITERION_CREATED = "acceptance_criterion.created"
    CRITERION_UPDATED = "acceptance_criterion.updated"
    CRITERION_REMOVED = "acceptance_criterion.removed"
    CRITERION_RESTORED = "acceptance_criterion.restored"
    CRITERION_REORDERED = "acceptance_criterion.reordered"
    BASELINE_CAPTURED = "work_definition_baseline.captured"
    WORK_RESULT_RECORDED = "work_result.recorded"
    WORK_RESULT_SUPERSEDED = "work_result.superseded"
    EVIDENCE_REGISTERED = "evidence.registered"
    EVIDENCE_REASSOCIATED = "evidence.reassociated"
    EVIDENCE_WITHDRAWN = "evidence.withdrawn"
    EVIDENCE_INVALIDATED = "evidence.invalidated"
    CRITERION_ASSESSMENT_ASSESSED = "criterion.assessed"
    OUTCOME_ASSESSED = "outcome.assessed"
    OUTCOME_ACCEPTED = "outcome.accepted"
    OUTCOME_ACCEPTED_WITH_EXCEPTION = "outcome.accepted_with_exception"
    OUTCOME_REJECTED = "outcome.rejected"
    OUTCOME_ACCEPTANCE_WITHDRAWN = "outcome.acceptance_withdrawn"
    WORK_DEFINITION_RESTORED = "work_item.definition_restored"
    KNOWLEDGE_CONTENT_RESTORED = "knowledge_record.content_restored"
    RESOURCE_REVISION_RESTORED = "resource.revision_restored"
    LABEL_CREATED = "label.created"
    LABEL_UPDATED = "label.updated"
    LABEL_ARCHIVED = "label.archived"
    LABEL_RESTORED = "label.restored"
    LABEL_ATTACHED = "label_link.attached"
    LABEL_DETACHED = "label_link.detached"
    TEMPLATE_CREATED = "work_template.created"
    TEMPLATE_UPDATED = "work_template.updated"
    TEMPLATE_DEACTIVATED = "work_template.deactivated"
    TEMPLATE_REACTIVATED = "work_template.reactivated"
    TEMPLATE_INSTANTIATED = "work_template.instantiated"
    TEMPLATE_EXTRACTED = "work_template.extracted"
    WORK_DEFINITION_COPIED = "work_item.definition_copied"
    RECURRENCE_CREATED = "recurrence.created"
    RECURRENCE_UPDATED = "recurrence.updated"
    RECURRENCE_PAUSED = "recurrence.paused"
    RECURRENCE_RESUMED = "recurrence.resumed"
    RECURRENCE_RETIRED = "recurrence.retired"
    OCCURRENCE_MATERIALIZED = "recurrence_occurrence.materialized"
    OCCURRENCE_SKIPPED = "recurrence_occurrence.skipped"
    SAVED_VIEW_CREATED = "saved_view.created"
    SAVED_VIEW_DUPLICATED = "saved_view.duplicated"
    SAVED_VIEW_UPDATED = "saved_view.updated"
    SAVED_VIEW_ARCHIVED = "saved_view.archived"
    SAVED_VIEW_RESTORED = "saved_view.restored"
    BULK_OPERATION_COMMITTED = "bulk_operation.committed"


@dataclass(frozen=True, slots=True)
class RevisionTransition:
    target: ResourceRef
    before: int | None
    after: int
    definition_before: int | None = None
    definition_after: int | None = None
    content_before: int | None = None
    content_after: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ActivityEvent:
    id: UUID
    workspace_id: UUID
    target: ResourceRef
    event_type: ActivityType
    actor_id: UUID
    occurred_at: datetime
    changes: JsonObject
    reason: str | None = None
    correlation_id: str | None = None
    operation_id: UUID | None = None
    operation_index: int | None = None
    recorded_at: datetime | None = None
    field_changes: tuple[FieldChange, ...] = ()
    revisions: tuple[RevisionTransition, ...] = ()
    restored_from_revision_id: UUID | None = None
    correction: bool = False
    source_actor_id: UUID | None = None
