from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from work_manager.core.shared import Actor, JsonObject, empty_metadata
from work_manager.core.work import WorkItem


class AssignmentRole(StrEnum):
    OWNER = "owner"
    ASSIGNEE = "assignee"
    CONTRIBUTOR = "contributor"
    REVIEWER = "reviewer"
    APPROVER = "approver"
    WATCHER = "watcher"


class AssignmentState(StrEnum):
    ACTIVE = "active"
    ENDED = "ended"
    ANY = "any"


@dataclass(frozen=True, slots=True)
class ExternalIdentity:
    workspace_id: UUID
    actor_id: UUID
    namespace: str
    external_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Assignment:
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    actor_id: UUID
    role: AssignmentRole
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None = None
    ended_by: UUID | None = None
    end_reason: str | None = None
    delegated_from_assignment_id: UUID | None = None
    metadata: JsonObject = field(default_factory=empty_metadata)
    version: int = 1

    @property
    def active(self) -> bool:
        return self.ended_at is None


@dataclass(frozen=True, slots=True)
class ReassignmentResult:
    previous_assignment: Assignment
    new_assignment: Assignment


class AccountabilityIssueKind(StrEnum):
    NO_OWNER = "NO_OWNER"
    NO_ASSIGNEE = "NO_ASSIGNEE"
    NO_REVIEWER = "NO_REVIEWER"
    NO_APPROVER = "NO_APPROVER"
    INACTIVE_OWNER = "INACTIVE_OWNER"
    INACTIVE_ASSIGNEE = "INACTIVE_ASSIGNEE"
    INACTIVE_CONTRIBUTOR = "INACTIVE_CONTRIBUTOR"
    INACTIVE_REVIEWER = "INACTIVE_REVIEWER"
    INACTIVE_APPROVER = "INACTIVE_APPROVER"
    INACTIVE_WATCHER = "INACTIVE_WATCHER"


@dataclass(frozen=True, slots=True)
class AccountabilityIssue:
    work_item_id: UUID
    kind: AccountabilityIssueKind
    role: AssignmentRole
    actor_id: UUID | None = None
    assignment_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AssignmentParticipant:
    assignment: Assignment
    actor: Actor


@dataclass(frozen=True, slots=True)
class AncestorResponsibility:
    participant: AssignmentParticipant
    depth: int

    @property
    def ancestor_id(self) -> UUID:
        return self.participant.assignment.work_item_id


@dataclass(frozen=True, slots=True)
class AccountableWork:
    work_item: WorkItem
    owner: AssignmentParticipant | None
    participants: tuple[AssignmentParticipant, ...]
    issues: tuple[AccountabilityIssue, ...]
    truncated: bool

    def actors_for(self, role: AssignmentRole) -> tuple[Actor, ...]:
        return tuple(
            participant.actor
            for participant in self.participants
            if participant.assignment.role is role
        )

    @property
    def assignees(self) -> tuple[Actor, ...]:
        return self.actors_for(AssignmentRole.ASSIGNEE)

    @property
    def contributors(self) -> tuple[Actor, ...]:
        return self.actors_for(AssignmentRole.CONTRIBUTOR)

    @property
    def reviewers(self) -> tuple[Actor, ...]:
        return self.actors_for(AssignmentRole.REVIEWER)

    @property
    def approvers(self) -> tuple[Actor, ...]:
        return self.actors_for(AssignmentRole.APPROVER)

    @property
    def watchers(self) -> tuple[Actor, ...]:
        return self.actors_for(AssignmentRole.WATCHER)
