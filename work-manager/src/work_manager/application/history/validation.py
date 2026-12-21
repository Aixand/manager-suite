from typing import Annotated, Literal

from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.queries import HistoricalAnchor, HistoryQuery
from work_manager.application.queries import SortDirection
from work_manager.application.validation import (
    Identifier,
    Pagination,
    Text,
    Timestamp,
    Version,
    validate,
)
from work_manager.core.history import RevisionKind
from work_manager.core.shared import ActivityType, ResourceKind, ResourceRef

STRICT = ConfigDict(extra="forbid", strict=True)
RevisionKindInput = Literal[
    "resource_state", "work_definition", "knowledge_content", "domain_baseline"
]
ResourceKindInput = Literal[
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
    "revision",
    "activity_event",
    "work_template",
    "work_instantiation",
    "recurrence",
    "recurrence_occurrence",
    "saved_view",
    "bulk_operation",
]
Pointer = Annotated[str, Field(pattern=r"^(?:/(?:[^/~]|~[01])*)+$", max_length=2000)]


@with_config(STRICT)
class HistoryTarget(TypedDict):
    kind: ResourceKindInput
    id: Identifier


@with_config(STRICT)
class HistoryQueryInput(Pagination, total=False):
    direction: Literal["asc", "desc"]
    resource_kind: ResourceKindInput
    resource_id: Identifier
    revision_kind: RevisionKindInput
    resource_version: Version
    definition_revision: Version
    content_revision: Version
    event_type: str
    actor_id: Identifier
    source_actor_id: Identifier
    correlation_id: Text
    operation_id: Identifier
    recorded_from: Timestamp
    recorded_to: Timestamp
    changed_path: Pointer
    has_reason: bool
    correction: bool
    restoration_source_id: Identifier
    restorations: bool


@with_config(STRICT)
class HistoricalAnchorInput(Pagination, total=False):
    resource_version: Version
    definition_revision: Version
    content_revision: Version
    as_of: Timestamp


@with_config(STRICT)
class HistoryTraversalInput(TypedDict, total=False):
    include_related: bool
    include_archived: bool
    include_deleted: bool
    max_depth: Annotated[int, Field(ge=0, le=20)]
    max_resources: Annotated[int, Field(ge=1, le=200)]
    as_of: Timestamp


@with_config(STRICT)
class CompareRevisionsInput(TypedDict, total=False):
    include_paths: Annotated[list[Pointer], Field(max_length=200)]
    exclude_paths: Annotated[list[Pointer], Field(max_length=200)]
    include_system: bool


@with_config(STRICT)
class RestorationInput(TypedDict):
    source_revision_id: Identifier
    expected_version: Version
    reason: Text


ID = TypeAdapter(Identifier)
VERSION = TypeAdapter(Version)
TIME = TypeAdapter(Timestamp)
_TARGET = TypeAdapter(HistoryTarget)
_HISTORY = TypeAdapter(HistoryQueryInput)
_ANCHOR = TypeAdapter(HistoricalAnchorInput)
COMPARE = TypeAdapter(CompareRevisionsInput)
RESTORE = TypeAdapter(RestorationInput)
_KIND = TypeAdapter(RevisionKindInput)


def history_target(value: ResourceRef | HistoryTarget) -> ResourceRef:
    raw: object = (
        {"kind": value.kind.value, "id": value.id}
        if isinstance(value, ResourceRef)
        else value
    )
    data = validate(_TARGET, raw)
    return ResourceRef(ResourceKind(data["kind"]), data["id"])


def revision_kind(value: RevisionKind | RevisionKindInput) -> RevisionKind:
    return RevisionKind(validate(_KIND, str(value)))


def history_query(value: HistoryQueryInput | None) -> HistoryQuery:
    data = validate(_HISTORY, {} if value is None else value)
    after, before = data.get("recorded_from"), data.get("recorded_to")
    if after is not None and before is not None and after > before:
        raise WorkManagerError(
            ErrorCode.INVALID_TIME_WINDOW, "Invalid history timestamp range"
        )
    try:
        event = ActivityType(data["event_type"]) if "event_type" in data else None
    except ValueError as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_HISTORY_QUERY, "Unknown activity event type"
        ) from exc
    return HistoryQuery(
        limit=data.get("limit", 50),
        offset=data.get("offset", 0),
        direction=SortDirection(data.get("direction", "desc")),
        resource_kind=ResourceKind(data["resource_kind"])
        if "resource_kind" in data
        else None,
        resource_id=data.get("resource_id"),
        revision_kind=RevisionKind(data["revision_kind"])
        if "revision_kind" in data
        else None,
        resource_version=data.get("resource_version"),
        definition_revision=data.get("definition_revision"),
        content_revision=data.get("content_revision"),
        event_type=event,
        actor_id=data.get("actor_id"),
        source_actor_id=data.get("source_actor_id"),
        correlation_id=data.get("correlation_id"),
        operation_id=data.get("operation_id"),
        recorded_from=after,
        recorded_to=before,
        changed_path=data.get("changed_path"),
        has_reason=data.get("has_reason"),
        correction=data.get("correction"),
        restoration_source_id=data.get("restoration_source_id"),
        restorations=data.get("restorations", False),
    )


def historical_anchor(value: HistoricalAnchorInput | None) -> HistoricalAnchor:
    data = validate(_ANCHOR, {} if value is None else value)
    if (
        sum(
            key in data
            for key in (
                "resource_version",
                "definition_revision",
                "content_revision",
                "as_of",
            )
        )
        > 1
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_HISTORY_QUERY, "Choose one historical anchor"
        )
    return HistoricalAnchor(
        data.get("resource_version"),
        data.get("definition_revision"),
        data.get("content_revision"),
        data.get("as_of"),
        data.get("limit", 20),
        data.get("offset", 0),
    )
