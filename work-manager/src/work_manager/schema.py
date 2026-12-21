"""Pydantic types for the logical export in work-manager.schema.json.

Validate with a TypeAdapter for the export document or an individual resource.
Optional keys retain their omission, and documented defaults are schema annotations.
UUID and date-time formats annotate strings and preserve the original values.
"""

from typing import Annotated, Literal, NotRequired, TypeAlias, TypeVar

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    with_config,
)
from typing_extensions import TypedDict

from work_manager.application.assignments import validation as accountability_validation
from work_manager.application.bulk import contracts as bulk_contracts
from work_manager.application.bulk import models as bulk_models
from work_manager.application.discovery import (
    context_models as discovery_context_models,
)
from work_manager.application.discovery import labels as labels
from work_manager.application.discovery import navigation as discovery_navigation
from work_manager.application.discovery import saved_views as saved_views
from work_manager.application.discovery import validation as discovery_validation
from work_manager.application.history import validation as history_validation
from work_manager.application.intake import validation as intake_validation
from work_manager.application.knowledge import validation as knowledge_validation
from work_manager.application.lifecycle import validation as lifecycle_validation
from work_manager.application.outcomes import validation as outcome_validation
from work_manager.application.planning import validation as planning_validation
from work_manager.application.recurrences import models as recurrence_models
from work_manager.application.relationships import validation as relationship_validation
from work_manager.application.templates import cloning as cloning
from work_manager.application.templates import models as template_models
from work_manager.application.validation import (
    ActivityQueryInput,
    ActorKindInput,
    AssignmentRoleInput,
    IdempotencyKey,
    PriorityInput,
    WorkItemQueryInput,
)
from work_manager.core.backup import BackupManifest as BackupManifest
from work_manager.core.backup import (
    RecoveryValidationResult as RecoveryValidationResult,
)
from work_manager.core.events import (
    DomainEvent as DomainEvent,
)
from work_manager.core.events import (
    DomainEventPage as DomainEventPage,
)
from work_manager.core.events import (
    EventConsumerPosition as EventConsumerPosition,
)
from work_manager.core.events import (
    EventConsumptionBatch as EventConsumptionBatch,
)
from work_manager.core.events import (
    EventFilter as EventFilter,
)
from work_manager.core.events import (
    EventStreamBoundaries as EventStreamBoundaries,
)
from work_manager.core.events import (
    EventSubscription as EventSubscription,
)
from work_manager.core.planning import MAX_MINUTES

_STRICT_OBJECT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


def _whole_number(value: object) -> object:
    # JSON Schema treats integral JSON numbers such as 1.0 as integers.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


UUIDText = Annotated[str, Field(json_schema_extra={"format": "uuid"})]
DateTimeText = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
NonEmptyText = Annotated[str, Field(min_length=1)]
PositiveInteger = Annotated[int, Field(ge=1), BeforeValidator(_whole_number)]
NonNegativeInteger = Annotated[int, Field(ge=0), BeforeValidator(_whole_number)]
ReportedPercent = Annotated[NonNegativeInteger, Field(le=100)]
MinuteCount = Annotated[NonNegativeInteger, Field(le=MAX_MINUTES)]
Ratio = Annotated[float, Field(ge=0, le=1)]
JsonObject = dict[str, JsonValue]

T = TypeVar("T")
DefaultEmptyList: TypeAlias = Annotated[
    list[T], Field(json_schema_extra={"default": []})
]
DefaultMetadata = Annotated[JsonObject, Field(json_schema_extra={"default": {}})]
DefaultActive = Annotated[bool, Field(json_schema_extra={"default": True})]


@with_config(_STRICT_OBJECT)
class ResourceRef(TypedDict):
    kind: Literal[
        "workspace",
        "work_item",
        "collection",
        "membership",
        "actor",
        "assignment",
        "knowledge_record",
        "evidence",
        "acceptance_criterion",
        "work_result",
        "criterion_assessment",
        "outcome_assessment",
        "outcome_acceptance",
        "status_definition",
        "status_transition",
        "relationship",
        "work_blocker",
        "label",
        "label_link",
        "revision",
        "activity_event",
        "work_template",
        "work_instantiation",
        "recurrence",
        "recurrence_occurrence",
        "saved_view",
        "bulk_operation",
    ]
    id: UUIDText


@with_config(_STRICT_OBJECT)
class ExternalReference(TypedDict):
    uri: NonEmptyText
    title: NotRequired[str]
    kind: NotRequired[
        Literal[
            "document",
            "repository",
            "commit",
            "pull_request",
            "issue",
            "artifact",
            "specification",
            "file",
            "other",
        ]
    ]
    revision: NotRequired[str]
    anchor: NotRequired[str]
    description: NotRequired[str]
    content_hash: NotRequired[NonEmptyText]
    metadata: NotRequired[DefaultMetadata]


@with_config(_STRICT_OBJECT)
class Provenance(TypedDict):
    origin: Literal[
        "manual",
        "quick_capture",
        "planned",
        "discovered",
        "requested",
        "derived",
        "imported",
        "recurring",
    ]
    source_work_item_id: NotRequired[UUIDText | None]
    source_actor_id: NotRequired[UUIDText | None]
    source_knowledge_record_id: NotRequired[UUIDText | None]
    original_content: NotRequired[str]
    references: NotRequired[DefaultEmptyList[ExternalReference]]
    reason: NotRequired[str]
    source_template_id: NotRequired[UUIDText]
    template_content_revision: NotRequired[PositiveInteger]
    template_node_key: NotRequired[NonEmptyText]
    recurrence_id: NotRequired[UUIDText]
    recurrence_occurrence_id: NotRequired[UUIDText]
    scheduled_for: NotRequired[DateTimeText]


class _WorkspaceResource(TypedDict):
    id: UUIDText
    workspace_id: UUIDText


class _VersionedResource(_WorkspaceResource):
    created_at: DateTimeText
    updated_at: DateTimeText
    version: PositiveInteger
    metadata: NotRequired[DefaultMetadata]


class _TrackedResource(_VersionedResource):
    created_by: UUIDText
    archived_at: NotRequired[DateTimeText | None]
    deleted_at: NotRequired[DateTimeText | None]


@with_config(_STRICT_OBJECT)
class Workspace(TypedDict):
    id: UUIDText
    name: NonEmptyText
    description: NotRequired[str]
    created_at: DateTimeText
    updated_at: DateTimeText
    created_by: NotRequired[UUIDText]
    version: PositiveInteger
    archived_at: NotRequired[DateTimeText | None]
    metadata: NotRequired[DefaultMetadata]


@with_config(_STRICT_OBJECT)
class Actor(_VersionedResource):
    key: NonEmptyText
    name: NonEmptyText
    kind: ActorKindInput
    description: NotRequired[str]
    external_ref: NotRequired[str]
    active: NotRequired[DefaultActive]


@with_config(_STRICT_OBJECT)
class ExternalIdentity(TypedDict):
    workspace_id: UUIDText
    actor_id: UUIDText
    namespace: NonEmptyText
    external_id: NonEmptyText


@with_config(_STRICT_OBJECT)
class WorkType(_WorkspaceResource):
    key: NonEmptyText
    name: NonEmptyText
    description: NotRequired[str]
    active: NotRequired[DefaultActive]


@with_config(_STRICT_OBJECT)
class StatusDefinition(_WorkspaceResource):
    key: NonEmptyText
    name: NonEmptyText
    category: lifecycle_validation.StatusCategoryInput
    active: NotRequired[DefaultActive]
    description: NotRequired[str]
    position: NotRequired[NonNegativeInteger]
    color: NotRequired[str | None]
    metadata: NotRequired[DefaultMetadata]
    version: NotRequired[PositiveInteger]
    created_at: NotRequired[DateTimeText]
    updated_at: NotRequired[DateTimeText]


@with_config(_STRICT_OBJECT)
class StatusTransition(_WorkspaceResource):
    from_status_id: UUIDText
    to_status_id: UUIDText
    name: NotRequired[NonEmptyText | None]
    description: NotRequired[str]
    active: NotRequired[DefaultActive]
    reason_required: NotRequired[bool]
    version: PositiveInteger
    created_at: DateTimeText
    updated_at: DateTimeText
    removed_at: NotRequired[DateTimeText | None]


@with_config(_STRICT_OBJECT)
class LifecycleDefaults(TypedDict):
    initial_status_id: UUIDText
    start_status_id: UUIDText
    pause_status_id: UUIDText
    resume_status_id: UUIDText
    completion_status_id: UUIDText
    cancellation_status_id: UUIDText
    reopen_status_id: UUIDText


@with_config(_STRICT_OBJECT)
class LifecycleConfiguration(TypedDict):
    workspace_id: UUIDText
    transition_mode: lifecycle_validation.TransitionModeInput
    defaults: LifecycleDefaults
    version: PositiveInteger


@with_config(_STRICT_OBJECT)
class Planning(TypedDict, total=False):
    priority: Annotated[PriorityInput, Field(json_schema_extra={"default": "none"})]
    planned_start_at: DateTimeText | None
    planned_end_at: DateTimeText | None
    due_at: DateTimeText | None
    estimated_minutes: MinuteCount | None
    actual_minutes: MinuteCount | None


@with_config(_STRICT_OBJECT)
class Progress(TypedDict):
    percent: ReportedPercent
    reported_at: DateTimeText
    reported_by: UUIDText
    note: NotRequired[str | None]


@with_config(_STRICT_OBJECT)
class Deferral(TypedDict):
    deferred_at: DateTimeText
    deferred_by: UUIDText
    review_at: NotRequired[DateTimeText | None]
    reason: NotRequired[str | None]


@with_config(_STRICT_OBJECT)
class WorkItem(_TrackedResource):
    title: NonEmptyText
    description: NotRequired[Annotated[str, Field(json_schema_extra={"default": ""})]]
    type_id: UUIDText
    status_id: UUIDText
    parent_id: NotRequired[UUIDText | None]
    position: NotRequired[str]
    intent: NotRequired[str | None]
    expected_outcome: NotRequired[str | None]
    maturity: NotRequired[
        Annotated[
            Literal["captured", "classified", "defined", "prepared"],
            Field(json_schema_extra={"default": "captured"}),
        ]
    ]
    disposition: NotRequired[
        Annotated[
            Literal["inbox", "backlog", "selected", "deferred"],
            Field(json_schema_extra={"default": "inbox"}),
        ]
    ]
    planning: NotRequired[Planning]
    progress: NotRequired[Progress]
    started_at: NotRequired[DateTimeText | None]
    completed_at: NotRequired[DateTimeText | None]
    cancelled_at: NotRequired[DateTimeText | None]
    status_changed_at: NotRequired[DateTimeText | None]
    result: NotRequired[str]
    definition_revision: PositiveInteger
    provenance: Provenance
    references: NotRequired[DefaultEmptyList[ExternalReference]]
    deferral: NotRequired[Deferral]


@with_config(_STRICT_OBJECT)
class Collection(_TrackedResource):
    name: NonEmptyText
    description: NotRequired[str]
    kind: Literal["list", "portfolio", "iteration", "release", "category"]
    start_at: NotRequired[DateTimeText | None]
    end_at: NotRequired[DateTimeText | None]
    parent_collection_id: NotRequired[UUIDText | None]


@with_config(_STRICT_OBJECT)
class Membership(_TrackedResource):
    collection_id: UUIDText
    work_item_id: UUIDText
    position: NonEmptyText


@with_config(_STRICT_OBJECT)
class WorkItemReference(TypedDict):
    kind: Literal["work_item"]
    id: UUIDText


@with_config(_STRICT_OBJECT)
class KnowledgeRecordReference(TypedDict):
    kind: Literal["knowledge_record"]
    id: UUIDText


RelationshipReference = Annotated[
    WorkItemReference | KnowledgeRecordReference,
    Field(discriminator="kind"),
]


@with_config(_STRICT_OBJECT)
class Relationship(_VersionedResource):
    source: RelationshipReference
    target: RelationshipReference
    kind: relationship_validation.RelationshipKindInput
    created_by: UUIDText
    deleted_at: NotRequired[DateTimeText | None]
    description: NotRequired[str]
    reason: NotRequired[str | None]


@with_config(_STRICT_OBJECT)
class WorkBlocker(_WorkspaceResource):
    work_item_id: UUIDText
    title: NonEmptyText
    description: NotRequired[str]
    references: NotRequired[DefaultEmptyList[ExternalReference]]
    created_by: UUIDText
    created_at: DateTimeText
    updated_at: DateTimeText
    version: PositiveInteger
    resolved_at: NotRequired[DateTimeText | None]
    resolved_by: NotRequired[UUIDText | None]
    resolution_reason: NotRequired[str | None]


@with_config(_STRICT_OBJECT)
class Assignment(_VersionedResource):
    work_item_id: UUIDText
    actor_id: UUIDText
    role: AssignmentRoleInput
    created_by: UUIDText
    ended_at: NotRequired[DateTimeText | None]
    ended_by: NotRequired[UUIDText | None]
    end_reason: NotRequired[str | None]
    delegated_from_assignment_id: NotRequired[UUIDText | None]


@with_config(_STRICT_OBJECT)
class Label(_TrackedResource):
    key: NonEmptyText
    name: NonEmptyText
    description: str
    color: str | None


@with_config(_STRICT_OBJECT)
class LabelLink(_VersionedResource):
    label_id: UUIDText
    target: RelationshipReference
    created_by: UUIDText
    detached_at: DateTimeText | None


@with_config(_STRICT_OBJECT)
class WorkspaceKnowledgeScope(TypedDict):
    kind: Literal["workspace"]


@with_config(_STRICT_OBJECT)
class InternalKnowledgeScope(TypedDict):
    kind: Literal["work_item", "collection"]
    resource_id: UUIDText


@with_config(_STRICT_OBJECT)
class ExternalKnowledgeScope(TypedDict):
    kind: Literal["external_resource"]
    reference: ExternalReference


KnowledgeScope = Annotated[
    WorkspaceKnowledgeScope | InternalKnowledgeScope | ExternalKnowledgeScope,
    Field(discriminator="kind"),
]


@with_config(_STRICT_OBJECT)
class DecisionAlternative(TypedDict):
    title: NonEmptyText
    description: NotRequired[str]
    rationale: NotRequired[str]


@with_config(_STRICT_OBJECT)
class DecisionConsequences(TypedDict, total=False):
    positive: list[str]
    negative: list[str]
    tradeoffs: list[str]


@with_config(_STRICT_OBJECT)
class DecisionContent(TypedDict):
    decision_type: knowledge_validation.DecisionTypeInput
    context: NotRequired[str]
    decision: NotRequired[str]
    rationale: NotRequired[str]
    alternatives: NotRequired[DefaultEmptyList[DecisionAlternative]]
    consequences: NotRequired[DecisionConsequences]
    constraints: NotRequired[DefaultEmptyList[str]]


@with_config(_STRICT_OBJECT)
class DecisionDetails(DecisionContent):
    status: knowledge_validation.DecisionStatusInput
    accepted_by: NotRequired[UUIDText | None]
    accepted_at: NotRequired[DateTimeText | None]
    accepted_content_revision: NotRequired[PositiveInteger | None]
    rejected_by: NotRequired[UUIDText | None]
    rejected_at: NotRequired[DateTimeText | None]
    rejection_reason: NotRequired[str | None]


@with_config(_STRICT_OBJECT)
class FindingDetails(TypedDict, total=False):
    observation: str
    context: str
    confidence: knowledge_validation.LevelInput | None
    limitations: str
    implications: str


@with_config(_STRICT_OBJECT)
class AssumptionDetails(TypedDict):
    statement: NonEmptyText
    basis: NotRequired[str]
    review_at: NotRequired[DateTimeText | None]
    implications: NotRequired[str]
    assessment: knowledge_validation.AssessmentInput
    assessed_by: NotRequired[UUIDText | None]
    assessed_at: NotRequired[DateTimeText | None]
    assessment_reason: NotRequired[str | None]


@with_config(_STRICT_OBJECT)
class RiskDetails(TypedDict):
    statement: NonEmptyText
    likelihood: NotRequired[knowledge_validation.LevelInput | None]
    impact: NotRequired[knowledge_validation.LevelInput | None]
    mitigation: NotRequired[str]
    status: knowledge_validation.RiskStatusInput


class _KnowledgeRecord(_VersionedResource):
    title: NonEmptyText
    content: NotRequired[str]
    summary: NotRequired[str]
    scope: KnowledgeScope
    provenance: Provenance
    references: NotRequired[DefaultEmptyList[ExternalReference]]
    content_revision: PositiveInteger
    created_by: UUIDText | None
    archived_at: NotRequired[DateTimeText | None]
    deleted_at: NotRequired[DateTimeText | None]


@with_config(_STRICT_OBJECT)
class DecisionRecord(_KnowledgeRecord):
    kind: Literal["decision"]
    details: DecisionDetails


@with_config(_STRICT_OBJECT)
class FindingRecord(_KnowledgeRecord):
    kind: Literal["finding"]
    details: FindingDetails


@with_config(_STRICT_OBJECT)
class AssumptionRecord(_KnowledgeRecord):
    kind: Literal["assumption"]
    details: AssumptionDetails


@with_config(_STRICT_OBJECT)
class RiskRecord(_KnowledgeRecord):
    kind: Literal["risk"]
    details: RiskDetails


@with_config(_STRICT_OBJECT)
class SimpleKnowledgeRecord(_KnowledgeRecord):
    kind: Literal["document", "note"]


NonDecisionRecord = (
    FindingRecord | AssumptionRecord | RiskRecord | SimpleKnowledgeRecord
)
KnowledgeRecord = Annotated[
    DecisionRecord | NonDecisionRecord,
    Field(discriminator="kind"),
]


@with_config(_STRICT_OBJECT)
class AcceptanceCriterion(_VersionedResource):
    work_item_id: UUIDText
    title: NonEmptyText
    description: str
    required: bool
    position: NonEmptyText
    created_by: UUIDText
    criterion_revision: PositiveInteger
    removed_at: DateTimeText | None


@with_config(_STRICT_OBJECT)
class WorkDefinition(TypedDict):
    title: NonEmptyText
    description: str
    intent: str | None
    expected_outcome: str | None
    type_id: UUIDText
    references: list[ExternalReference]


@with_config(_STRICT_OBJECT)
class BaselineCriterion(TypedDict):
    criterion_id: UUIDText
    criterion_revision: PositiveInteger
    title: NonEmptyText
    description: str
    required: bool


class _BaselineReference(TypedDict):
    workspace_id: UUIDText
    work_item_id: UUIDText
    definition_revision: PositiveInteger


@with_config(_STRICT_OBJECT)
class WorkDefinitionBaseline(_BaselineReference):
    definition: WorkDefinition
    criteria: list[BaselineCriterion]
    captured_at: DateTimeText
    captured_by: UUIDText | None


@with_config(_STRICT_OBJECT)
class WorkResult(_BaselineReference):
    id: UUIDText
    summary: NonEmptyText
    details: str
    limitations: list[str]
    references: list[ExternalReference]
    reported_by: UUIDText
    reported_at: DateTimeText
    sequence: PositiveInteger
    supersedes_id: UUIDText | None
    supersession_reason: str | None


@with_config(_STRICT_OBJECT)
class Evidence(_BaselineReference):
    id: UUIDText
    kind: outcome_validation.EvidenceKindInput
    title: NonEmptyText
    summary: str
    content: str
    criterion_ids: list[UUIDText]
    references: list[ExternalReference]
    recorded_at: DateTimeText
    recorded_by: UUIDText
    observed_at: DateTimeText | None
    source_actor_id: UUIDText | None
    work_result_id: UUIDText | None
    claim: outcome_validation.EvidenceClaimInput | None
    supporting_evidence_ids: list[UUIDText]
    supporting_result_ids: list[UUIDText]
    replaces_evidence_id: UUIDText | None
    status: outcome_validation.EvidenceStateInput
    state_changed_at: DateTimeText | None
    state_changed_by: UUIDText | None
    state_reason: str | None
    metadata: JsonObject
    version: PositiveInteger


@with_config(_STRICT_OBJECT)
class EvidenceAssociation(_BaselineReference):
    id: UUIDText
    evidence_id: UUIDText
    work_result_id: UUIDText | None
    criterion_ids: list[UUIDText]
    associated_at: DateTimeText
    associated_by: UUIDText
    reason: str | None


class _Evaluation(_BaselineReference):
    id: UUIDText
    rationale: NonEmptyText
    assessed_by: UUIDText
    assessed_at: DateTimeText
    sequence: PositiveInteger
    previous_assessment_id: UUIDText | None
    evidence_ids: list[UUIDText]
    evidence_association_ids: list[UUIDText]


@with_config(_STRICT_OBJECT)
class CriterionAssessment(_Evaluation):
    criterion_id: UUIDText
    criterion_revision: PositiveInteger
    result: outcome_validation.CriterionResultInput


@with_config(_STRICT_OBJECT)
class OutcomeAssessment(_Evaluation):
    result: outcome_validation.OutcomeResultInput
    summary: str
    work_result_id: UUIDText | None
    criterion_assessment_ids: list[UUIDText]


DiagnosticKind = Literal[
    "DEFINITION_REVISION_CHANGED",
    "CRITERION_REVISION_CHANGED",
    "CRITERION_REMOVED",
    "EVIDENCE_WITHDRAWN",
    "EVIDENCE_INVALIDATED",
    "EVIDENCE_APPLICABILITY_CHANGED",
    "WORK_RESULT_SUPERSEDED",
    "CRITERION_ASSESSMENT_REPLACED",
    "OUTCOME_ASSESSMENT_REPLACED",
    "ACCEPTANCE_WITHDRAWN",
    "CRITERION_UNASSESSED",
    "CRITERION_UNSATISFIED",
    "CRITERION_INCONCLUSIVE",
    "OUTCOME_UNASSESSED",
    "OUTCOME_NOT_ACHIEVED",
    "OUTCOME_INCONCLUSIVE",
    "OUTCOME_PARTIALLY_ACHIEVED",
]


@with_config(_STRICT_OBJECT)
class OutcomeDiagnostic(TypedDict):
    kind: DiagnosticKind
    criterion_id: UUIDText | None
    assessment_id: UUIDText | None
    evidence_id: UUIDText | None
    work_result_id: UUIDText | None


@with_config(_STRICT_OBJECT)
class VerificationSummary(TypedDict):
    work_item_id: UUIDText
    definition_revision: PositiveInteger
    status: outcome_validation.VerificationStatusInput
    required_criteria_count: NonNegativeInteger
    satisfied_required_count: NonNegativeInteger
    unsatisfied_required_count: NonNegativeInteger
    inconclusive_required_count: NonNegativeInteger
    unassessed_required_count: NonNegativeInteger
    stale_required_count: NonNegativeInteger
    optional_criteria_count: NonNegativeInteger
    outcome_assessment_id: UUIDText | None
    diagnostics: list[OutcomeDiagnostic]
    diagnostics_truncated: bool


@with_config(_STRICT_OBJECT)
class OutcomeAcceptance(_BaselineReference):
    id: UUIDText
    decision: Literal["accepted", "rejected", "withdrawn"]
    decided_by: UUIDText
    decided_at: DateTimeText
    sequence: PositiveInteger
    reason: str | None
    outcome_assessment_id: UUIDText | None
    work_result_id: UUIDText | None
    previous_acceptance_id: UUIDText | None
    exception: VerificationSummary | None


@with_config(_STRICT_OBJECT)
class Comment(_TrackedResource):
    target: ResourceRef
    content: NonEmptyText


@with_config(_STRICT_OBJECT)
class _FieldChange(TypedDict):
    path: history_validation.Pointer
    classification: Literal[
        "content", "definition", "presentation", "administrative", "system"
    ]


@with_config(_STRICT_OBJECT)
class AddedFieldChange(_FieldChange):
    operation: Literal["add"]
    new_value: JsonValue


@with_config(_STRICT_OBJECT)
class RemovedFieldChange(_FieldChange):
    operation: Literal["remove"]
    previous_value: JsonValue


@with_config(_STRICT_OBJECT)
class ReplacedFieldChange(_FieldChange):
    operation: Literal["replace"]
    previous_value: JsonValue
    new_value: JsonValue


FieldChange = Annotated[
    AddedFieldChange | RemovedFieldChange | ReplacedFieldChange,
    Field(discriminator="operation"),
]


@with_config(_STRICT_OBJECT)
class RevisionTransition(TypedDict):
    target: ResourceRef
    before: PositiveInteger | None
    after: PositiveInteger
    definition_before: PositiveInteger | None
    definition_after: PositiveInteger | None
    content_before: PositiveInteger | None
    content_after: PositiveInteger | None


@with_config(_STRICT_OBJECT)
class Revision(_WorkspaceResource):
    target: ResourceRef
    revision_kind: history_validation.RevisionKindInput
    revision_number: PositiveInteger
    resource_version: PositiveInteger | None
    definition_revision: PositiveInteger | None
    content_revision: PositiveInteger | None
    snapshot_schema_version: PositiveInteger
    recorded_at: DateTimeText
    recorded_by: UUIDText | None
    reason: str | None
    correlation_id: str | None
    operation_id: UUIDText | None
    restored_from_revision_id: UUIDText | None
    backfilled: bool
    snapshot: JsonObject
    changes: list[FieldChange]


@with_config(_STRICT_OBJECT)
class ActivityEvent(_WorkspaceResource):
    target: ResourceRef
    event_type: NonEmptyText
    actor_id: UUIDText
    occurred_at: DateTimeText
    correlation_id: NotRequired[str]
    changes: NotRequired[JsonObject]
    reason: NotRequired[str]
    operation_id: NotRequired[UUIDText]
    operation_index: NotRequired[PositiveInteger]
    recorded_at: NotRequired[DateTimeText]
    source_actor_id: NotRequired[UUIDText]
    restored_from_revision_id: NotRequired[UUIDText]
    correction: NotRequired[bool]
    field_changes: NotRequired[list[FieldChange]]
    revisions: NotRequired[list[RevisionTransition]]


@with_config(_STRICT_OBJECT)
class CreateWorkItem(TypedDict):
    """Capture a title and optional workspace, type, provenance and metadata."""

    title: NonEmptyText
    description: NotRequired[str]
    workspace_id: NotRequired[UUIDText]
    type_id: NotRequired[UUIDText]
    provenance: NotRequired[Provenance]
    metadata: NotRequired[DefaultMetadata]


@with_config(_STRICT_OBJECT)
class QuickCapture(TypedDict):
    content: NonEmptyText
    workspace_id: NotRequired[UUIDText]
    parent_id: NotRequired[UUIDText | None]
    title: NotRequired[NonEmptyText]
    metadata: NotRequired[DefaultMetadata]
    references: NotRequired[DefaultEmptyList[ExternalReference]]


@with_config(_STRICT_OBJECT)
class SavedViewSort(TypedDict):
    field: NonEmptyText
    direction: Literal["asc", "desc"]


@with_config(_STRICT_OBJECT)
class SavedView(_VersionedResource):
    name: NonEmptyText
    description: str
    filter: discovery_validation.QuerySpecInput
    presentation: saved_views.ViewPresentation | None
    archived: bool
    created_by: UUIDText


@with_config(_STRICT_OBJECT)
class WorkManagerExport(TypedDict):
    """Workspace-scoped logical resource export."""

    schema_version: Literal["0.1.0"]
    workspaces: DefaultEmptyList[Workspace]
    actors: DefaultEmptyList[Actor]
    actor_external_identities: NotRequired[DefaultEmptyList[ExternalIdentity]]
    work_types: NotRequired[DefaultEmptyList[WorkType]]
    statuses: NotRequired[DefaultEmptyList[StatusDefinition]]
    status_transitions: NotRequired[DefaultEmptyList[StatusTransition]]
    lifecycle_configurations: NotRequired[DefaultEmptyList[LifecycleConfiguration]]
    work_items: DefaultEmptyList[WorkItem]
    collections: NotRequired[DefaultEmptyList[Collection]]
    memberships: NotRequired[DefaultEmptyList[Membership]]
    relationships: NotRequired[DefaultEmptyList[Relationship]]
    work_blockers: NotRequired[DefaultEmptyList[WorkBlocker]]
    assignments: NotRequired[DefaultEmptyList[Assignment]]
    labels: NotRequired[DefaultEmptyList[Label]]
    label_links: NotRequired[DefaultEmptyList[LabelLink]]
    knowledge_records: NotRequired[DefaultEmptyList[KnowledgeRecord]]
    acceptance_criteria: NotRequired[DefaultEmptyList[AcceptanceCriterion]]
    work_definition_baselines: NotRequired[DefaultEmptyList[WorkDefinitionBaseline]]
    work_results: NotRequired[DefaultEmptyList[WorkResult]]
    evidence_associations: NotRequired[DefaultEmptyList[EvidenceAssociation]]
    criterion_assessments: NotRequired[DefaultEmptyList[CriterionAssessment]]
    outcome_acceptances: NotRequired[DefaultEmptyList[OutcomeAcceptance]]
    evidence: NotRequired[DefaultEmptyList[Evidence]]
    outcome_assessments: NotRequired[DefaultEmptyList[OutcomeAssessment]]
    comments: NotRequired[DefaultEmptyList[Comment]]
    revisions: NotRequired[DefaultEmptyList[Revision]]
    activity_events: NotRequired[DefaultEmptyList[ActivityEvent]]
    saved_views: NotRequired[DefaultEmptyList[SavedView]]
    work_templates: NotRequired[DefaultEmptyList["WorkTemplate"]]
    recurrence_definitions: NotRequired[DefaultEmptyList["RecurrenceDefinition"]]
    recurrence_occurrences: NotRequired[DefaultEmptyList["RecurrenceOccurrence"]]


CollectionKind = Literal["list", "portfolio", "iteration", "release", "category"]


@with_config(_STRICT_OBJECT)
class CreateCollection(TypedDict):
    name: NonEmptyText
    workspace_id: NotRequired[UUIDText]
    description: NotRequired[str]
    kind: NotRequired[
        Annotated[CollectionKind, Field(json_schema_extra={"default": "list"})]
    ]
    parent_collection_id: NotRequired[UUIDText | None]
    start_at: NotRequired[DateTimeText | None]
    end_at: NotRequired[DateTimeText | None]
    metadata: NotRequired[DefaultMetadata]


@with_config(_STRICT_OBJECT)
class CollectionPatch(TypedDict, total=False):
    name: NonEmptyText
    description: str
    kind: CollectionKind
    start_at: DateTimeText | None
    end_at: DateTimeText | None
    metadata: JsonObject


@with_config(_STRICT_OBJECT)
class MemberEntry(TypedDict):
    membership: Membership
    collection: Collection
    item: WorkItem


@with_config(_STRICT_OBJECT)
class WorkTreeNode(TypedDict):
    item: WorkItem
    children: list["WorkTreeNode"]
    has_more_children: bool


@with_config(_STRICT_OBJECT)
class WorkTree(TypedDict):
    roots: list[WorkTreeNode]
    truncated: bool


@with_config(_STRICT_OBJECT)
class CollectionTreeNode(TypedDict):
    collection: Collection
    children: list["CollectionTreeNode"]
    has_more_children: bool


@with_config(_STRICT_OBJECT)
class CollectionTree(TypedDict):
    roots: list[CollectionTreeNode]
    truncated: bool


class _Page(TypedDict):
    total: NonNegativeInteger
    limit: PositiveInteger
    offset: NonNegativeInteger
    has_more: bool


@with_config(_STRICT_OBJECT)
class WorkItemPage(_Page):
    items: list[WorkItem]


@with_config(_STRICT_OBJECT)
class MemberPage(_Page):
    items: list[MemberEntry]


@with_config(_STRICT_OBJECT)
class OrganizationContext(TypedDict):
    workspace: Workspace
    item: WorkItem
    parent: WorkItem | None
    ancestors: WorkItemPage
    children: WorkItemPage
    memberships: MemberPage


@with_config(_STRICT_OBJECT)
class DecompositionResult(TypedDict):
    parent: WorkItem
    children: list[WorkItem]


@with_config(_STRICT_OBJECT)
class BulkResult(TypedDict):
    items: list[WorkItem]


@with_config(_STRICT_OBJECT)
class ActivityPage(_Page):
    items: list[ActivityEvent]


@with_config(_STRICT_OBJECT)
class RelationshipPage(_Page):
    items: list[Relationship]


@with_config(_STRICT_OBJECT)
class IntakeContext(TypedDict):
    organization: OrganizationContext
    original_content: str | None
    provenance: Provenance
    source_work_item: WorkItem | None
    duplicate_target: WorkItem | None
    superseded_by: Relationship | None
    supersedes: RelationshipPage
    deferral: Deferral | None
    activity: ActivityPage


@with_config(_STRICT_OBJECT)
class IntakeSummary(TypedDict):
    total: NonNegativeInteger
    by_disposition: dict[str, NonNegativeInteger]
    by_maturity: dict[str, NonNegativeInteger]
    by_origin: dict[str, NonNegativeInteger]
    by_work_type: dict[str, NonNegativeInteger]


DiscoveredWork = intake_validation.DiscoveredWork
FollowUpWork = intake_validation.FollowUpWork
RefinementPatch = intake_validation.RefinementPatch
TriageCommand = intake_validation.TriageCommand
ChildDefinition = intake_validation.ChildDefinition
BulkTriageEntry = intake_validation.BulkTriageEntry
BulkDispositionEntry = intake_validation.BulkDispositionEntry
IntakeQuery = WorkItemQueryInput


@with_config(_STRICT_OBJECT)
class DecompositionCommand(TypedDict):
    workspace_id: UUIDText
    parent_id: UUIDText
    children: Annotated[list[ChildDefinition], Field(min_length=1)]
    expected_version: PositiveInteger
    idempotency_key: NotRequired[NonEmptyText]


@with_config(_STRICT_OBJECT)
class BulkCaptureCommand(TypedDict):
    commands: Annotated[list[intake_validation.BulkCaptureEntry], Field(min_length=1)]
    idempotency_key: NotRequired[NonEmptyText]


@with_config(_STRICT_OBJECT)
class BulkTriageCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[BulkTriageEntry], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkDispositionCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[BulkDispositionEntry], Field(min_length=1)]


CreateStatusDefinition = lifecycle_validation.CreateStatusDefinition
StatusDefinitionPatch = lifecycle_validation.StatusDefinitionPatch
CreateStatusTransition = lifecycle_validation.CreateStatusTransition
StatusTransitionPatch = lifecycle_validation.StatusTransitionPatch
StatusTransitionQuery = lifecycle_validation.StatusTransitionQuery
LifecycleDefaultsPatch = lifecycle_validation.LifecycleDefaultsPatch
LifecycleHistoryQuery = lifecycle_validation.LifecycleHistoryQuery
LifecycleQuery = WorkItemQueryInput
LifecycleCommand = lifecycle_validation.LifecycleEntry
TransitionWorkItemCommand = lifecycle_validation.TransitionEntry
ReopenWorkItemCommand = lifecycle_validation.ReopenEntry


@with_config(_STRICT_OBJECT)
class BulkLifecycleCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[LifecycleCommand], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkTransitionCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[TransitionWorkItemCommand], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkReopenCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[ReopenWorkItemCommand], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class StatusMigrationCommand(TypedDict):
    workspace_id: UUIDText
    from_status_id: UUIDText
    to_status_id: UUIDText
    commands: Annotated[
        list[lifecycle_validation.StatusMigrationEntry], Field(min_length=1)
    ]
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class StatusSnapshot(TypedDict):
    id: UUIDText
    key: NonEmptyText
    name: NonEmptyText
    category: lifecycle_validation.StatusCategoryInput


@with_config(_STRICT_OBJECT)
class LifecycleHistoryEntry(TypedDict):
    work_item_id: UUIDText
    previous: StatusSnapshot
    destination: StatusSnapshot
    actor_id: UUIDText
    occurred_at: DateTimeText
    event_type: Literal[
        "work_item.status_changed",
        "work_item.started",
        "work_item.paused",
        "work_item.lifecycle_resumed",
        "work_item.completed",
        "work_item.cancelled",
        "work_item.reopened",
        "work_item.status_migrated",
    ]
    reason: NotRequired[str | None]
    version: PositiveInteger
    definition_revision: PositiveInteger
    changes: JsonObject


@with_config(_STRICT_OBJECT)
class LifecycleHistoryPage(_Page):
    items: list[LifecycleHistoryEntry]


@with_config(_STRICT_OBJECT)
class LifecycleSummary(TypedDict):
    pending: NonNegativeInteger
    active: NonNegativeInteger
    completed: NonNegativeInteger
    cancelled: NonNegativeInteger
    total: NonNegativeInteger
    outstanding: NonNegativeInteger
    completion_ratio: Annotated[float, Field(ge=0, le=1)] | None
    terminal_ratio: Annotated[float, Field(ge=0, le=1)] | None
    has_outstanding: bool


@with_config(_STRICT_OBJECT)
class AllowedTransition(TypedDict):
    destination: StatusDefinition
    rule_id: UUIDText | None
    reason_required: bool
    reopening_required: bool


@with_config(_STRICT_OBJECT)
class LifecycleContext(TypedDict):
    item: WorkItem
    status: StatusDefinition
    category: lifecycle_validation.StatusCategoryInput
    allowed_transitions: list[AllowedTransition]
    history: LifecycleHistoryPage
    children: LifecycleSummary
    descendants: LifecycleSummary


CreateRelationship = relationship_validation.CreateRelationship
RelationshipPatch = relationship_validation.RelationshipPatch
RelationshipQuery = relationship_validation.RelationshipQueryInput
AddDependency = relationship_validation.AddDependency
RemoveRelationship = relationship_validation.RemoveRelationship
CreateWorkBlocker = relationship_validation.CreateWorkBlocker
WorkBlockerPatch = relationship_validation.WorkBlockerPatch
WorkBlockerQuery = relationship_validation.WorkBlockerQueryInput
DependencyGraphQuery = relationship_validation.DependencyGraphQueryInput
DependencyPathQuery = relationship_validation.DependencyPathQueryInput
DependencyImpactQuery = relationship_validation.DependencyGraphQueryInput
DependencyChange = relationship_validation.DependencyChange
CoordinationQuery = relationship_validation.CoordinationQueryInput
DependencyReadinessQuery = WorkItemQueryInput


@with_config(_STRICT_OBJECT)
class BulkCreateRelationships(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[CreateRelationship], Field(min_length=1)]
    idempotency_key: NotRequired[NonEmptyText]


@with_config(_STRICT_OBJECT)
class BulkAddDependencies(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[AddDependency], Field(min_length=1)]
    idempotency_key: NotRequired[NonEmptyText]


@with_config(_STRICT_OBJECT)
class BulkRemoveRelationships(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[RemoveRelationship], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class ReplaceDependencyCommand(TypedDict):
    workspace_id: UUIDText
    dependency_id: UUIDText
    new_prerequisite_id: UUIDText
    expected_version: PositiveInteger
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class DependencyOrderQuery(TypedDict):
    work_item_ids: Annotated[list[UUIDText], Field(min_length=1)]
    include_external_prerequisites: NotRequired[bool]
    priority_tiebreak: NotRequired[bool]


@with_config(_STRICT_OBJECT)
class ActionableWorkQuery(TypedDict, total=False):
    query: WorkItemQueryInput
    profile: relationship_validation.ActionableProfile


BlockerReason = Literal[
    "PREREQUISITE_MISSING",
    "PREREQUISITE_STATUS_MISSING",
    "PREREQUISITE_DELETED",
    "PREREQUISITE_DUPLICATE",
    "PREREQUISITE_SUPERSEDED",
    "PREREQUISITE_ARCHIVED_INCOMPLETE",
    "PREREQUISITE_CANCELLED",
    "PREREQUISITE_ACTIVE",
    "PREREQUISITE_PENDING",
    "EXPLICIT_BLOCKER",
]


@with_config(_STRICT_OBJECT)
class BlockerInfo(TypedDict):
    kind: Literal["prerequisite", "explicit"]
    reason_code: BlockerReason
    relationship_id: NotRequired[UUIDText | None]
    prerequisite_id: NotRequired[UUIDText | None]
    explicit_blocker_id: NotRequired[UUIDText | None]
    description: NotRequired[str | None]
    integrity_error: NotRequired[bool]


@with_config(_STRICT_OBJECT)
class DependencyInfo(TypedDict):
    relationship: Relationship
    reason_code: BlockerReason | None
    prerequisite_ready: NotRequired[bool | None]
    satisfied: NotRequired[bool]
    inconsistent_completion: NotRequired[bool]


class _DependencyCounts(TypedDict):
    prerequisite_count: NonNegativeInteger
    unsatisfied_count: NonNegativeInteger
    explicit_blocker_count: NonNegativeInteger
    satisfied_count: NotRequired[NonNegativeInteger]
    total_blockers: NotRequired[NonNegativeInteger]
    ready: NotRequired[bool]


@with_config(_STRICT_OBJECT)
class DependencyReadiness(_DependencyCounts):
    work_item_id: UUIDText
    blockers: list[BlockerInfo]
    truncated: NotRequired[bool]


@with_config(_STRICT_OBJECT)
class BlockerSummary(_DependencyCounts):
    by_reason: dict[BlockerReason, NonNegativeInteger]


@with_config(_STRICT_OBJECT)
class DependencySummary(TypedDict):
    total: NonNegativeInteger
    ready: NonNegativeInteger
    blocked: NonNegativeInteger
    with_prerequisites: NonNegativeInteger
    with_dependents: NonNegativeInteger
    with_unsatisfied_prerequisites: NonNegativeInteger
    with_explicit_blockers: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class DependencyPage(_Page):
    items: list[DependencyInfo]


@with_config(_STRICT_OBJECT)
class BlockerPage(_Page):
    items: list[BlockerInfo]


@with_config(_STRICT_OBJECT)
class WorkBlockerPage(_Page):
    items: list[WorkBlocker]


@with_config(_STRICT_OBJECT)
class DependencyNode(TypedDict):
    work_item: WorkItem
    depth: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class DependencyEdge(TypedDict):
    id: UUIDText
    source_id: UUIDText
    target_id: UUIDText


@with_config(_STRICT_OBJECT)
class DependencyGraph(TypedDict):
    root_id: UUIDText
    direction: relationship_validation.RelationshipDirectionInput
    nodes: list[DependencyNode]
    edges: list[DependencyEdge]
    truncated: bool


@with_config(_STRICT_OBJECT)
class DependencyPaths(TypedDict):
    source_id: UUIDText
    target_id: UUIDText
    paths: list[list[UUIDText]]
    truncated: bool


@with_config(_STRICT_OBJECT)
class DependencyOrder(TypedDict):
    ordered_work_item_ids: list[UUIDText]
    dependency_layers: list[list[UUIDText]]
    external_prerequisites: list[UUIDText]
    unsatisfied_external_prerequisites: list[UUIDText]


@with_config(_STRICT_OBJECT)
class DependencyEffect(TypedDict):
    dependent_id: UUIDText
    relationship_id: UUIDText | None
    lifecycle_category: lifecycle_validation.StatusCategoryInput
    present_before: bool
    present_after: bool
    reason_before: BlockerReason | None
    reason_after: BlockerReason | None
    blocker_count_before: NonNegativeInteger
    blocker_count_after: NonNegativeInteger
    ready_before: NotRequired[bool]
    ready_after: NotRequired[bool]
    satisfied_before: NotRequired[bool | None]
    satisfied_after: NotRequired[bool | None]


@with_config(_STRICT_OBJECT)
class DependencyImpact(TypedDict):
    target_work_item_id: UUIDText
    scenario: (
        Literal[
            "reopen_prerequisite",
            "cancel_prerequisite",
            "delete_prerequisite",
            "supersede_prerequisite",
            "add_dependency",
            "remove_dependency",
        ]
        | None
    )
    direct_dependents: list[DependencyEffect]
    transitive_dependents: list[DependencyNode]
    truncated: bool
    completed_dependents_affected: NotRequired[list[UUIDText]]
    active_dependents_affected: NotRequired[list[UUIDText]]


@with_config(_STRICT_OBJECT)
class CoordinationContext(TypedDict):
    work_item: WorkItem
    relationships: RelationshipPage
    prerequisites: DependencyPage
    dependents: DependencyPage
    blockers: BlockerPage
    readiness: DependencyReadiness
    lifecycle_category: lifecycle_validation.StatusCategoryInput
    maturity: NotRequired[Literal["captured", "classified", "defined", "prepared"]]
    disposition: NotRequired[Literal["inbox", "backlog", "selected", "deferred"]]
    truncated: NotRequired[bool]


@with_config(_STRICT_OBJECT)
class DependencyDiscoveryContext(TypedDict):
    target: ResourceRef
    resource_version: PositiveInteger
    ready: bool
    prerequisites: list[DependencyInfo]
    dependents: list[DependencyInfo]
    blockers: list[BlockerInfo]
    incomplete: bool
    prerequisites_have_more: bool
    dependents_have_more: bool


PlanningPatch = planning_validation.PlanningPatch
PlanningHistoryQuery = planning_validation.PlanningHistoryQuery
CreateMilestone = planning_validation.CreateMilestone
PlanningQuery = WorkItemQueryInput
PlanningHorizonQuery = planning_validation.PlanningHorizonQuery
CalendarQuery = planning_validation.CalendarCommand
TimelineQuery = planning_validation.CalendarCommand
PlanningEvaluation = planning_validation.PlanningEvaluation
PlanningContextQuery = planning_validation.PlanningContextQuery
PlanningPatchEntry = planning_validation.PlanningPatchEntry
SetPriorityEntry = planning_validation.SetPriorityEntry
SetDueEntry = planning_validation.SetDueEntry
SetEstimateEntry = planning_validation.SetEstimateEntry
ReportProgressEntry = planning_validation.ReportProgressEntry


@with_config(_STRICT_OBJECT)
class BulkPlanningCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[PlanningPatchEntry], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkPriorityCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[SetPriorityEntry], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkDueDatesCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[SetDueEntry], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkEffortEstimatesCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[SetEstimateEntry], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkProgressCommand(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[ReportProgressEntry], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class SetPlanningWindowCommand(TypedDict):
    work_item_id: UUIDText
    expected_version: PositiveInteger
    planned_start_at: NotRequired[planning_validation.PlanningDate | None]
    planned_end_at: NotRequired[planning_validation.PlanningDate | None]
    timezone: NotRequired[NonEmptyText]
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class SetDueDateCommand(TypedDict):
    work_item_id: UUIDText
    expected_version: PositiveInteger
    due_at: planning_validation.PlanningDate | None
    timezone: NotRequired[NonEmptyText]
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class SetActualEffortCommand(TypedDict):
    work_item_id: UUIDText
    expected_version: PositiveInteger
    minutes: MinuteCount | None
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class AddActualEffortCommand(TypedDict):
    work_item_id: UUIDText
    expected_version: PositiveInteger
    minutes: Annotated[MinuteCount, Field(gt=0)]
    reason: NotRequired[str]
    idempotency_key: NotRequired[NonEmptyText]


@with_config(_STRICT_OBJECT)
class CorrectActualEffortCommand(TypedDict):
    work_item_id: UUIDText
    expected_version: PositiveInteger
    minutes: MinuteCount | None
    reason: NonEmptyText


@with_config(_STRICT_OBJECT)
class CorrectWorkProgressCommand(TypedDict):
    work_item_id: UUIDText
    expected_version: PositiveInteger
    percent: ReportedPercent | None
    reason: NonEmptyText
    note: NotRequired[str | None]


@with_config(_STRICT_OBJECT)
class EffortChange(TypedDict):
    before: MinuteCount | None
    after: MinuteCount | None
    actor_id: UUIDText
    occurred_at: DateTimeText
    reason: str | None
    version: PositiveInteger


@with_config(_STRICT_OBJECT)
class ProgressChange(TypedDict):
    before: Progress | None
    after: Progress | None
    actor_id: UUIDText
    occurred_at: DateTimeText
    reason: str | None
    version: PositiveInteger


@with_config(_STRICT_OBJECT)
class CompletionTiming(TypedDict):
    completed_at: DateTimeText
    deadline_at_completion: DateTimeText | None
    late: NotRequired[bool | None]


@with_config(_STRICT_OBJECT)
class WorkTemporalState(TypedDict):
    as_of: DateTimeText
    due_soon_until: DateTimeText
    overdue: bool
    due_soon: bool
    planned_start_reached: bool
    planned_start_missed: bool
    planned_end_missed: bool
    planned_end_after_due: bool
    completed_late: bool | None
    completed_late_against_current_due: bool | None
    last_completion: CompletionTiming | None


AggregationScope = Literal[
    "direct_children",
    "descendants",
    "leaf_descendants",
    "workspace",
    "collection_members",
]


@with_config(_STRICT_OBJECT)
class ProgressSummary(TypedDict):
    scope: AggregationScope
    included_count: NonNegativeInteger
    reported_count: NonNegativeInteger
    unknown_count: NonNegativeInteger
    excluded_count: NonNegativeInteger
    average_reported_percent: Annotated[float, Field(ge=0, le=100)] | None
    coverage_ratio: Ratio | None


@with_config(_STRICT_OBJECT)
class WeightedProgressSummary(TypedDict):
    scope: AggregationScope
    weighted_percent: Annotated[float, Field(ge=0, le=100)] | None
    included_effort: NonNegativeInteger
    total_known_estimated_effort: NonNegativeInteger
    included_count: NonNegativeInteger
    eligible_count: NonNegativeInteger
    excluded_count: NonNegativeInteger
    unknown_estimate_count: NonNegativeInteger
    unknown_progress_count: NonNegativeInteger
    zero_effort_count: NonNegativeInteger
    effort_coverage_ratio: Ratio | None
    work_item_coverage_ratio: Ratio | None


@with_config(_STRICT_OBJECT)
class EffortSummary(TypedDict):
    scope: AggregationScope
    total_known_estimated_effort: NonNegativeInteger
    total_known_actual_effort: NonNegativeInteger
    estimated_effort_coverage: Ratio | None
    actual_effort_coverage: Ratio | None
    comparable_count: NonNegativeInteger
    effort_variance: int | None
    effort_consumption_ratio: Annotated[float, Field(ge=0)] | None


@with_config(_STRICT_OBJECT)
class PlanningSummary(TypedDict):
    scope: AggregationScope
    as_of: DateTimeText
    due_soon_until: DateTimeText
    upcoming_milestones_until: DateTimeText
    total: NonNegativeInteger
    outstanding: NonNegativeInteger
    by_priority: dict[PriorityInput, NonNegativeInteger]
    overdue: NonNegativeInteger
    due_soon: NonNegativeInteger
    without_deadline: NonNegativeInteger
    without_estimate: NonNegativeInteger
    without_actual_effort: NonNegativeInteger
    without_progress: NonNegativeInteger
    conflicts: NonNegativeInteger
    upcoming_milestones: NonNegativeInteger
    progress: ProgressSummary
    weighted_progress: WeightedProgressSummary
    effort: EffortSummary


@with_config(_STRICT_OBJECT)
class CalendarEntry(TypedDict):
    work_item_id: UUIDText
    title: NonEmptyText
    event_kind: planning_validation.CalendarKind
    occurs_at: DateTimeText
    lifecycle_category: lifecycle_validation.StatusCategoryInput
    priority: PriorityInput
    local_date: Annotated[str, Field(json_schema_extra={"format": "date"})]


@with_config(_STRICT_OBJECT)
class TimelineEntry(TypedDict):
    work_item_id: UUIDText
    title: NonEmptyText
    planned_start_at: DateTimeText | None
    planned_end_at: DateTimeText | None
    due_at: DateTimeText | None
    started_at: DateTimeText | None
    completed_at: DateTimeText | None
    cancelled_at: DateTimeText | None
    parent_id: UUIDText | None
    local_date: Annotated[str, Field(json_schema_extra={"format": "date"})] | None


@with_config(_STRICT_OBJECT)
class PlanningConflict(TypedDict):
    code: Literal[
        "WORK_PLANNED_END_AFTER_DUE",
        "DEFERRAL_REVIEW_AFTER_DUE",
        "PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_START",
        "PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_DUE",
    ]
    work_item_id: UUIDText
    conflicting_at: DateTimeText
    compared_with: DateTimeText
    prerequisite_id: UUIDText | None
    dependency_id: UUIDText | None


@with_config(_STRICT_OBJECT)
class PlanningConflictPage(_Page):
    items: list[PlanningConflict]
    truncated: NotRequired[bool]


@with_config(_STRICT_OBJECT)
class PlanningContext(TypedDict):
    work_item: WorkItem
    temporal_state: WorkTemporalState
    dependency_readiness: DependencyReadiness
    planning_conflicts: PlanningConflictPage
    descendant_progress: ProgressSummary
    weighted_progress: WeightedProgressSummary
    effort_summary: EffortSummary
    descendants_truncated: bool


@with_config(_STRICT_OBJECT)
class CalendarPage(_Page):
    items: list[CalendarEntry]


@with_config(_STRICT_OBJECT)
class TimelinePage(_Page):
    items: list[TimelineEntry]


CreateActor = accountability_validation.CreateActor
ActorPatch = accountability_validation.ActorPatch
ActorQuery = accountability_validation.ActorQueryInput
ExternalIdentityInput = accountability_validation.ExternalIdentityInput
CreateAssignment = accountability_validation.CreateAssignment
AssignmentPatch = accountability_validation.AssignmentPatch
AssignmentQuery = accountability_validation.AssignmentQueryInput
ActorActivityQuery = accountability_validation.ActorActivityQueryInput
AccountabilityIssueQuery = accountability_validation.AccountabilityIssueQuery
AccountabilityContextQuery = accountability_validation.AccountabilityContextQuery
ActorWorkQuery = WorkItemQueryInput
WorkloadQuery = WorkItemQueryInput
EndAssignment = accountability_validation.EndAssignmentEntry
AssignWork = accountability_validation.AssignWorkEntry
ReassignWork = accountability_validation.ReassignWorkEntry
SetOwner = accountability_validation.SetOwnerEntry


@with_config(_STRICT_OBJECT)
class UpdateActorCommand(TypedDict):
    actor_id: UUIDText
    expected_version: PositiveInteger
    patch: ActorPatch


@with_config(_STRICT_OBJECT)
class SetActorActiveCommand(TypedDict):
    actor_id: UUIDText
    expected_version: PositiveInteger
    active: bool
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class ActorExternalIdentityCommand(ExternalIdentityInput):
    actor_id: UUIDText
    expected_version: PositiveInteger


@with_config(_STRICT_OBJECT)
class SetWorkspaceSystemActorCommand(TypedDict):
    actor_id: UUIDText
    expected_version: PositiveInteger
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class UpdateAssignmentCommand(TypedDict):
    assignment_id: UUIDText
    expected_version: PositiveInteger
    patch: AssignmentPatch


@with_config(_STRICT_OBJECT)
class ClearOwnerCommand(TypedDict):
    work_item_id: UUIDText
    expected_owner_assignment_id: UUIDText | None
    expected_owner_assignment_version: PositiveInteger | None
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class TransferOwnershipCommand(TypedDict):
    work_item_id: UUIDText
    new_actor_id: UUIDText
    expected_owner_assignment_id: UUIDText
    expected_owner_assignment_version: PositiveInteger
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class DelegateWorkCommand(TypedDict):
    work_item_id: UUIDText
    delegating_actor_id: UUIDText
    delegate_actor_id: UUIDText
    role: accountability_validation.DelegatedRoleInput
    expected_source_assignment_version: PositiveInteger
    source_assignment_id: NotRequired[UUIDText | None]
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class BulkCreateAssignments(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[CreateAssignment], Field(min_length=1)]
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT_OBJECT)
class BulkEndAssignments(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[EndAssignment], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkAssignWork(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[AssignWork], Field(min_length=1)]
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT_OBJECT)
class BulkReassignWork(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[ReassignWork], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class BulkSetWorkOwners(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[SetOwner], Field(min_length=1)]


@with_config(_STRICT_OBJECT)
class AssignmentPage(_Page):
    items: list[Assignment]


@with_config(_STRICT_OBJECT)
class ExternalIdentityPage(_Page):
    items: list[ExternalIdentity]


@with_config(_STRICT_OBJECT)
class AssignmentParticipant(TypedDict):
    assignment: Assignment
    actor: Actor


@with_config(_STRICT_OBJECT)
class AncestorResponsibility(TypedDict):
    participant: AssignmentParticipant
    ancestor_id: UUIDText
    depth: PositiveInteger


@with_config(_STRICT_OBJECT)
class AncestorResponsibilityPage(_Page):
    items: list[AncestorResponsibility]


@with_config(_STRICT_OBJECT)
class ReassignmentResult(TypedDict):
    previous_assignment: Assignment
    new_assignment: Assignment


@with_config(_STRICT_OBJECT)
class ActorWorkMatch(TypedDict):
    work_item: WorkItem
    matching_assignments: AssignmentPage


@with_config(_STRICT_OBJECT)
class ActorWorkload(TypedDict):
    actor_id: UUIDText
    as_of: DateTimeText
    due_soon_until: DateTimeText
    unique_associated_work_count: NonNegativeInteger
    by_role: dict[AssignmentRoleInput, NonNegativeInteger]
    outstanding_assigned_count: NonNegativeInteger
    pending_count: NonNegativeInteger
    active_count: NonNegativeInteger
    paused_count: NonNegativeInteger
    blocked_count: NonNegativeInteger
    ready_count: NonNegativeInteger
    deferred_count: NonNegativeInteger
    selected_count: NonNegativeInteger
    overdue_count: NonNegativeInteger
    due_soon_count: NonNegativeInteger
    associated_estimated_effort_minutes: NonNegativeInteger
    unknown_estimate_count: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class ActorWorkloadPage(_Page):
    items: list[ActorWorkload]


@with_config(_STRICT_OBJECT)
class WorkloadTotals(TypedDict):
    unique_work_count: NonNegativeInteger
    unique_responsibility_work_count: NonNegativeInteger
    unique_assigned_work_count: NonNegativeInteger
    unique_owned_work_count: NonNegativeInteger
    outstanding_work_count: NonNegativeInteger
    associated_estimated_effort_minutes: NonNegativeInteger
    unknown_estimate_count: NonNegativeInteger
    by_role: dict[AssignmentRoleInput, NonNegativeInteger]


@with_config(_STRICT_OBJECT)
class WorkloadSummary(TypedDict):
    scope: Literal["workspace", "project", "collection"]
    scope_id: UUIDText
    as_of: DateTimeText
    due_soon_until: DateTimeText
    totals: WorkloadTotals
    actors: ActorWorkloadPage


@with_config(_STRICT_OBJECT)
class AccountabilityIssue(TypedDict):
    work_item_id: UUIDText
    kind: accountability_validation.IssueKindInput
    role: AssignmentRoleInput
    actor_id: UUIDText | None
    assignment_id: UUIDText | None


@with_config(_STRICT_OBJECT)
class AccountabilityIssuePage(_Page):
    items: list[AccountabilityIssue]


@with_config(_STRICT_OBJECT)
class IdentifierPage(_Page):
    items: list[UUIDText]


@with_config(_STRICT_OBJECT)
class ActorRetirementImpact(TypedDict):
    actor: Actor
    outstanding_owned_work: WorkItemPage
    outstanding_assigned_work: WorkItemPage
    other_active_responsibilities: AssignmentPage
    required_default_references: list[str]
    affected_projects: IdentifierPage
    affected_collections: IdentifierPage
    truncated: bool


@with_config(_STRICT_OBJECT)
class ActorContext(TypedDict):
    actor: Actor
    external_identities: ExternalIdentityPage
    active_assignments: AssignmentPage
    workload: ActorWorkload
    recent_activity: ActivityPage
    accountability_issues: AccountabilityIssuePage
    truncated: bool


@with_config(_STRICT_OBJECT)
class AccountableWork(TypedDict):
    work_item: WorkItem
    owner: AssignmentParticipant | None
    participants: list[AssignmentParticipant]
    issues: list[AccountabilityIssue]
    truncated: bool


@with_config(_STRICT_OBJECT)
class WorkAccountabilityContext(TypedDict):
    accountability: AccountableWork
    assignments: AssignmentPage
    ancestor_responsibilities: AncestorResponsibilityPage
    accountability_issues: AccountabilityIssuePage
    ancestor_depth_truncated: bool
    truncated: bool


@with_config(_STRICT_OBJECT)
class AssignmentContext(TypedDict):
    assignment: Assignment
    work_item: WorkItem
    actor: Actor
    created_by: Actor
    ended_by: Actor | None
    delegated_from: Assignment | None
    recent_activity: ActivityPage
    truncated: bool


CreateKnowledgeRecord = knowledge_validation.CreateKnowledgeRecord
CreateDecision = knowledge_validation.CreateDecision
RecordFinding = knowledge_validation.RecordFinding
CreateAssumption = knowledge_validation.CreateAssumption
CreateRisk = knowledge_validation.CreateRisk
KnowledgePatch = knowledge_validation.KnowledgePatch
KnowledgeQuery = knowledge_validation.KnowledgeQueryInput
KnowledgeScopeInput = knowledge_validation.KnowledgeScopeInput
ApplicabilityQuery = knowledge_validation.ApplicabilityQueryInput
KnowledgeContextQuery = knowledge_validation.KnowledgeContextQueryInput
DecisionCorrection = knowledge_validation.DecisionCorrection
WorkFromFinding = knowledge_validation.WorkFromFinding


@with_config(_STRICT_OBJECT)
class KnowledgeUpdateCommand(TypedDict):
    record_id: UUIDText
    expected_version: PositiveInteger
    patch: KnowledgePatch


@with_config(_STRICT_OBJECT)
class KnowledgeScopeChangeCommand(TypedDict):
    record_id: UUIDText
    expected_version: PositiveInteger
    scope: KnowledgeScopeInput


@with_config(_STRICT_OBJECT)
class KnowledgeReferenceCommand(TypedDict):
    record_id: UUIDText
    expected_version: PositiveInteger
    reference: ExternalReference


@with_config(_STRICT_OBJECT)
class DecisionAcceptanceCommand(TypedDict):
    decision_id: UUIDText
    expected_version: PositiveInteger
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class DecisionReasonCommand(TypedDict):
    decision_id: UUIDText
    expected_version: PositiveInteger
    reason: NonEmptyText


@with_config(_STRICT_OBJECT)
class DecisionCorrectionCommand(DecisionReasonCommand):
    patch: DecisionCorrection


@with_config(_STRICT_OBJECT)
class SupersedeDecisionCommand(TypedDict):
    previous_decision_id: UUIDText
    replacement_decision_id: UUIDText
    expected_previous_version: PositiveInteger
    expected_replacement_version: PositiveInteger
    reason: NonEmptyText


@with_config(_STRICT_OBJECT)
class AssumptionAssessmentCommand(TypedDict):
    record_id: UUIDText
    expected_version: PositiveInteger
    assessment: knowledge_validation.AssessmentInput
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class RiskStatusCommand(TypedDict):
    record_id: UUIDText
    expected_version: PositiveInteger
    status: knowledge_validation.RiskStatusInput
    reason: NotRequired[str]


@with_config(_STRICT_OBJECT)
class BulkCreateKnowledgeRecords(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[CreateKnowledgeRecord], Field(min_length=1)]
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT_OBJECT)
class BulkUpdateKnowledgeRecords(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[
        list[knowledge_validation.BulkKnowledgeUpdate], Field(min_length=1)
    ]


@with_config(_STRICT_OBJECT)
class BulkArchiveKnowledgeRecords(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[
        list[knowledge_validation.BulkKnowledgeArchive], Field(min_length=1)
    ]


BulkLinkKnowledge = BulkCreateRelationships


@with_config(_STRICT_OBJECT)
class DecisionContentSnapshot(TypedDict):
    title: NonEmptyText
    summary: str
    content: str
    scope: KnowledgeScope
    details: DecisionContent
    references: list[ExternalReference]


@with_config(_STRICT_OBJECT)
class DecisionRevision(TypedDict):
    workspace_id: UUIDText
    record_id: UUIDText
    content_revision: PositiveInteger
    recorded_by: UUIDText
    recorded_at: DateTimeText
    snapshot: DecisionContentSnapshot
    reason: str | None


@with_config(_STRICT_OBJECT)
class AcceptedDecisionSnapshot(TypedDict):
    revision: DecisionRevision
    accepted_by: UUIDText
    accepted_at: DateTimeText


@with_config(_STRICT_OBJECT)
class DecisionSupersessionResult(TypedDict):
    previous_decision: DecisionRecord
    replacement_decision: DecisionRecord
    relationship: Relationship


@with_config(_STRICT_OBJECT)
class DecisionSupersessionChain(TypedDict):
    records: list[DecisionRecord]
    relationships: list[Relationship]
    truncated: bool


@with_config(_STRICT_OBJECT)
class KnowledgePage(_Page):
    items: list[KnowledgeRecord]


@with_config(_STRICT_OBJECT)
class ApplicabilityReason(TypedDict):
    kind: Literal[
        "workspace_scope",
        "work_item_scope",
        "ancestor_scope",
        "descendant_scope",
        "collection_scope",
        "applies_to",
        "work_relationship",
        "origin_relationship",
        "provenance",
        "external_reference",
    ]
    resource_id: UUIDText | None
    distance: NonNegativeInteger | None
    relationship_id: UUIDText | None
    relationship_kind: relationship_validation.RelationshipKindInput | None
    direct: bool


@with_config(_STRICT_OBJECT)
class ApplicableKnowledge(TypedDict):
    record: KnowledgeRecord
    applicability_reasons: list[ApplicabilityReason]
    directly_associated: bool
    scope_distance: NonNegativeInteger | None
    reasons_truncated: bool


@with_config(_STRICT_OBJECT)
class ApplicableKnowledgePage(_Page):
    items: list[ApplicableKnowledge]


@with_config(_STRICT_OBJECT)
class KnowledgeReferencePage(_Page):
    items: list[ExternalReference]


@with_config(_STRICT_OBJECT)
class RelatedWork(TypedDict):
    relationship: Relationship
    work_item: WorkItem


@with_config(_STRICT_OBJECT)
class KnowledgeRelatedWork(RelatedWork):
    pass


@with_config(_STRICT_OBJECT)
class KnowledgeRelatedWorkPage(_Page):
    items: list[KnowledgeRelatedWork]


@with_config(_STRICT_OBJECT)
class KnowledgeContext(TypedDict):
    record: KnowledgeRecord
    relationships: RelationshipPage
    related_work: KnowledgeRelatedWorkPage
    scoped_work: WorkItem | None
    source_work: WorkItem | None
    current_decision: DecisionRecord | None
    references: KnowledgeReferencePage
    recent_activity: ActivityPage
    truncated: bool


@with_config(_STRICT_OBJECT)
class WorkKnowledgeContext(TypedDict):
    work_item: WorkItem
    directly_associated_records: ApplicableKnowledgePage
    applicable_decisions: ApplicableKnowledgePage
    findings: ApplicableKnowledgePage
    documents: ApplicableKnowledgePage
    assumptions: ApplicableKnowledgePage
    risks: ApplicableKnowledgePage
    notes: ApplicableKnowledgePage
    references: KnowledgeReferencePage
    historical_decisions: ApplicableKnowledgePage
    truncated: bool


@with_config(_STRICT_OBJECT)
class KnowledgeSummary(TypedDict):
    total: NonNegativeInteger
    by_kind: dict[knowledge_validation.KnowledgeKindInput, NonNegativeInteger]
    decisions_by_status: dict[
        knowledge_validation.DecisionStatusInput, NonNegativeInteger
    ]
    assumptions_by_assessment: dict[
        knowledge_validation.AssessmentInput, NonNegativeInteger
    ]
    risks_by_status: dict[knowledge_validation.RiskStatusInput, NonNegativeInteger]


CreateCriterion = outcome_validation.CreateCriterion
CriterionPatch = outcome_validation.CriterionPatch
CriterionQuery = outcome_validation.CriterionQueryInput
WorkResultInput = outcome_validation.WorkResultInput
RegisterEvidence = outcome_validation.RegisterEvidence
EvidenceReassociation = outcome_validation.EvidenceReassociation
EvidenceQuery = outcome_validation.EvidenceQueryInput
AssessCriterion = outcome_validation.AssessCriterion
AssessOutcome = outcome_validation.AssessOutcome
CriterionAssessmentQuery = outcome_validation.CriterionAssessmentQuery
OutcomeAssessmentQuery = outcome_validation.OutcomeAssessmentQuery
OutcomeAcceptanceInput = outcome_validation.OutcomeAcceptanceInput
OutcomeWorkQuery = outcome_validation.OutcomeWorkQueryInput
OutcomeContextQuery = outcome_validation.OutcomeContextQueryInput


@with_config(_STRICT_OBJECT)
class CreateCriterionCommand(TypedDict):
    work_item_id: UUIDText
    expected_definition_revision: PositiveInteger
    criterion: CreateCriterion


@with_config(_STRICT_OBJECT)
class UpdateCriterionCommand(TypedDict):
    criterion_id: UUIDText
    expected_version: PositiveInteger
    expected_definition_revision: PositiveInteger
    patch: CriterionPatch


@with_config(_STRICT_OBJECT)
class EvidenceStateCommand(TypedDict):
    evidence_id: UUIDText
    expected_version: PositiveInteger
    reason: NonEmptyText


@with_config(_STRICT_OBJECT)
class EvidenceReassociationCommand(TypedDict):
    evidence_id: UUIDText
    expected_version: PositiveInteger
    association: EvidenceReassociation


@with_config(_STRICT_OBJECT)
class BulkRegisterEvidence(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[RegisterEvidence], Field(min_length=1)]
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT_OBJECT)
class BulkRecordWorkResults(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[WorkResultInput], Field(min_length=1)]
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT_OBJECT)
class BulkAssessAcceptanceCriteria(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[AssessCriterion], Field(min_length=1)]
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT_OBJECT)
class BulkAssessWorkOutcomes(TypedDict):
    workspace_id: UUIDText
    commands: Annotated[list[AssessOutcome], Field(min_length=1)]
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT_OBJECT)
class AssessmentApplicability(TypedDict):
    assessment: CriterionAssessment | OutcomeAssessment
    applicable: bool
    diagnostics: list[OutcomeDiagnostic]


@with_config(_STRICT_OBJECT)
class EvidenceApplicability(TypedDict):
    evidence: Evidence
    association: EvidenceAssociation | None
    applicable: bool
    diagnostics: list[OutcomeDiagnostic]


@with_config(_STRICT_OBJECT)
class AcceptanceSummary(TypedDict):
    state: outcome_validation.AcceptanceStateInput
    record: OutcomeAcceptance | None
    diagnostics: list[OutcomeDiagnostic]


@with_config(_STRICT_OBJECT)
class CriterionPage(_Page):
    items: list[AcceptanceCriterion]


@with_config(_STRICT_OBJECT)
class EvidencePage(_Page):
    items: list[Evidence]


@with_config(_STRICT_OBJECT)
class EvidenceApplicabilityPage(_Page):
    items: list[EvidenceApplicability]


@with_config(_STRICT_OBJECT)
class AssessmentApplicabilityPage(_Page):
    items: list[AssessmentApplicability]


@with_config(_STRICT_OBJECT)
class OutcomeAcceptancePage(_Page):
    items: list[OutcomeAcceptance]


@with_config(_STRICT_OBJECT)
class WorkDefinitionView(TypedDict):
    work_item_id: UUIDText
    definition_revision: PositiveInteger
    definition: WorkDefinition
    criteria: CriterionPage


@with_config(_STRICT_OBJECT)
class OutcomeContext(TypedDict):
    work_item: WorkItem
    current_baseline: WorkDefinitionBaseline
    baseline_criteria_total: NonNegativeInteger
    expected_outcome: str | None
    criteria: CriterionPage
    current_result: WorkResult | None
    applicable_evidence: EvidenceApplicabilityPage
    historical_evidence: EvidencePage
    criterion_assessments: AssessmentApplicabilityPage
    outcome_assessment: OutcomeAssessment | None
    stale_outcome_assessment: AssessmentApplicability | None
    verification: VerificationSummary
    acceptance: AcceptanceSummary
    diagnostics: list[OutcomeDiagnostic]
    dependency_inconsistent: bool
    truncated: bool


@with_config(_STRICT_OBJECT)
class OutcomeScopeSummary(TypedDict):
    scope_id: UUIDText
    total: NonNegativeInteger
    by_verification: dict[
        outcome_validation.VerificationStatusInput, NonNegativeInteger
    ]
    by_acceptance: dict[outcome_validation.AcceptanceStateInput, NonNegativeInteger]
    parent_verification: outcome_validation.VerificationStatusInput | None
    accepted_exceptions: NonNegativeInteger
    verified_with_dependency_issues: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class VerificationChangeImpact(TypedDict):
    work_item_id: UUIDText
    definition_revision: PositiveInteger
    verification: VerificationSummary
    acceptance: AcceptanceSummary
    stale_assessments: AssessmentApplicabilityPage


@with_config(_STRICT_OBJECT)
class EvidenceInvalidationImpact(TypedDict):
    evidence: Evidence
    assessments: AssessmentApplicabilityPage
    acceptances: OutcomeAcceptancePage
    verification: VerificationSummary
    acceptance: AcceptanceSummary


HistoryQuery = history_validation.HistoryQueryInput
HistoricalAnchor = history_validation.HistoricalAnchorInput
HistoryTraversal = history_validation.HistoryTraversalInput
CompareRevisions = history_validation.CompareRevisionsInput
RestoreRevision = history_validation.RestorationInput


@with_config(_STRICT_OBJECT)
class HistoryCoverage(TypedDict):
    target: ResourceRef
    created_at: DateTimeText | None
    earliest_available_version: PositiveInteger | None
    latest_available_version: PositiveInteger | None
    earliest_recorded_at: DateTimeText | None
    latest_recorded_at: DateTimeText | None
    complete: bool


@with_config(_STRICT_OBJECT)
class HistoricalResourceState(TypedDict):
    revision: Revision
    coverage: HistoryCoverage


@with_config(_STRICT_OBJECT)
class RevisionComparison(TypedDict):
    target: ResourceRef
    from_revision: Revision
    to_revision: Revision
    changes: list[FieldChange]
    material_definition_changed: bool
    material_content_changed: bool
    changed_field_count: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class HistoryIssue(TypedDict):
    code: Literal[
        "missing_initial_history",
        "missing_current_snapshot",
        "invalid_revision_sequence",
        "invalid_snapshot",
        "unsupported_snapshot_schema",
        "missing_snapshot_source",
        "target_mismatch",
        "current_state_mismatch",
        "invalid_operation",
        "invalid_restoration_source",
        "missing_evaluation_baseline",
    ]
    target: ResourceRef | None
    revision_id: UUIDText | None
    diagnostic: bool


@with_config(_STRICT_OBJECT)
class HistoryIntegrity(TypedDict):
    checked_revisions: NonNegativeInteger
    checked_activities: NonNegativeInteger
    issue_count: NonNegativeInteger
    incomplete_resource_count: NonNegativeInteger
    issues: list[HistoryIssue]
    truncated: bool
    valid: bool


@with_config(_STRICT_OBJECT)
class HistorySummary(TypedDict):
    resource_count: NonNegativeInteger
    revision_count: NonNegativeInteger
    resource_state_count: NonNegativeInteger
    activity_event_count: NonNegativeInteger
    definition_change_count: NonNegativeInteger
    knowledge_change_count: NonNegativeInteger
    restoration_count: NonNegativeInteger
    correction_count: NonNegativeInteger
    earliest_available_timestamp: DateTimeText | None
    latest_available_timestamp: DateTimeText | None
    incomplete_history_resource_count: NonNegativeInteger
    truncated: bool


@with_config(_STRICT_OBJECT)
class HistoryStorageSummary(TypedDict):
    history: HistorySummary
    inline_snapshot_bytes: NonNegativeInteger
    stored_change_set_bytes: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class HistoryLink(TypedDict):
    target: ResourceRef
    relation: NonEmptyText


@with_config(_STRICT_OBJECT)
class RecordedDocument(TypedDict):
    target: ResourceRef
    recorded_at: DateTimeText
    snapshot: JsonObject


@with_config(_STRICT_OBJECT)
class HistoryActivityPage(_Page):
    items: list[ActivityEvent]


@with_config(_STRICT_OBJECT)
class HistoryTimelineEntry(TypedDict):
    event: ActivityEvent
    relation: NonEmptyText


@with_config(_STRICT_OBJECT)
class HistoryTimelinePage(_Page):
    items: list[HistoryTimelineEntry]


@with_config(_STRICT_OBJECT)
class HistoryTimeline(TypedDict):
    target: ResourceRef
    entries: HistoryTimelinePage
    scope_as_of: DateTimeText | None
    resource_count: NonNegativeInteger
    truncated: bool


@with_config(_STRICT_OBJECT)
class CorrelationContext(TypedDict):
    correlation_id: str
    events: HistoryActivityPage
    operation_ids: list[UUIDText]
    ungrouped_events: NonNegativeInteger
    truncated: bool


@with_config(_STRICT_OBJECT)
class WorkDefinitionRevisionRef(TypedDict):
    revision_id: UUIDText
    work_item_id: UUIDText
    definition_revision: PositiveInteger


@with_config(_STRICT_OBJECT)
class ProvenanceTrace(TypedDict):
    target: ResourceRef
    provenance: JsonObject | None
    references: list[HistoryLink]
    baseline: WorkDefinitionRevisionRef | None
    recorded_at: DateTimeText | None
    coverage_missing: bool


@with_config(_STRICT_OBJECT)
class TraceEntry(TypedDict):
    source: ResourceRef
    link: HistoryLink
    depth: PositiveInteger
    provenance: ProvenanceTrace


@with_config(_STRICT_OBJECT)
class HistoryTrace(TypedDict):
    root: ProvenanceTrace
    related: list[TraceEntry]
    activity: HistoryActivityPage
    as_of: DateTimeText | None
    truncated: bool


@with_config(_STRICT_OBJECT)
class HistoricalRelation(TypedDict):
    link: HistoryLink
    record: RecordedDocument | None
    baseline: WorkDefinitionRevisionRef | None


@with_config(_STRICT_OBJECT)
class HistoricalContext(TypedDict):
    state: HistoricalResourceState | None
    immutable_record: RecordedDocument | None
    as_of: DateTimeText
    definition_baseline: Revision | None
    baseline_criteria_total: NonNegativeInteger
    known_related: list[HistoricalRelation]
    later_related: list[HistoricalRelation]
    activity: HistoryActivityPage
    coverage_missing: bool
    truncated: bool


@with_config(_STRICT_OBJECT)
class RestorationPreview(TypedDict):
    source: Revision
    current_version: PositiveInteger | None
    expected_version: PositiveInteger | None
    definition_revision: PositiveInteger | None
    content_revision: PositiveInteger | None
    eligible_paths: list[history_validation.Pointer]
    unchanged_paths: list[history_validation.Pointer]
    specialized_paths: list[history_validation.Pointer]
    changes: list[FieldChange]
    stale_targets: list[ResourceRef]
    validation_errors: list[NonEmptyText]
    truncated: bool
    related_records: list[HistoryLink]


@with_config(_STRICT_OBJECT)
class ImpactEntry(TypedDict):
    target: ResourceRef
    reason: NonEmptyText


@with_config(_STRICT_OBJECT)
class ChangeImpact(TypedDict):
    target: ResourceRef
    observed_version: PositiveInteger | None
    proposed_changes: list[FieldChange]
    directly_affected: list[ImpactEntry]
    potentially_affected: list[ImpactEntry]
    diagnostics: list[NonEmptyText]
    truncated: bool


QuerySpec = discovery_validation.QuerySpecInput
QueryExpression = discovery_validation.QueryExpressionInput
QueryExecution = discovery_validation.QueryExecutionInput
AggregationRequest = discovery_validation.AggregationInput
SearchRequest = discovery_validation.SearchInput
CreateLabel = labels.CreateLabel
LabelPatch = labels.LabelPatch
LabelQuery = labels.LabelQuery
HistoryTarget = history_validation.HistoryTarget
ActivityQuery = ActivityQueryInput
RelationshipTraversalRequest = discovery_navigation.RelationshipTraversalInput
ContextRequest = discovery_context_models.ContextRequest
ContextOptions = discovery_context_models.ContextOptions
ContextExpansion = discovery_context_models.ContextExpansionInput
ContextBudget = discovery_context_models.ContextBudgetInput


@with_config(_STRICT_OBJECT)
class QueryReadCut(TypedDict):
    token: NonEmptyText
    evaluated_at: DateTimeText


@with_config(_STRICT_OBJECT)
class DiscoveryRecord(TypedDict):
    target: ResourceRef
    family: discovery_validation.FamilyInput
    document: JsonObject


class _DiscoveryPage(TypedDict):
    next_cursor: str | None
    has_more: bool
    read_cut: QueryReadCut
    query_fingerprint: NonEmptyText
    total: NonNegativeInteger
    scope: JsonObject | None


@with_config(_STRICT_OBJECT)
class QueryPage(_DiscoveryPage):
    items: list[DiscoveryRecord]


@with_config(_STRICT_OBJECT)
class SearchHit(TypedDict):
    target: ResourceRef
    family: discovery_validation.FamilyInput
    title: str
    summary: str
    matched_fields: list[str]
    score: NonNegativeInteger
    resource_version: PositiveInteger | None
    excerpt: str | None


@with_config(_STRICT_OBJECT)
class SearchPage(_DiscoveryPage):
    items: list[SearchHit]


@with_config(_STRICT_OBJECT)
class SearchIndexIntegrity(TypedDict):
    canonical_count: NonNegativeInteger
    indexed_count: NonNegativeInteger
    missing: NonNegativeInteger
    unexpected: NonNegativeInteger
    divergent: NonNegativeInteger
    duplicates: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class QueryFieldDefinition(TypedDict):
    field: NonEmptyText
    value_type: Literal[
        "string",
        "integer",
        "boolean",
        "datetime",
        "uuid",
        "enum",
        "labels",
        "references",
        "metadata",
    ]
    operators: list[discovery_validation.OperatorInput]
    sortable: bool
    aggregatable: bool
    nullable: bool
    derived: bool
    enum_values: list[str]
    groupable: bool


@with_config(_STRICT_OBJECT)
class QueryFamilyCapabilities(TypedDict):
    family: discovery_validation.FamilyInput
    fields: list[QueryFieldDefinition]
    text_search: bool
    historical_text_search: bool


@with_config(_STRICT_OBJECT)
class WorkspaceAccess(TypedDict):
    """The capabilities the calling credential holds in one workspace."""

    workspace_id: str
    capabilities: list[str]


class QueryCapabilities(TypedDict):
    grammar_versions: list[PositiveInteger]
    families: list[QueryFamilyCapabilities]
    limits: dict[str, PositiveInteger]
    search_backend: NonEmptyText


@with_config(_STRICT_OBJECT)
class AggregateMetric(TypedDict):
    operation: Literal["count", "sum", "min", "max", "average"]
    field: str | None
    value: int | float | None
    known_count: NonNegativeInteger
    missing_count: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class QueryGroup(TypedDict):
    key: list[JsonValue]
    resource_count: NonNegativeInteger
    metrics: list[AggregateMetric]


@with_config(_STRICT_OBJECT)
class QueryAggregation(TypedDict):
    resource_count: NonNegativeInteger
    metrics: list[AggregateMetric]
    groups: list[QueryGroup]
    overlapping_groups: bool
    read_cut: QueryReadCut
    query_fingerprint: NonEmptyText


@with_config(_STRICT_OBJECT)
class TraversalNode(TypedDict):
    target: ResourceRef
    depth: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class RelationshipPath(TypedDict):
    target: ResourceRef
    resources: list[ResourceRef]
    relationship_ids: list[UUIDText]


@with_config(_STRICT_OBJECT)
class RelationshipTraversalResult(TypedDict):
    root: ResourceRef
    nodes: list[TraversalNode]
    edges: list[Relationship]
    paths: list[RelationshipPath]
    truncated: bool
    diagnostics: list[str]


@with_config(_STRICT_OBJECT)
class ContextProfile(TypedDict):
    name: discovery_context_models.ProfileInput
    version: PositiveInteger
    sections: list[discovery_context_models.SectionInput]
    ancestor_depth: NonNegativeInteger
    descendant_depth: NonNegativeInteger
    dependency_depth: NonNegativeInteger
    knowledge_limit: NonNegativeInteger
    history_limit: NonNegativeInteger


@with_config(_STRICT_OBJECT)
class ContextDiagnostic(TypedDict):
    code: NonEmptyText
    detail: str
    critical: bool
    target: ResourceRef | None


@with_config(_STRICT_OBJECT)
class ContextSection(TypedDict):
    state: Literal["complete", "partial", "omitted", "unavailable"]
    data: list[JsonObject]
    limit: NonNegativeInteger
    continuation: NonNegativeInteger | None


@with_config(_STRICT_OBJECT)
class ContextManifest(TypedDict):
    included_sections: list[discovery_context_models.SectionInput]
    omitted_sections: list[discovery_context_models.SectionInput]
    resource_count: PositiveInteger
    relationship_count: NonNegativeInteger
    serialized_bytes: PositiveInteger
    truncated: bool
    truncation_reasons: list[str]
    history_coverage_complete: bool | None
    critical_complete: bool
    critical_continuation: NonNegativeInteger | None


@with_config(_STRICT_OBJECT)
class ContextPackage(TypedDict):
    subject: ResourceRef
    resource_version: PositiveInteger | None
    definition_revision: PositiveInteger | None
    content_revision: PositiveInteger | None
    profile: discovery_context_models.ProfileInput
    profile_version: PositiveInteger
    read_cut: QueryReadCut
    sections: dict[discovery_context_models.SectionInput, ContextSection]
    diagnostics: list[ContextDiagnostic]
    manifest: ContextManifest


CreateWorkTemplate = template_models.CreateWorkTemplate
WorkTemplatePatch = template_models.WorkTemplatePatch
TemplateSpecification = template_models.TemplateSpecification
TemplateInstantiationRequest = template_models.TemplateInstantiationInput
WorkDuplicationRequest = cloning.DuplicationInput
WorkCloneRequest = cloning.CloneInput
TemplateExtractionRequest = cloning.CreateTemplateFromWork
CreateRecurrence = recurrence_models.CreateRecurrence
RecurrencePatch = recurrence_models.RecurrencePatch
RecurrenceSchedule = recurrence_models.RecurrenceScheduleInput
RecurrenceWindow = recurrence_models.RecurrenceWindow
CreateSavedView = saved_views.CreateSavedView
SavedViewPatch = saved_views.SavedViewPatch
ViewPresentation = saved_views.ViewPresentation
BulkOperationInput = bulk_models.BulkOperationInput
BulkOperationRequest = bulk_contracts.BulkOperationRequest
BulkWorkMutationInput = bulk_models.BulkWorkMutationInput
BulkWorkMutationRequest = bulk_contracts.BulkWorkMutationRequest
BulkTargetInput = bulk_models.BulkTargetInput


@with_config(_STRICT_OBJECT)
class TemplatePlanning(TypedDict, total=False):
    priority: PriorityInput
    estimated_minutes: MinuteCount | None
    planned_start_at: DateTimeText | None
    planned_end_at: DateTimeText | None
    due_at: DateTimeText | None


@with_config(_STRICT_OBJECT)
class TemplateCriterionDocument(TypedDict):
    title: NonEmptyText
    description: NotRequired[str]
    required: NotRequired[bool]
    required_parameter: NotRequired[template_models.LocalKey]
    metadata: NotRequired[DefaultMetadata]


@with_config(_STRICT_OBJECT)
class TemplateNodeDocument(TypedDict):
    key: template_models.LocalKey
    parent_key: NotRequired[template_models.LocalKey | None]
    title: NonEmptyText
    description: NotRequired[str]
    type_id: NotRequired[UUIDText]
    intent: NotRequired[str | None]
    expected_outcome: NotRequired[str | None]
    literal_text: NotRequired[bool]
    planning: NotRequired[TemplatePlanning]
    bindings: NotRequired[template_models.PlanningBindings]
    criteria: NotRequired[list[TemplateCriterionDocument]]
    metadata: NotRequired[DefaultMetadata]
    references: NotRequired[list[ExternalReference]]


@with_config(_STRICT_OBJECT)
class TemplateDefinition(TypedDict):
    nodes: Annotated[
        list[TemplateNodeDocument],
        Field(min_length=1, max_length=template_models.MAX_TEMPLATE_NODES),
    ]
    parameters: Annotated[
        list[template_models.TemplateParameter],
        Field(max_length=template_models.MAX_TEMPLATE_PARAMETERS),
    ]
    relationships: Annotated[
        list[template_models.TemplateRelationship],
        Field(max_length=template_models.MAX_TEMPLATE_EDGES),
    ]


@with_config(_STRICT_OBJECT)
class WorkTemplate(_VersionedResource):
    key: NonEmptyText
    name: NonEmptyText
    description: str
    definition: TemplateDefinition
    active: bool
    content_revision: PositiveInteger
    created_by: UUIDText
    source_work_item_id: UUIDText | None


@with_config(_STRICT_OBJECT)
class TemplatePlan(TypedDict):
    root_key: template_models.LocalKey
    nodes: list[TemplateNodeDocument]
    relationships: list[template_models.TemplateRelationship]
    template_id: UUIDText | None
    template_content_revision: PositiveInteger | None
    source: ResourceRef | None
    omitted_relationships: list[str]


@with_config(_STRICT_OBJECT)
class TemplateInstantiation(TypedDict):
    id: UUIDText
    root_id: UUIDText
    work_item_ids: list[UUIDText]
    node_mapping: dict[str, UUIDText]
    criterion_mapping: dict[str, list[UUIDText]]
    relationship_ids: list[UUIDText]
    template_id: UUIDText | None
    template_content_revision: PositiveInteger | None
    source_mapping: dict[UUIDText, UUIDText]
    resource_mapping: dict[UUIDText, UUIDText]
    omitted_relationships: list[str]
    created_at: DateTimeText
    created_by: UUIDText


@with_config(_STRICT_OBJECT)
class RecurrenceEpoch(TypedDict):
    effective_at: DateTimeText
    template_id: UUIDText
    template_content_revision: PositiveInteger
    ends_at: DateTimeText | None
    maximum_occurrences: PositiveInteger | None
    schedule: RecurrenceSchedule
    parameters: dict[str, str | int | bool]


@with_config(_STRICT_OBJECT)
class RecurrenceDefinition(_VersionedResource):
    name: NonEmptyText
    state: recurrence_models.RecurrenceState
    starts_at: DateTimeText
    schedule: RecurrenceSchedule
    template_id: UUIDText
    template_content_revision: PositiveInteger
    ends_at: DateTimeText | None
    maximum_occurrences: PositiveInteger | None
    parameters: dict[str, str | int | bool]
    epochs: Annotated[
        list[RecurrenceEpoch],
        Field(min_length=1, max_length=recurrence_models.MAX_RECURRENCE_EPOCHS),
    ]
    created_by: UUIDText


@with_config(_STRICT_OBJECT)
class RecurrenceOccurrence(_WorkspaceResource):
    recurrence_id: UUIDText
    scheduled_for: DateTimeText
    state: recurrence_models.OccurrenceState
    template_id: UUIDText
    template_content_revision: PositiveInteger
    created_work_item_ids: list[UUIDText]
    instantiation_id: UUIDText | None
    materialized_at: DateTimeText | None
    materialized_by: UUIDText | None
    skipped_at: DateTimeText | None
    skipped_by: UUIDText | None
    reason: str | None


@with_config(_STRICT_OBJECT)
class DueRecurrences(TypedDict):
    items: list[RecurrenceOccurrence]
    evaluated_at: DateTimeText
    has_more: bool


@with_config(_STRICT_OBJECT)
class RecurrenceAttempt(TypedDict):
    occurrence: RecurrenceOccurrence
    error_code: str | None
    message: str | None


@with_config(_STRICT_OBJECT)
class RecurrenceBatchResult(TypedDict):
    attempts: list[RecurrenceAttempt]
    evaluated_at: DateTimeText
    has_more: bool


@with_config(_STRICT_OBJECT)
class SelectedWork(TypedDict):
    id: UUIDText
    version: PositiveInteger


@with_config(_STRICT_OBJECT)
class BulkTargets(TypedDict):
    items: list[SelectedWork]
    read_cut: QueryReadCut
    selection_token: NonEmptyText


@with_config(_STRICT_OBJECT)
class BulkCommandResult(TypedDict):
    index: NonNegativeInteger
    command_type: bulk_models.BulkCommandType
    state: bulk_models.CommandState
    target: ResourceRef | None
    before_version: PositiveInteger | None
    after_version: PositiveInteger | None
    changes: list[FieldChange]
    error_code: str | None
    message: str | None
    impact_diagnostics: list[str]


@with_config(_STRICT_OBJECT)
class BulkPreview(TypedDict):
    valid: bool
    atomic: bool
    target_count: NonNegativeInteger
    read_cut: QueryReadCut
    results: list[BulkCommandResult]
    selection: BulkTargets | None


@with_config(_STRICT_OBJECT)
class BulkOperationResult(TypedDict):
    id: UUIDText | None
    operation_id: UUIDText | None
    correlation_id: str | None
    atomic: bool
    committed: bool
    requested_count: NonNegativeInteger
    successful_count: NonNegativeInteger
    failed_count: NonNegativeInteger
    results: list[BulkCommandResult]
    selection: BulkTargets | None


@with_config(_STRICT_OBJECT)
class ProductivityRevisionPage(_Page):
    items: list[Revision]


@with_config(_STRICT_OBJECT)
class TemplateInstantiationPage(_Page):
    items: list[TemplateInstantiation]


@with_config(_STRICT_OBJECT)
class TemplateContext(TypedDict):
    template: WorkTemplate
    node_count: NonNegativeInteger
    relationship_count: NonNegativeInteger
    required_parameters: list[template_models.TemplateParameter]
    recent_instantiations: TemplateInstantiationPage
    revisions: ProductivityRevisionPage
    diagnostics: list[str]
    truncated: bool


@with_config(_STRICT_OBJECT)
class RecurrenceOccurrencePage(_Page):
    items: list[RecurrenceOccurrence]


@with_config(_STRICT_OBJECT)
class RecurrenceContext(TypedDict):
    recurrence: RecurrenceDefinition
    pinned_template_revision: PositiveInteger
    next_occurrence: DateTimeText | None
    due_occurrence_count: NonNegativeInteger | None
    recent_occurrences: RecurrenceOccurrencePage
    diagnostics: list[str]
    truncated: bool


@with_config(_STRICT_OBJECT)
class SavedViewContext(TypedDict):
    view: SavedView
    query: QuerySpec | None
    diagnostics: list[str]
    revisions: ProductivityRevisionPage


@with_config(_STRICT_OBJECT)
class BulkOperationContext(TypedDict):
    operation: BulkOperationResult
    activity: HistoryActivityPage


work_manager_export_adapter: TypeAdapter[WorkManagerExport] = TypeAdapter(
    WorkManagerExport
)


ExportProfile = Literal["definition", "current_state", "full"]
ExportClosurePolicy = Literal["required_only", "include_related", "strict_complete"]
ExportScopeKind = Literal[
    "workspace",
    "work_item",
    "work_subtree",
    "project",
    "collection",
    "selection",
    "query",
]


@with_config(_STRICT_OBJECT)
class PortabilityWorkspaceDefaults(TypedDict):
    workspace_id: UUIDText
    system_actor_id: UUIDText
    work_type_id: UUIDText
    status_id: UUIDText


@with_config(_STRICT_OBJECT)
class PortabilityHistoryOperation(TypedDict):
    id: UUIDText
    workspace_id: UUIDText
    recorded_at: DateTimeText
    partial: NotRequired[bool]


@with_config(_STRICT_OBJECT)
class PortabilityProductivityRecord(TypedDict):
    id: UUIDText
    workspace_id: UUIDText
    kind: Literal[
        "work_template",
        "work_instantiation",
        "recurrence",
        "recurrence_occurrence",
        "saved_view",
        "bulk_operation",
    ]
    name: str
    state: str
    key: str | None
    version: PositiveInteger
    content_revision: PositiveInteger | None
    created_by: UUIDText
    created_at: DateTimeText
    updated_at: DateTimeText
    payload: JsonObject
    parent: ResourceRef | None
    parent_revision: PositiveInteger | None
    scheduled_for: DateTimeText | None
    correlation_id: str | None


@with_config(_STRICT_OBJECT)
class PortabilityResources(WorkManagerExport):
    workspace_defaults: NotRequired[list[PortabilityWorkspaceDefaults]]
    decision_revisions: NotRequired[list[DecisionRevision]]
    history_operations: NotRequired[list[PortabilityHistoryOperation]]
    productivity_records: NotRequired[list[PortabilityProductivityRecord]]


@with_config(_STRICT_OBJECT)
class ExportScope(TypedDict):
    kind: ExportScopeKind
    workspace_id: UUIDText
    roots: list[ResourceRef]
    query_fingerprint: str | None


@with_config(_STRICT_OBJECT)
class ExportOmission(TypedDict):
    family: str
    reason: Literal["profile", "selection", "unavailable", "operational_state"]


@with_config(_STRICT_OBJECT)
class ExportReferenceDiagnostic(TypedDict):
    source: ResourceRef
    property: str
    reference: ResourceRef | None
    classification: Literal["required", "optional", "historical", "external"]


@with_config(_STRICT_OBJECT)
class ExportHistoryCoverage(TypedDict):
    complete: bool
    full_history_included: bool
    required_immutable_records_included: bool
    earliest_recorded_at: DateTimeText | None
    latest_recorded_at: DateTimeText | None


@with_config(_STRICT_OBJECT)
class PackageIntegrity(TypedDict):
    algorithm: Literal["sha256"]
    canonicalization: Literal["work-manager-json-v1"]
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


@with_config(_STRICT_OBJECT)
class ExportManifest(TypedDict):
    package_id: UUIDText
    format_version: Literal["1.0.0"]
    exported_at: DateTimeText
    scope: ExportScope
    profile: ExportProfile
    closure_policy: ExportClosurePolicy
    resource_counts: dict[str, NonNegativeInteger]
    included_families: list[str]
    omissions: list[ExportOmission]
    unresolved_references: list[ExportReferenceDiagnostic]
    history_coverage: ExportHistoryCoverage
    read_cut: QueryReadCut
    integrity: PackageIntegrity


@with_config(_STRICT_OBJECT)
class PortabilityPackage(TypedDict):
    format: Literal["work-manager-portability"]
    format_version: Literal["1.0.0"]
    producer_version: NonEmptyText
    domain_schema_version: Literal["0.1.0"]
    package_id: UUIDText
    exported_at: DateTimeText
    manifest: ExportManifest
    resources: PortabilityResources


portability_package_adapter = TypeAdapter(PortabilityPackage)


@with_config(_STRICT_OBJECT)
class DocumentationExport(TypedDict):
    title: str
    subject: ResourceRef
    filename: NonEmptyText
    markdown: str
    data: JsonObject
    read_cut: QueryReadCut | None
    truncated: bool
    csv: str | None
