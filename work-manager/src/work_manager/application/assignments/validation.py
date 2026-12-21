from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager.application.validation import (
    ActorKindInput,
    AssignmentRoleInput,
    AssignmentStateInput,
    Identifier,
    Metadata,
    Name,
    Pagination,
    Text,
    Version,
)

STRICT = ConfigDict(extra="forbid", strict=True)
DelegatedRoleInput = Literal["assignee", "contributor"]
DiagnosticRoleInput = Literal["reviewer", "approver"]
IssueKindInput = Literal[
    "NO_OWNER",
    "NO_ASSIGNEE",
    "NO_REVIEWER",
    "NO_APPROVER",
    "INACTIVE_OWNER",
    "INACTIVE_ASSIGNEE",
    "INACTIVE_CONTRIBUTOR",
    "INACTIVE_REVIEWER",
    "INACTIVE_APPROVER",
    "INACTIVE_WATCHER",
]


@with_config(STRICT)
class ExternalIdentityInput(TypedDict):
    namespace: Name
    external_id: Name


@with_config(STRICT)
class CreateActor(TypedDict):
    key: Name
    name: Name
    kind: ActorKindInput
    workspace_id: NotRequired[Identifier]
    description: NotRequired[Text]
    metadata: NotRequired[Metadata]
    external_identities: NotRequired[list[ExternalIdentityInput]]


@with_config(STRICT)
class ActorPatch(TypedDict, total=False):
    name: Name
    description: Text
    metadata: Metadata


@with_config(STRICT)
class ActorQueryInput(Pagination, total=False):
    kind: ActorKindInput
    active: bool
    key: Name
    sort: Literal["created_at", "updated_at", "name"]
    direction: Literal["asc", "desc"]


@with_config(STRICT)
class CreateAssignment(TypedDict):
    work_item_id: Identifier
    actor_id: Identifier
    role: AssignmentRoleInput
    workspace_id: NotRequired[Identifier]
    metadata: NotRequired[Metadata]
    reason: NotRequired[Text]


@with_config(STRICT)
class AssignmentPatch(TypedDict, total=False):
    metadata: Metadata


@with_config(STRICT)
class AssignmentQueryInput(Pagination, total=False):
    work_item_id: Identifier
    actor_id: Identifier
    actor_kind: ActorKindInput
    role: AssignmentRoleInput
    state: AssignmentStateInput
    sort: Literal["created_at", "updated_at", "ended_at"]
    direction: Literal["asc", "desc"]


@with_config(STRICT)
class EndAssignmentEntry(TypedDict):
    assignment_id: Identifier
    expected_version: Version
    reason: NotRequired[Text]


@with_config(STRICT)
class AssignWorkEntry(TypedDict):
    work_item_id: Identifier
    actor_id: Identifier
    metadata: NotRequired[Metadata]
    reason: NotRequired[Text]


@with_config(STRICT)
class ReassignWorkEntry(TypedDict):
    assignment_id: Identifier
    new_actor_id: Identifier
    expected_version: Version
    reason: NotRequired[Text]
    copy_metadata: NotRequired[bool]


@with_config(STRICT)
class SetOwnerEntry(TypedDict):
    work_item_id: Identifier
    actor_id: Identifier
    expected_owner_assignment_id: Identifier | None
    expected_owner_assignment_version: NotRequired[Version | None]
    reason: NotRequired[Text]


@with_config(STRICT)
class ActorActivityQueryInput(Pagination, total=False):
    include_targeted: bool


@with_config(STRICT)
class AccountabilityIssueQuery(Pagination, total=False):
    kinds: Annotated[list[IssueKindInput], Field(min_length=1, max_length=10)]
    require_roles: Annotated[list[DiagnosticRoleInput], Field(max_length=2)]


@with_config(STRICT)
class AccountabilityContextQuery(Pagination, total=False):
    include_archived: bool
    include_deleted: bool
    include_ancestors: bool
    max_depth: Annotated[int, Field(ge=1, le=200)]
    include_ended: bool
