from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from work_manager.core.dependency_graph import DependencyNode
from work_manager.core.relationships import Relationship
from work_manager.core.work import StatusCategory


class BlockerKind(StrEnum):
    PREREQUISITE = "prerequisite"
    EXPLICIT = "explicit"


class BlockerReason(StrEnum):
    PREREQUISITE_MISSING = "PREREQUISITE_MISSING"
    PREREQUISITE_STATUS_MISSING = "PREREQUISITE_STATUS_MISSING"
    PREREQUISITE_DELETED = "PREREQUISITE_DELETED"
    PREREQUISITE_DUPLICATE = "PREREQUISITE_DUPLICATE"
    PREREQUISITE_SUPERSEDED = "PREREQUISITE_SUPERSEDED"
    PREREQUISITE_ARCHIVED_INCOMPLETE = "PREREQUISITE_ARCHIVED_INCOMPLETE"
    PREREQUISITE_CANCELLED = "PREREQUISITE_CANCELLED"
    PREREQUISITE_ACTIVE = "PREREQUISITE_ACTIVE"
    PREREQUISITE_PENDING = "PREREQUISITE_PENDING"
    EXPLICIT_BLOCKER = "EXPLICIT_BLOCKER"


@dataclass(frozen=True, slots=True, kw_only=True)
class BlockerInfo:
    kind: BlockerKind
    reason_code: BlockerReason
    relationship_id: UUID | None = None
    prerequisite_id: UUID | None = None
    explicit_blocker_id: UUID | None = None
    description: str | None = None

    @property
    def integrity_error(self) -> bool:
        return self.reason_code in {
            BlockerReason.PREREQUISITE_MISSING,
            BlockerReason.PREREQUISITE_STATUS_MISSING,
        }


@dataclass(frozen=True, slots=True)
class DependencyInfo:
    relationship: Relationship
    reason_code: BlockerReason | None
    prerequisite_ready: bool | None = None

    @property
    def dependent_id(self) -> UUID:
        return self.relationship.source.id

    @property
    def prerequisite_id(self) -> UUID:
        return self.relationship.target.id

    @property
    def satisfied(self) -> bool:
        return self.reason_code is None

    @property
    def inconsistent_completion(self) -> bool:
        return self.satisfied and self.prerequisite_ready is False


@dataclass(frozen=True, slots=True)
class DependencyCounts:
    prerequisite_count: int
    unsatisfied_count: int
    explicit_blocker_count: int

    @property
    def satisfied_count(self) -> int:
        return self.prerequisite_count - self.unsatisfied_count

    @property
    def total_blockers(self) -> int:
        return self.unsatisfied_count + self.explicit_blocker_count

    @property
    def ready(self) -> bool:
        return self.total_blockers == 0


@dataclass(frozen=True, slots=True)
class DependencyReadiness(DependencyCounts):
    work_item_id: UUID
    blockers: tuple[BlockerInfo, ...]

    @property
    def truncated(self) -> bool:
        return len(self.blockers) < self.total_blockers


@dataclass(frozen=True, slots=True)
class BlockerSummary(DependencyCounts):
    by_reason: dict[BlockerReason, int]


@dataclass(frozen=True, slots=True)
class DependencySummary:
    total: int
    ready: int
    blocked: int
    with_prerequisites: int
    with_dependents: int
    with_unsatisfied_prerequisites: int
    with_explicit_blockers: int


@dataclass(frozen=True, slots=True, kw_only=True)
class PrerequisiteOverride:
    category: StatusCategory | None = None
    deleted: bool | None = None
    superseded: bool | None = None


class DependencyChangeKind(StrEnum):
    REOPEN_PREREQUISITE = "reopen_prerequisite"
    CANCEL_PREREQUISITE = "cancel_prerequisite"
    DELETE_PREREQUISITE = "delete_prerequisite"
    SUPERSEDE_PREREQUISITE = "supersede_prerequisite"
    ADD_DEPENDENCY = "add_dependency"
    REMOVE_DEPENDENCY = "remove_dependency"


@dataclass(frozen=True, slots=True, kw_only=True)
class DependencyEffect:
    dependent_id: UUID
    relationship_id: UUID | None
    lifecycle_category: StatusCategory
    present_before: bool
    present_after: bool
    reason_before: BlockerReason | None
    reason_after: BlockerReason | None
    blocker_count_before: int
    blocker_count_after: int

    @property
    def satisfied_before(self) -> bool | None:
        return self.reason_before is None if self.present_before else None

    @property
    def satisfied_after(self) -> bool | None:
        return self.reason_after is None if self.present_after else None

    @property
    def ready_before(self) -> bool:
        return self.blocker_count_before == 0

    @property
    def ready_after(self) -> bool:
        return self.blocker_count_after == 0

    @property
    def became_unsatisfied(self) -> bool:
        return self.satisfied_before is not False and self.satisfied_after is False


@dataclass(frozen=True, slots=True)
class DependencyImpact:
    target_work_item_id: UUID
    scenario: DependencyChangeKind | None
    direct_dependents: tuple[DependencyEffect, ...]
    transitive_dependents: tuple[DependencyNode, ...]
    truncated: bool

    @property
    def completed_dependents_affected(self) -> tuple[UUID, ...]:
        return tuple(
            effect.dependent_id
            for effect in self.direct_dependents
            if effect.became_unsatisfied
            and effect.lifecycle_category is StatusCategory.COMPLETED
        )

    @property
    def active_dependents_affected(self) -> tuple[UUID, ...]:
        return tuple(
            effect.dependent_id
            for effect in self.direct_dependents
            if effect.became_unsatisfied
            and effect.lifecycle_category is StatusCategory.ACTIVE
        )
