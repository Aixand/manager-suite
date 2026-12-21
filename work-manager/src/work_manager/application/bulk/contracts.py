"""Typed inputs for bulk authors and envelopes for canonical batch diagnostics."""

from typing import Annotated, Generic, Literal, NotRequired, TypeVar

from pydantic import Field, PlainSerializer, PlainValidator, with_config
from typing_extensions import TypeAliasType, TypedDict

from work_manager.application.assignments.validation import CreateAssignment
from work_manager.application.bulk.models import (
    BULK_MUTATION,
    BULK_OPERATION,
    BulkOperationInput,
    BulkWorkMutationInput,
    BulkWorkSelection,
    CollectionPayload,
    DeferPayload,
    DependencyPayload,
    DispositionPayload,
    MovePayload,
    PriorityPayload,
    ReasonPayload,
    TransitionPayload,
)
from work_manager.application.discovery.validation import STRICT
from work_manager.application.intake.validation import RefinementPatch, TriageCommand
from work_manager.application.knowledge.validation import CreateKnowledgeRecord
from work_manager.application.outcomes.validation import (
    AssessCriterion,
    AssessOutcome,
    RegisterEvidence,
)
from work_manager.application.planning.validation import PlanningPatch
from work_manager.application.validation import (
    CreateWorkItem,
    Identifier,
    Version,
    WorkItemPatch,
)

_Action = TypeVar("_Action", bound=str)
_Payload = TypeVar("_Payload")


@with_config(STRICT)
class CreationCommand(TypedDict, Generic[_Action, _Payload]):
    command_type: _Action
    payload: _Payload


@with_config(STRICT)
class _VersionedTarget(TypedDict):
    target_id: Identifier
    expected_version: Version


@with_config(STRICT)
class TargetCommand(_VersionedTarget, Generic[_Action, _Payload]):
    command_type: _Action
    payload: _Payload


@with_config(STRICT)
class OptionalPayloadTargetCommand(_VersionedTarget, Generic[_Action, _Payload]):
    command_type: _Action
    payload: NotRequired[_Payload]


TypedBulkCommand = Annotated[
    CreationCommand[Literal["create_work_item"], CreateWorkItem]
    | CreationCommand[Literal["create_assignment"], CreateAssignment]
    | CreationCommand[Literal["create_knowledge_record"], CreateKnowledgeRecord]
    | CreationCommand[Literal["register_evidence"], RegisterEvidence]
    | CreationCommand[Literal["assess_acceptance_criterion"], AssessCriterion]
    | CreationCommand[Literal["assess_work_outcome"], AssessOutcome]
    | TargetCommand[Literal["set_work_priority"], PriorityPayload]
    | TargetCommand[Literal["set_work_disposition"], DispositionPayload]
    | TargetCommand[Literal["move_work"], MovePayload]
    | TargetCommand[Literal["transition_work"], TransitionPayload]
    | TargetCommand[Literal["add_dependency"], DependencyPayload]
    | TargetCommand[Literal["add_collection_membership"], CollectionPayload]
    | OptionalPayloadTargetCommand[Literal["update_work_item"], WorkItemPatch]
    | OptionalPayloadTargetCommand[Literal["refine_work_item"], RefinementPatch]
    | OptionalPayloadTargetCommand[Literal["triage_work_item"], TriageCommand]
    | OptionalPayloadTargetCommand[Literal["update_work_planning"], PlanningPatch]
    | OptionalPayloadTargetCommand[Literal["defer_work"], DeferPayload]
    | OptionalPayloadTargetCommand[
        Literal[
            "move_to_backlog",
            "select_work",
            "remove_dependency",
            "remove_collection_membership",
            "end_assignment",
        ],
        ReasonPayload,
    ],
    Field(discriminator="command_type"),
]


@with_config(STRICT)
class BulkOperationRequest(TypedDict):
    commands: list[TypedBulkCommand]
    atomic: NotRequired[Literal[True]]


@with_config(STRICT)
class SelectedCommand(BulkWorkSelection, Generic[_Action, _Payload]):
    command_type: _Action
    payload: _Payload


@with_config(STRICT)
class OptionalPayloadSelectedCommand(BulkWorkSelection, Generic[_Action, _Payload]):
    command_type: _Action
    payload: NotRequired[_Payload]


BulkWorkMutationRequest = TypeAliasType(
    "BulkWorkMutationRequest",
    Annotated[
        SelectedCommand[Literal["set_work_priority"], PriorityPayload]
        | SelectedCommand[Literal["set_work_disposition"], DispositionPayload]
        | SelectedCommand[Literal["move_work"], MovePayload]
        | SelectedCommand[Literal["transition_work"], TransitionPayload]
        | SelectedCommand[
            Literal["add_collection_membership", "remove_collection_membership"],
            CollectionPayload,
        ]
        | OptionalPayloadSelectedCommand[Literal["update_work_item"], WorkItemPatch]
        | OptionalPayloadSelectedCommand[Literal["refine_work_item"], RefinementPatch]
        | OptionalPayloadSelectedCommand[Literal["triage_work_item"], TriageCommand]
        | OptionalPayloadSelectedCommand[Literal["update_work_planning"], PlanningPatch]
        | OptionalPayloadSelectedCommand[Literal["defer_work"], DeferPayload]
        | OptionalPayloadSelectedCommand[
            Literal["move_to_backlog", "select_work"], ReasonPayload
        ],
        Field(discriminator="command_type"),
    ],
)


def _read_batch(value: object) -> BulkOperationInput:
    return BULK_OPERATION.validate_python(value)


def _read_selection(value: object) -> BulkWorkMutationInput:
    return BULK_MUTATION.validate_python(value)


def _wire_document(value: object) -> object:
    return value


# Preserve the command payload until the application evaluates the batch. This
# allows a rejected command to keep its index and the rollback status of peers.
BulkOperationSubmission = TypeAliasType(
    "BulkOperationSubmission",
    Annotated[
        BulkOperationRequest,
        PlainValidator(_read_batch, json_schema_input_type=BulkOperationRequest),
        PlainSerializer(_wire_document, return_type=BulkOperationInput),
    ],
)
BulkWorkMutationSubmission = TypeAliasType(
    "BulkWorkMutationSubmission",
    Annotated[
        BulkWorkMutationRequest,
        PlainValidator(_read_selection, json_schema_input_type=BulkWorkMutationRequest),
        PlainSerializer(_wire_document, return_type=BulkWorkMutationInput),
    ],
)
