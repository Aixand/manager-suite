from typing import Annotated, Literal, NotRequired

from pydantic import BaseModel, ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.assignments.validation import (
    AccountabilityIssueQuery,
    AssignWorkEntry,
    CreateAssignment,
    DelegatedRoleInput,
    EndAssignmentEntry,
    ExternalIdentityInput,
    ReassignWorkEntry,
    SetOwnerEntry,
)
from work_manager.application.context import DEFAULT_MAX_BATCH_SIZE
from work_manager.application.outputs import export_assignment
from work_manager.application.planning.validation import PlanningEvaluation
from work_manager.application.validation import (
    Identifier,
    Pagination,
    Text,
    Version,
    WorkItemQueryInput,
)
from work_manager.core.accountability import ReassignmentResult
from work_manager.interfaces.requests import VersionInput

_STRICT = ConfigDict(extra="forbid", strict=True)


class ChangeExternalIdentity(VersionInput):
    identity: ExternalIdentityInput


class ReassignAssignment(VersionInput):
    new_actor_id: Identifier
    copy_metadata: bool = False


@with_config(_STRICT)
class OwnerPrecondition(TypedDict):
    expected_owner_assignment_id: Identifier | None
    expected_owner_assignment_version: NotRequired[Version | None]
    reason: NotRequired[Text]


class SetOwner(OwnerPrecondition):
    actor_id: Identifier


@with_config(_STRICT)
class TransferOwner(TypedDict):
    new_actor_id: Identifier
    expected_owner_assignment_id: Identifier
    expected_owner_assignment_version: Version
    reason: NotRequired[Text]


@with_config(_STRICT)
class DelegateAssignment(TypedDict):
    delegating_actor_id: Identifier
    delegate_actor_id: Identifier
    role: DelegatedRoleInput
    expected_source_assignment_version: Version
    source_assignment_id: NotRequired[Identifier]
    reason: NotRequired[Text]


@with_config(_STRICT)
class WorkloadQuery(PlanningEvaluation):
    query: NotRequired[WorkItemQueryInput]


@with_config(_STRICT)
class ActorWorkDetailsQuery(TypedDict, total=False):
    query: WorkItemQueryInput
    assignment_page: Pagination


@with_config(_STRICT)
class WorkIssuesQuery(TypedDict, total=False):
    query: WorkItemQueryInput
    issues: AccountabilityIssueQuery


class AssignmentBatchInput(BaseModel):
    model_config = _STRICT


class CreateAssignmentBatch(AssignmentBatchInput):
    action: Literal["create"]
    commands: Annotated[
        list[CreateAssignment], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


class AssignWorkBatch(AssignmentBatchInput):
    action: Literal["assign"]
    commands: Annotated[
        list[AssignWorkEntry], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


class EndAssignmentBatch(AssignmentBatchInput):
    action: Literal["end"]
    commands: Annotated[
        list[EndAssignmentEntry], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


class ReassignWorkBatch(AssignmentBatchInput):
    action: Literal["reassign"]
    commands: Annotated[
        list[ReassignWorkEntry], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


class SetOwnerBatch(AssignmentBatchInput):
    action: Literal["set-owners"]
    commands: Annotated[
        list[SetOwnerEntry], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


AssignmentBatch = (
    CreateAssignmentBatch
    | AssignWorkBatch
    | EndAssignmentBatch
    | ReassignWorkBatch
    | SetOwnerBatch
)


def export_reassignment(result: ReassignmentResult) -> schema.ReassignmentResult:
    return {
        "previous_assignment": export_assignment(result.previous_assignment),
        "new_assignment": export_assignment(result.new_assignment),
    }
