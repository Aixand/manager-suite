from dataclasses import dataclass
from typing import Annotated, Literal, NotRequired
from uuid import UUID

from pydantic import Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.discovery.validation import STRICT, QuerySpecInput
from work_manager.application.errors import ErrorCode
from work_manager.application.queries import Page
from work_manager.application.validation import (
    DispositionInput,
    Identifier,
    Metadata,
    PriorityInput,
    Text,
    Timestamp,
    Version,
)
from work_manager.core.discovery import QueryReadCut
from work_manager.core.history import FieldChange
from work_manager.core.shared import ActivityEvent, ResourceRef

MAX_BULK_BYTES = 262_144
MAX_BULK_TARGETS = 100

BulkCommandType = Literal[
    "create_work_item",
    "update_work_item",
    "refine_work_item",
    "triage_work_item",
    "set_work_priority",
    "update_work_planning",
    "set_work_disposition",
    "move_to_backlog",
    "select_work",
    "defer_work",
    "move_work",
    "transition_work",
    "add_dependency",
    "remove_dependency",
    "add_collection_membership",
    "remove_collection_membership",
    "create_assignment",
    "end_assignment",
    "create_knowledge_record",
    "register_evidence",
    "assess_acceptance_criterion",
    "assess_work_outcome",
]


@with_config(STRICT)
class BulkCommandInput(TypedDict):
    command_type: BulkCommandType
    target_id: NotRequired[Identifier]
    expected_version: NotRequired[Version]
    payload: NotRequired[dict[str, object]]


@with_config(STRICT)
class BulkOperationInput(TypedDict):
    commands: list[BulkCommandInput]
    atomic: NotRequired[Literal[True]]


@with_config(STRICT)
class ExplicitBulkTarget(TypedDict):
    id: Identifier
    expected_version: NotRequired[Version]


@with_config(STRICT)
class BulkTargetInput(TypedDict, total=False):
    identifiers: Annotated[
        list[Identifier | ExplicitBulkTarget], Field(min_length=1, max_length=500)
    ]
    query: QuerySpecInput
    maximum_targets: Annotated[int, Field(ge=1, le=MAX_BULK_TARGETS)]
    as_of: Timestamp


BulkWorkAction = Literal[
    "update_work_item",
    "refine_work_item",
    "triage_work_item",
    "set_work_priority",
    "update_work_planning",
    "set_work_disposition",
    "move_to_backlog",
    "select_work",
    "defer_work",
    "move_work",
    "transition_work",
    "add_collection_membership",
    "remove_collection_membership",
]


@with_config(STRICT)
class BulkWorkSelection(TypedDict):
    selection: BulkTargetInput
    selection_token: NotRequired[Annotated[str, Field(min_length=1, max_length=4096)]]
    fresh_selection: NotRequired[bool]


@with_config(STRICT)
class BulkWorkMutationInput(BulkWorkSelection):
    command_type: BulkWorkAction
    payload: NotRequired[dict[str, object]]


@with_config(STRICT)
class ReasonPayload(TypedDict, total=False):
    reason: Text


@with_config(STRICT)
class DispositionPayload(ReasonPayload):
    disposition: DispositionInput


@with_config(STRICT)
class PriorityPayload(ReasonPayload):
    priority: PriorityInput


@with_config(STRICT)
class DeferPayload(ReasonPayload, total=False):
    review_at: Timestamp


@with_config(STRICT)
class MovePayload(TypedDict):
    parent_id: Identifier | None


@with_config(STRICT)
class TransitionPayload(ReasonPayload):
    status_id: Identifier


@with_config(STRICT)
class CollectionPayload(TypedDict):
    collection_id: Identifier
    metadata: NotRequired[Metadata]


@with_config(STRICT)
class DependencyPayload(ReasonPayload):
    prerequisite_id: Identifier
    description: NotRequired[Text]
    metadata: NotRequired[Metadata]


@dataclass(frozen=True, slots=True)
class SelectedWork:
    id: UUID
    version: int


@dataclass(frozen=True, slots=True)
class BulkTargets:
    items: tuple[SelectedWork, ...]
    read_cut: QueryReadCut
    selection_token: str


CommandState = Literal[
    "proposed", "committed", "no_change", "rolled_back", "failed", "not_attempted"
]


@dataclass(frozen=True, slots=True)
class BulkCommandResult:
    index: int
    command_type: BulkCommandType
    state: CommandState
    target: ResourceRef | None
    before_version: int | None
    after_version: int | None
    changes: tuple[FieldChange, ...] = ()
    error_code: ErrorCode | None = None
    message: str | None = None
    impact_diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BulkOperationResult:
    id: UUID | None
    operation_id: UUID | None
    correlation_id: str | None
    atomic: bool
    committed: bool
    requested_count: int
    successful_count: int
    failed_count: int
    results: tuple[BulkCommandResult, ...]
    selection: BulkTargets | None = None


@dataclass(frozen=True, slots=True)
class BulkPreview:
    valid: bool
    atomic: bool
    target_count: int
    read_cut: QueryReadCut
    results: tuple[BulkCommandResult, ...]
    selection: BulkTargets | None = None


@dataclass(frozen=True, slots=True)
class BulkOperationContext:
    operation: BulkOperationResult
    activity: Page[ActivityEvent]


BULK_COMMAND = TypeAdapter(BulkCommandInput)
BULK_OPERATION = TypeAdapter(BulkOperationInput)
BULK_TARGET = TypeAdapter(BulkTargetInput)
BULK_MUTATION = TypeAdapter(BulkWorkMutationInput)
