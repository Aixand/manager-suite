import math
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, NotRequired, TypeVar
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    with_config,
)
from typing_extensions import TypedDict

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.planning import MAX_MINUTES
from work_manager.core.shared import JsonObject, Title
from work_manager.core.work import ExternalReference, Origin, Provenance, ReferenceKind

_STRICT_OBJECT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
_DURATION = TypeAdapter(timedelta)


def _uuid(value: object) -> object:
    if isinstance(value, str):
        try:
            parsed = UUID(value)
        except ValueError as exc:
            raise ValueError("Expected a hyphenated UUID") from exc
        if str(parsed) != value.lower():
            raise ValueError("Expected a hyphenated UUID")
        return parsed
    return value


def _timestamp(value: object) -> object:
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def _duration(value: object) -> object:
    return _DURATION.validate_python(value) if isinstance(value, str) else value


def _normalize_time(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("Timestamp cannot be represented in UTC") from exc


def _text(value: str) -> str:
    if "\0" in value:
        raise ValueError("Text cannot contain a null character")
    value.encode("utf-8")
    return value


def _title(value: str) -> str:
    return Title(_text(value)).value


def _check_json(value: JsonValue) -> None:
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Metadata numbers must be finite")
    elif isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _check_json(item)
    elif isinstance(value, list):
        for item in value:
            _check_json(item)


def _json_metadata(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    _check_json(value)
    return value


Identifier = Annotated[UUID, BeforeValidator(_uuid)]
Timestamp = Annotated[
    AwareDatetime, BeforeValidator(_timestamp), AfterValidator(_normalize_time)
]
Duration = Annotated[timedelta, BeforeValidator(_duration)]
Text = Annotated[str, AfterValidator(_text)]
Name = Annotated[Text, AfterValidator(_title)]
Version = Annotated[int, Field(ge=1, le=2**63 - 1)]
Metadata = Annotated[dict[str, JsonValue], AfterValidator(_json_metadata)]
ActorKindInput = Literal["human", "agent", "system", "group"]
AssignmentRoleInput = Literal[
    "owner", "assignee", "contributor", "reviewer", "approver", "watcher"
]
AssignmentStateInput = Literal["active", "ended", "any"]
PriorityInput = Literal["none", "low", "normal", "high", "critical"]
EffortMinutes = Annotated[int, Field(ge=0, le=MAX_MINUTES)]
ProgressPercent = Annotated[int, Field(ge=0, le=100)]
IdempotencyKey = Annotated[Text, Field(min_length=1, max_length=255)]


@with_config(_STRICT_OBJECT)
class CallerContext(TypedDict, total=False):
    workspace_id: Identifier
    actor_id: Identifier
    reason: Text
    correlation_id: Text


@with_config(_STRICT_OBJECT)
class ExternalReferenceInput(TypedDict):
    uri: Annotated[Text, Field(min_length=1)]
    title: NotRequired[Text]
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
    revision: NotRequired[Text]
    anchor: NotRequired[Text]
    description: NotRequired[Text]
    content_hash: NotRequired[Name]
    metadata: NotRequired[Metadata]


@with_config(_STRICT_OBJECT)
class ProvenanceInput(TypedDict):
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
    source_work_item_id: NotRequired[Identifier | None]
    source_actor_id: NotRequired[Identifier | None]
    source_knowledge_record_id: NotRequired[Identifier | None]
    original_content: NotRequired[Text]
    references: NotRequired[list[ExternalReferenceInput]]
    reason: NotRequired[Text]


@with_config(_STRICT_OBJECT)
class StoredProvenanceInput(ProvenanceInput, total=False):
    source_template_id: Identifier
    template_content_revision: Version
    template_node_key: Text
    recurrence_id: Identifier
    recurrence_occurrence_id: Identifier
    scheduled_for: Timestamp


@with_config(_STRICT_OBJECT)
class CreateWorkspace(TypedDict):
    name: Name
    description: NotRequired[Text]
    metadata: NotRequired[Metadata]


@with_config(_STRICT_OBJECT)
class CreateWorkItem(TypedDict):
    title: Name
    description: NotRequired[Text]
    workspace_id: NotRequired[Identifier]
    type_id: NotRequired[Identifier]
    metadata: NotRequired[Metadata]
    provenance: NotRequired[ProvenanceInput]


@with_config(_STRICT_OBJECT)
class WorkspacePatch(TypedDict, total=False):
    name: Name
    description: Text
    metadata: Metadata


@with_config(_STRICT_OBJECT)
class WorkItemPatch(TypedDict, total=False):
    title: Name
    description: Text
    intent: Text | None
    expected_outcome: Text | None
    metadata: Metadata


@with_config(_STRICT_OBJECT)
class Pagination(TypedDict, total=False):
    limit: Annotated[int, Field(ge=1, le=200)]
    offset: Annotated[int, Field(ge=0, le=2**63 - 1)]


VisibilityInput = Literal["active", "any", "only"]


@with_config(_STRICT_OBJECT)
class WorkspaceQueryInput(Pagination, total=False):
    sort: Literal["created_at", "updated_at", "name"]
    direction: Literal["asc", "desc"]
    archive_state: VisibilityInput


OriginInput = Literal[
    "manual",
    "quick_capture",
    "planned",
    "discovered",
    "requested",
    "derived",
    "imported",
    "recurring",
]
MaturityInput = Literal["captured", "classified", "defined", "prepared"]
DispositionInput = Literal["inbox", "backlog", "selected", "deferred"]
RelationshipStateInput = Literal["any", "exclude", "only"]


@with_config(_STRICT_OBJECT)
class WorkItemQueryInput(Pagination, total=False):
    origin: OriginInput
    source_work_item_id: Identifier
    source_actor_id: Identifier
    maturity: MaturityInput
    disposition: DispositionInput
    review_from: Timestamp
    review_to: Timestamp
    duplicate_state: RelationshipStateInput
    supersession_state: RelationshipStateInput
    include_terminal: bool
    actor_id: Identifier
    actor_kind: ActorKindInput
    assignment_role: AssignmentRoleInput
    assignment_state: AssignmentStateInput
    has_owner: bool
    has_assignee: bool
    priority: PriorityInput
    priorities: Annotated[list[PriorityInput], Field(min_length=1, max_length=5)]
    secondary_sort: Literal["created_at", "due_at", "updated_at"]
    planned_start_from: Timestamp
    planned_start_to: Timestamp
    planned_end_from: Timestamp
    planned_end_to: Timestamp
    due_from: Timestamp
    due_to: Timestamp
    overdue: bool
    due_soon: bool
    as_of: Timestamp
    due_soon_window: Duration
    planned_start_eligible: bool
    estimated_minutes_from: EffortMinutes
    estimated_minutes_to: EffortMinutes
    actual_minutes_from: EffortMinutes
    actual_minutes_to: EffortMinutes
    progress_from: ProgressPercent
    progress_to: ProgressPercent
    missing_estimate: bool
    missing_actual_effort: bool
    missing_progress: bool
    missing_due_date: bool
    missing_planning_window: bool
    planning_conflict: bool
    sort: Literal["created_at", "updated_at", "title", "position", "priority", "due_at"]
    direction: Literal["asc", "desc"]
    archive_state: VisibilityInput
    deletion_state: VisibilityInput
    type_id: Identifier
    status_id: Identifier
    status_key: Name
    lifecycle_category: Literal["pending", "active", "completed", "cancelled"]
    dependency_ready: bool
    dependency_blocked: bool
    has_prerequisites: bool
    has_dependents: bool
    has_explicit_blockers: bool
    has_unsatisfied_prerequisites: bool
    depends_on_id: Identifier
    required_by_id: Identifier
    relationship_kind: Literal[
        "relates_to", "depends_on", "duplicates", "supersedes", "contributes_to"
    ]
    related_work_item_id: Identifier
    terminal: bool
    started_from: Timestamp
    started_to: Timestamp
    completed_from: Timestamp
    completed_to: Timestamp
    cancelled_from: Timestamp
    cancelled_to: Timestamp
    status_changed_from: Timestamp
    status_changed_to: Timestamp
    created_from: Timestamp
    created_to: Timestamp
    updated_from: Timestamp
    updated_to: Timestamp
    title: Text
    parent_id: Identifier | None
    root_only: bool
    leaf_only: bool
    leaf_kind: Literal["structural", "visible"]
    ancestor_id: Identifier
    collection_id: Identifier
    type_key: Name
    effective_archive_state: VisibilityInput


@with_config(_STRICT_OBJECT)
class ActivityQueryInput(Pagination, total=False):
    target_kind: Literal[
        "workspace",
        "work_item",
        "collection",
        "membership",
        "status_definition",
        "status_transition",
        "relationship",
        "work_blocker",
        "actor",
        "assignment",
        "knowledge_record",
        "acceptance_criterion",
        "work_result",
        "evidence",
        "criterion_assessment",
        "outcome_assessment",
        "outcome_acceptance",
        "label",
        "label_link",
        "work_template",
        "work_instantiation",
        "recurrence",
        "recurrence_occurrence",
        "saved_view",
        "bulk_operation",
    ]
    target_id: Identifier


U = TypeVar("U")


def validate(
    adapter: TypeAdapter[U], value: object, *, immutable: frozenset[str] = frozenset()
) -> U:
    try:
        return adapter.validate_python(value, strict=True)
    except ValidationError as exc:
        errors: list[JsonValue] = []
        forbidden: list[str] = []
        for error in exc.errors(
            include_input=False, include_context=False, include_url=False
        ):
            errors.append(
                {
                    "location": list(error["loc"]),
                    "type": error["type"],
                    "message": error["msg"],
                }
            )
            if error["type"] == "extra_forbidden" and len(error["loc"]) == 1:
                field = str(error["loc"][0])
                if field in immutable:
                    forbidden.append(field)
        details: JsonObject = {"errors": errors}
        if forbidden:
            details["fields"] = list[JsonValue](sorted(forbidden))
            raise WorkManagerError(
                ErrorCode.IMMUTABLE_FIELD,
                "System-managed fields cannot be updated",
                details,
            ) from exc
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "Invalid input", details
        ) from exc


def to_references(
    values: list[ExternalReferenceInput],
) -> tuple[ExternalReference, ...]:
    return tuple(
        ExternalReference(
            uri=ref["uri"],
            title=ref.get("title"),
            kind=ReferenceKind(ref["kind"]) if "kind" in ref else None,
            revision=ref.get("revision"),
            anchor=ref.get("anchor"),
            description=ref.get("description"),
            content_hash=ref.get("content_hash"),
            metadata=ref.get("metadata", {}),
        )
        for ref in values
    )


def to_provenance(value: ProvenanceInput | None) -> Provenance:
    if value is None:
        return Provenance()
    references = to_references(value.get("references", []))
    return Provenance(
        origin=Origin(value["origin"]),
        source_work_item_id=value.get("source_work_item_id"),
        source_actor_id=value.get("source_actor_id"),
        source_knowledge_record_id=value.get("source_knowledge_record_id"),
        original_content=value.get("original_content"),
        references=references,
        reason=value.get("reason"),
    )


def to_stored_provenance(value: StoredProvenanceInput) -> Provenance:
    from dataclasses import replace

    return replace(
        to_provenance(value),
        source_template_id=value.get("source_template_id"),
        template_content_revision=value.get("template_content_revision"),
        template_node_key=value.get("template_node_key"),
        recurrence_id=value.get("recurrence_id"),
        recurrence_occurrence_id=value.get("recurrence_occurrence_id"),
        scheduled_for=value.get("scheduled_for"),
    )
