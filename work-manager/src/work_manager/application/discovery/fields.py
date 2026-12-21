from collections.abc import Iterable
from enum import StrEnum

from work_manager.core.accountability import AssignmentRole, AssignmentState
from work_manager.core.discovery import (
    QueryFamilyCapabilities,
    QueryFieldDefinition,
)
from work_manager.core.discovery import (
    QueryOperator as Op,
)
from work_manager.core.discovery import (
    QueryValueType as Value,
)
from work_manager.core.discovery import (
    ResourceFamily as Family,
)
from work_manager.core.history import RevisionKind
from work_manager.core.knowledge import DecisionStatus, KnowledgeKind, ScopeKind
from work_manager.core.outcomes import (
    AcceptanceDecision,
    AcceptanceState,
    EvidenceKind,
    EvidenceState,
    OutcomeResult,
    VerificationStatus,
)
from work_manager.core.planning import Priority
from work_manager.core.relationships import RelationshipKind
from work_manager.core.shared import ActivityType, ActorKind, ResourceKind
from work_manager.core.work import Disposition, Maturity, Origin, StatusCategory

MAX_QUERY_BYTES = 65_536
MAX_DEPTH = 12
MAX_PREDICATES = 100
MAX_NODES = 250
MAX_SORT = 5
MAX_PAGE = 100
MAX_CANDIDATES = 5_000
MAX_GROUPS = 300

_COMPARISON = (Op.EQ, Op.NE, Op.IN, Op.NOT_IN)
_ORDERED = (Op.LT, Op.LTE, Op.GT, Op.GTE, Op.BETWEEN)
_RELATION = (Op.HAS_ANY, Op.HAS_ALL, Op.HAS_NONE)
_METADATA = (
    Op.METADATA_EQ,
    Op.METADATA_NE,
    Op.METADATA_EXISTS,
    Op.METADATA_MISSING,
    Op.METADATA_LT,
    Op.METADATA_LTE,
    Op.METADATA_GT,
    Op.METADATA_GTE,
)


def field(
    name: str,
    typ: Value,
    *,
    nullable: bool = False,
    derived: bool = False,
    enum: Iterable[StrEnum] = (),
    group: bool = True,
    sort: bool = True,
) -> QueryFieldDefinition:
    operators = _COMPARISON
    if typ in {Value.INTEGER, Value.DATETIME}:
        operators += _ORDERED
    if typ is Value.STRING:
        operators += (Op.CONTAINS, Op.STARTS_WITH)
    if nullable:
        operators += (Op.IS_NULL, Op.IS_NOT_NULL)
    return QueryFieldDefinition(
        name,
        typ,
        operators,
        sort,
        typ is Value.INTEGER,
        nullable,
        derived,
        tuple(str(value) for value in enum),
        group,
    )


def references(name: str, *, group: bool = False) -> QueryFieldDefinition:
    return QueryFieldDefinition(
        name,
        Value.REFERENCES,
        _RELATION + (Op.CONTAINS,),
        False,
        False,
        False,
        True,
        groupable=group,
    )


_ID = field("id", Value.UUID)
_VERSION = field("version", Value.INTEGER)
_TITLE = field("title", Value.STRING)
_CREATED = field("created_at", Value.DATETIME)
_UPDATED = field("updated_at", Value.DATETIME)
_CREATOR = field("created_by", Value.UUID, nullable=True)
_WORK_ID = field("work_item_id", Value.UUID)
_DEFINITION = field("definition_revision", Value.INTEGER)
_ARCHIVE = field("archived", Value.BOOLEAN, derived=True)
_DELETED = field("deleted", Value.BOOLEAN, derived=True)
_AVAILABLE = field("available", Value.BOOLEAN, derived=True)
_META = QueryFieldDefinition(
    "metadata",
    Value.METADATA,
    _METADATA,
    False,
    False,
    True,
    False,
    groupable=False,
)
_LABELS = QueryFieldDefinition(
    "labels",
    Value.LABELS,
    _RELATION + (Op.HAS_NO_LABELS,),
    False,
    False,
    False,
    True,
)

_FIELDS: dict[Family, tuple[QueryFieldDefinition, ...]] = {
    Family.WORK_ITEM: (
        _VERSION,
        _TITLE,
        field("description", Value.STRING, group=False),
        field("type_id", Value.UUID),
        field("type_key", Value.STRING, derived=True),
        _DEFINITION,
        _CREATOR,
        _CREATED,
        _UPDATED,
        field("parent_id", Value.UUID, nullable=True),
        field("position", Value.STRING),
        references("ancestor_ids"),
        references("collection_ids", group=True),
        field("root", Value.BOOLEAN, derived=True),
        field("structural_leaf", Value.BOOLEAN, derived=True),
        field("has_collection", Value.BOOLEAN, derived=True),
        field("maturity", Value.ENUM, enum=Maturity),
        field("disposition", Value.ENUM, enum=Disposition),
        field("origin", Value.ENUM, enum=Origin, derived=True),
        field("source_work_item_id", Value.UUID, nullable=True, derived=True),
        field("deferred", Value.BOOLEAN, derived=True),
        field("status_id", Value.UUID),
        field("lifecycle_category", Value.ENUM, enum=StatusCategory, derived=True),
        field("started_at", Value.DATETIME, nullable=True),
        field("completed_at", Value.DATETIME, nullable=True),
        field("terminal", Value.BOOLEAN, derived=True),
        field("ready", Value.BOOLEAN, derived=True),
        field("has_explicit_blocker", Value.BOOLEAN, derived=True),
        field("unsatisfied_prerequisite_count", Value.INTEGER, derived=True),
        references("prerequisite_ids"),
        references("dependent_ids"),
        field("priority", Value.ENUM, enum=Priority, derived=True),
        field("planned_start_at", Value.DATETIME, nullable=True, derived=True),
        field("planned_end_at", Value.DATETIME, nullable=True, derived=True),
        field("due_at", Value.DATETIME, nullable=True, derived=True),
        field("overdue", Value.BOOLEAN, derived=True),
        field("due_soon", Value.BOOLEAN, derived=True),
        field("estimated_effort_minutes", Value.INTEGER, nullable=True, derived=True),
        field("actual_effort_minutes", Value.INTEGER, nullable=True, derived=True),
        field("reported_progress", Value.INTEGER, nullable=True, derived=True),
        field("owner_id", Value.UUID, nullable=True, derived=True),
        references("assignee_ids", group=True),
        references("assignment_roles", group=True),
        field("unassigned", Value.BOOLEAN, derived=True),
        field("unowned", Value.BOOLEAN, derived=True),
        field("inactive_responsibility", Value.BOOLEAN, derived=True),
        field("has_acceptance_criteria", Value.BOOLEAN, derived=True),
        field("has_evidence", Value.BOOLEAN, derived=True),
        field("verification_status", Value.ENUM, enum=VerificationStatus, derived=True),
        field("acceptance_state", Value.ENUM, enum=AcceptanceState, derived=True),
        field("stale_evaluation", Value.BOOLEAN, derived=True),
        field("required_criterion_failed", Value.BOOLEAN, derived=True),
        _META,
        _LABELS,
    ),
    Family.COLLECTION: (
        _VERSION,
        field("name", Value.STRING),
        field("kind", Value.STRING),
        field("parent_collection_id", Value.UUID, nullable=True),
        _CREATED,
        _UPDATED,
        _CREATOR,
        _META,
    ),
    Family.ACTOR: (
        _VERSION,
        field("name", Value.STRING),
        field("key", Value.STRING),
        field("kind", Value.ENUM, enum=ActorKind),
        field("active", Value.BOOLEAN),
        _CREATED,
        _UPDATED,
        _META,
    ),
    Family.ASSIGNMENT: (
        _VERSION,
        _WORK_ID,
        field("actor_id", Value.UUID),
        field("role", Value.ENUM, enum=AssignmentRole),
        field("state", Value.ENUM, enum=AssignmentState, derived=True),
        field("ended_at", Value.DATETIME, nullable=True),
        _CREATED,
        _UPDATED,
        _CREATOR,
        _META,
    ),
    Family.RELATIONSHIP: (
        _VERSION,
        field("kind", Value.ENUM, enum=RelationshipKind),
        field("source_id", Value.UUID, derived=True),
        field("target_id", Value.UUID, derived=True),
        field("source_kind", Value.ENUM, enum=ResourceKind, derived=True),
        field("target_kind", Value.ENUM, enum=ResourceKind, derived=True),
        _CREATED,
        _UPDATED,
        _CREATOR,
        _META,
    ),
    Family.KNOWLEDGE_RECORD: (
        _VERSION,
        _TITLE,
        field("kind", Value.ENUM, enum=KnowledgeKind),
        field(
            "decision_status",
            Value.ENUM,
            enum=DecisionStatus,
            nullable=True,
            derived=True,
        ),
        field("scope_kind", Value.ENUM, enum=ScopeKind, derived=True),
        field("scope_id", Value.UUID, nullable=True, derived=True),
        field("content_revision", Value.INTEGER),
        _CREATED,
        _UPDATED,
        _CREATOR,
        _META,
        _LABELS,
    ),
    Family.ACCEPTANCE_CRITERION: (
        _VERSION,
        _TITLE,
        _WORK_ID,
        field("criterion_revision", Value.INTEGER),
        field("required", Value.BOOLEAN),
        _CREATED,
        _UPDATED,
        _CREATOR,
        _META,
    ),
    Family.WORK_RESULT: (
        _WORK_ID,
        _DEFINITION,
        field("summary", Value.STRING, group=False),
        field("reported_by", Value.UUID),
        field("reported_at", Value.DATETIME),
        field("supersedes_id", Value.UUID, nullable=True),
    ),
    Family.EVIDENCE: (
        _VERSION,
        _TITLE,
        _WORK_ID,
        _DEFINITION,
        field("kind", Value.ENUM, enum=EvidenceKind),
        field("status", Value.ENUM, enum=EvidenceState),
        field("recorded_by", Value.UUID),
        field("recorded_at", Value.DATETIME),
        field("observed_at", Value.DATETIME, nullable=True),
        field("source_actor_id", Value.UUID, nullable=True),
        _META,
    ),
    Family.OUTCOME_ASSESSMENT: (
        _WORK_ID,
        _DEFINITION,
        field("result", Value.ENUM, enum=OutcomeResult),
        field("assessed_by", Value.UUID),
        field("assessed_at", Value.DATETIME),
        field("work_result_id", Value.UUID, nullable=True),
    ),
    Family.OUTCOME_ACCEPTANCE: (
        _WORK_ID,
        _DEFINITION,
        field("decision", Value.ENUM, enum=AcceptanceDecision),
        field("decided_by", Value.UUID),
        field("decided_at", Value.DATETIME),
        field("outcome_assessment_id", Value.UUID, nullable=True),
    ),
    Family.REVISION: (
        field("target_id", Value.UUID, derived=True),
        field("target_kind", Value.ENUM, enum=ResourceKind, derived=True),
        field("revision_kind", Value.ENUM, enum=RevisionKind),
        field("revision_number", Value.INTEGER),
        field("resource_version", Value.INTEGER, nullable=True),
        field("definition_revision", Value.INTEGER, nullable=True),
        field("content_revision", Value.INTEGER, nullable=True),
        field("recorded_by", Value.UUID, nullable=True),
        field("recorded_at", Value.DATETIME),
        field("operation_id", Value.UUID, nullable=True),
        field("correlation_id", Value.STRING, nullable=True),
        field(
            "snapshot_text",
            Value.STRING,
            nullable=True,
            derived=True,
            group=False,
            sort=False,
        ),
        references("changed_paths"),
        field("backfilled", Value.BOOLEAN),
    ),
    Family.ACTIVITY_EVENT: (
        field("target_id", Value.UUID, derived=True),
        field("target_kind", Value.ENUM, enum=ResourceKind, derived=True),
        field("event_type", Value.ENUM, enum=ActivityType),
        field("actor_id", Value.UUID),
        field("occurred_at", Value.DATETIME),
        field("recorded_at", Value.DATETIME, nullable=True),
        field("source_actor_id", Value.UUID, nullable=True),
        field("operation_id", Value.UUID, nullable=True),
        field("correlation_id", Value.STRING, nullable=True),
        field("correction", Value.BOOLEAN, derived=True),
        references("changed_paths"),
    ),
    Family.LABEL: (
        _VERSION,
        field("key", Value.STRING),
        field("name", Value.STRING),
        _CREATED,
        _UPDATED,
        _CREATOR,
    ),
}

REGISTRY: dict[Family, dict[str, QueryFieldDefinition]] = {
    family: {
        entry.field: entry for entry in (_ID, *fields, _ARCHIVE, _DELETED, _AVAILABLE)
    }
    for family, fields in _FIELDS.items()
}
TEXT_FAMILIES = frozenset(
    {
        Family.WORK_ITEM,
        Family.KNOWLEDGE_RECORD,
        Family.ACCEPTANCE_CRITERION,
        Family.WORK_RESULT,
        Family.EVIDENCE,
        Family.COLLECTION,
        Family.LABEL,
        Family.ACTOR,
    }
)


def family_capabilities() -> tuple[QueryFamilyCapabilities, ...]:
    return tuple(
        QueryFamilyCapabilities(
            kind, tuple(fields.values()), kind in TEXT_FAMILIES, kind is Family.REVISION
        )
        for kind, fields in REGISTRY.items()
    )
