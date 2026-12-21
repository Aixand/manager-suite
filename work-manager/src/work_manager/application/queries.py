from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Generic, TypeVar
from uuid import UUID

from work_manager.core.accountability import (
    AccountabilityIssueKind,
    AssignmentRole,
    AssignmentState,
)
from work_manager.core.coordination import (
    BlockerInfo,
    DependencyInfo,
    DependencyReadiness,
)
from work_manager.core.intake import Relationship, RelationshipState
from work_manager.core.lifecycle import (
    AllowedTransition,
    LifecycleHistoryEntry,
    LifecycleSummary,
)
from work_manager.core.organization import Collection, CollectionKind, MemberEntry
from work_manager.core.planning import (
    EffortSummary,
    Planning,
    PlanningConflict,
    PlanningDateField,
    Priority,
    Progress,
    ProgressSummary,
    WeightedProgressSummary,
    WorkTemporalState,
)
from work_manager.core.relationships import RelationshipDirection, RelationshipKind
from work_manager.core.shared import ActivityEvent, ActorKind, ResourceKind, Workspace
from work_manager.core.work import (
    Deferral,
    Disposition,
    Maturity,
    Origin,
    Provenance,
    StatusCategory,
    StatusDefinition,
    WorkItem,
)


class Visibility(StrEnum):
    ACTIVE = "active"
    ANY = "any"
    ONLY = "only"


class SortField(StrEnum):
    CREATED_AT = "created_at"
    UPDATED_AT = "updated_at"
    ENDED_AT = "ended_at"
    NAME = "name"
    TITLE = "title"
    PRIORITY = "priority"
    DUE_AT = "due_at"
    MILESTONE_DATE = "milestone_date"
    POSITION = "position"


class SortDirection(StrEnum):
    ASC = "asc"
    DESC = "desc"


@dataclass(frozen=True, slots=True, kw_only=True)
class PageQuery:
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class ResourceQuery(PageQuery):
    sort: SortField = SortField.CREATED_AT
    direction: SortDirection = SortDirection.DESC
    archive_state: Visibility = Visibility.ACTIVE


class LeafKind(StrEnum):
    STRUCTURAL = "structural"
    VISIBLE = "visible"


@dataclass(frozen=True, slots=True)
class TemporalEvaluation:
    as_of: datetime
    due_soon_until: datetime


@dataclass(frozen=True, slots=True)
class PlanningRange:
    field: PlanningDateField
    start: datetime
    end: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanningFilter:
    priorities: tuple[Priority, ...] = ()
    secondary_sort: SortField = SortField.CREATED_AT
    planned_start_from: datetime | None = None
    planned_start_to: datetime | None = None
    planned_end_from: datetime | None = None
    planned_end_to: datetime | None = None
    due_from: datetime | None = None
    due_to: datetime | None = None
    overdue: bool | None = None
    due_soon: bool | None = None
    evaluation: TemporalEvaluation | None = None
    planned_start_eligible: bool | None = None
    estimated_minutes_from: int | None = None
    estimated_minutes_to: int | None = None
    actual_minutes_from: int | None = None
    actual_minutes_to: int | None = None
    progress_from: int | None = None
    progress_to: int | None = None
    missing_estimate: bool | None = None
    missing_actual_effort: bool | None = None
    missing_progress: bool | None = None
    missing_due_date: bool | None = None
    missing_planning_window: bool | None = None
    unplanned: bool = False
    planning_conflict: bool | None = None
    deferral_conflict: bool = False
    interval: PlanningRange | None = None
    milestone_window: tuple[datetime, datetime] | None = None
    excluded_category: StatusCategory | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkItemQuery(ResourceQuery):
    planning: PlanningFilter = field(default_factory=PlanningFilter)
    actor_id: UUID | None = None
    actor_kind: ActorKind | None = None
    assignment_role: AssignmentRole | None = None
    assignment_state: AssignmentState | None = None
    has_owner: bool | None = None
    has_assignee: bool | None = None
    type_id: UUID | None = None
    status_id: UUID | None = None
    status_key: str | None = None
    lifecycle_category: StatusCategory | None = None
    dependency_ready: bool | None = None
    dependency_blocked: bool | None = None
    actionable: bool = False
    has_prerequisites: bool | None = None
    has_dependents: bool | None = None
    has_explicit_blockers: bool | None = None
    has_unsatisfied_prerequisites: bool | None = None
    depends_on_id: UUID | None = None
    required_by_id: UUID | None = None
    relationship_kind: RelationshipKind | None = None
    related_work_item_id: UUID | None = None
    excluded_status_id: UUID | None = None
    excluded_disposition: Disposition | None = None
    terminal: bool | None = None
    started_from: datetime | None = None
    started_to: datetime | None = None
    completed_from: datetime | None = None
    completed_to: datetime | None = None
    cancelled_from: datetime | None = None
    cancelled_to: datetime | None = None
    status_changed_from: datetime | None = None
    status_changed_to: datetime | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    updated_from: datetime | None = None
    updated_to: datetime | None = None
    deletion_state: Visibility = Visibility.ACTIVE
    title: str | None = None
    parent_id: UUID | None = None
    parent_filtered: bool = False
    root_only: bool = False
    leaf_kind: LeafKind | None = None
    leaf_visibility: HierarchyPage | None = None
    ancestor_id: UUID | None = None
    max_depth: int | None = None
    min_depth: int = 1
    collection_id: UUID | None = None
    type_key: str | None = None
    origin: Origin | None = None
    source_work_item_id: UUID | None = None
    source_actor_id: UUID | None = None
    maturity: Maturity | None = None
    disposition: Disposition | None = None
    review_from: datetime | None = None
    review_to: datetime | None = None
    duplicate_state: RelationshipState = RelationshipState.ANY
    supersession_state: RelationshipState = RelationshipState.ANY
    include_terminal: bool = True
    duplicate_target_id: UUID | None = None


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Page(Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.items) < self.total


@dataclass(frozen=True, slots=True, kw_only=True)
class HierarchyPage(PageQuery):
    archive_state: Visibility = Visibility.ACTIVE
    deletion_state: Visibility = Visibility.ACTIVE
    max_depth: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CollectionQuery(HierarchyPage):
    kind: CollectionKind | None = None
    parent_id: UUID | None = None
    parent_filtered: bool = False
    root_only: bool = False
    sort: SortField = SortField.CREATED_AT
    direction: SortDirection = SortDirection.DESC
    member_item_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class HierarchyRow(Generic[T]):
    resource: T
    depth: int
    child_count: int


@dataclass(frozen=True, slots=True)
class WorkTreeNode:
    item: WorkItem
    children: list[WorkTreeNode]
    has_more_children: bool


@dataclass(frozen=True, slots=True)
class WorkTree:
    roots: list[WorkTreeNode]
    truncated: bool


@dataclass(frozen=True, slots=True)
class CollectionTreeNode:
    collection: Collection
    children: list[CollectionTreeNode]
    has_more_children: bool


@dataclass(frozen=True, slots=True)
class CollectionTree:
    roots: list[CollectionTreeNode]
    truncated: bool


@dataclass(frozen=True, slots=True)
class OrganizationContext:
    workspace: Workspace
    item: WorkItem
    parent: WorkItem | None
    ancestors: Page[WorkItem]
    children: Page[WorkItem]
    memberships: Page[MemberEntry]


@dataclass(frozen=True, slots=True)
class IntakeContext:
    organization: OrganizationContext
    original_content: str | None
    provenance: Provenance
    source_work_item: WorkItem | None
    duplicate_target: WorkItem | None
    superseded_by: Relationship | None
    supersedes: Page[Relationship]
    deferral: Deferral | None
    activity: Page[ActivityEvent]

    @property
    def item(self) -> WorkItem:
        return self.organization.item


@dataclass(frozen=True, slots=True)
class LifecycleContext:
    item: WorkItem
    status: StatusDefinition
    category: StatusCategory
    allowed_transitions: tuple[AllowedTransition, ...]
    history: Page[LifecycleHistoryEntry]
    children: LifecycleSummary
    descendants: LifecycleSummary


@dataclass(frozen=True, slots=True, kw_only=True)
class RelationshipQuery(PageQuery):
    kind: RelationshipKind | None = None
    source_id: UUID | None = None
    target_id: UUID | None = None
    source_kind: ResourceKind | None = None
    target_kind: ResourceKind | None = None
    knowledge_record_id: UUID | None = None
    work_pair_only: bool = False
    available_only: bool = False
    work_item_id: UUID | None = None
    direction: RelationshipDirection = RelationshipDirection.BOTH
    removal_state: Visibility = Visibility.ACTIVE
    sort: SortField = SortField.CREATED_AT
    sort_direction: SortDirection = SortDirection.DESC


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkBlockerQuery(PageQuery):
    work_item_id: UUID | None = None
    resolution_state: Visibility = Visibility.ACTIVE


@dataclass(frozen=True, slots=True)
class CoordinationContext:
    work_item: WorkItem
    relationships: Page[Relationship]
    prerequisites: Page[DependencyInfo]
    dependents: Page[DependencyInfo]
    blockers: Page[BlockerInfo]
    readiness: DependencyReadiness
    lifecycle_category: StatusCategory

    @property
    def maturity(self) -> Maturity:
        return self.work_item.maturity

    @property
    def disposition(self) -> Disposition:
        return self.work_item.disposition

    @property
    def truncated(self) -> bool:
        return any(
            page.has_more or page.offset > 0
            for page in (
                self.relationships,
                self.prerequisites,
                self.dependents,
                self.blockers,
            )
        )


@dataclass(frozen=True, slots=True)
class PlanningConflictPage(Page[PlanningConflict]):
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class PlanningContext:
    work_item: WorkItem
    temporal_state: WorkTemporalState
    dependency_readiness: DependencyReadiness
    planning_conflicts: Page[PlanningConflict]
    descendant_progress: ProgressSummary
    weighted_progress: WeightedProgressSummary
    effort_summary: EffortSummary
    descendants_truncated: bool

    @property
    def planning(self) -> Planning | None:
        return self.work_item.planning

    @property
    def progress(self) -> Progress | None:
        return self.work_item.progress


@dataclass(frozen=True, slots=True, kw_only=True)
class ActorQuery(PageQuery):
    kind: ActorKind | None = None
    active: bool | None = None
    key: str | None = None
    sort: SortField = SortField.CREATED_AT
    direction: SortDirection = SortDirection.DESC


@dataclass(frozen=True, slots=True, kw_only=True)
class AssignmentQuery(PageQuery):
    work_item_id: UUID | None = None
    actor_id: UUID | None = None
    actor_kind: ActorKind | None = None
    role: AssignmentRole | None = None
    excluded_roles: tuple[AssignmentRole, ...] = ()
    state: AssignmentState = AssignmentState.ACTIVE
    available_only: bool = False
    sort: SortField = SortField.CREATED_AT
    direction: SortDirection = SortDirection.DESC


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountabilityQuery:
    page: PageQuery
    kinds: tuple[AccountabilityIssueKind, ...] = ()
    required_roles: tuple[AssignmentRole, ...] = ()
    actor_id: UUID | None = None
    actor_kind: ActorKind | None = None
