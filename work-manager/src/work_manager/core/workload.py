from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from itertools import chain, groupby
from uuid import UUID

from work_manager.core.accountability import AssignmentRole
from work_manager.core.work import Disposition, StatusCategory


@dataclass(frozen=True, slots=True)
class WorkloadSample:
    work_item_id: UUID
    actor_id: UUID | None
    role: AssignmentRole | None
    category: StatusCategory
    disposition: Disposition
    paused: bool
    ready: bool
    overdue: bool
    due_soon: bool
    estimated_minutes: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ActorWorkload:
    actor_id: UUID
    as_of: datetime
    due_soon_until: datetime
    unique_associated_work_count: int
    by_role: dict[AssignmentRole, int]
    outstanding_assigned_count: int
    pending_count: int
    active_count: int
    paused_count: int
    blocked_count: int
    ready_count: int
    deferred_count: int
    selected_count: int
    overdue_count: int
    due_soon_count: int
    associated_estimated_effort_minutes: int
    unknown_estimate_count: int

    @property
    def owned_count(self) -> int:
        return self.by_role.get(AssignmentRole.OWNER, 0)

    @property
    def assigned_count(self) -> int:
        return self.by_role.get(AssignmentRole.ASSIGNEE, 0)


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkloadTotals:
    unique_work_count: int
    unique_responsibility_work_count: int
    unique_assigned_work_count: int
    unique_owned_work_count: int
    outstanding_work_count: int
    associated_estimated_effort_minutes: int
    unknown_estimate_count: int
    by_role: dict[AssignmentRole, int]


@dataclass(slots=True)
class _ActorCounts:
    roles: Counter[AssignmentRole]
    unique: int = 0
    outstanding: int = 0
    pending: int = 0
    active: int = 0
    paused: int = 0
    blocked: int = 0
    ready: int = 0
    deferred: int = 0
    selected: int = 0
    overdue: int = 0
    due_soon: int = 0
    effort: int = 0
    unknown: int = 0

    def add(self, row: WorkloadSample, roles: set[AssignmentRole]) -> None:
        self.roles.update(roles)
        self.unique += 1
        if AssignmentRole.ASSIGNEE not in roles:
            return
        self.outstanding += not row.category.terminal
        self.pending += row.category is StatusCategory.PENDING
        self.active += row.category is StatusCategory.ACTIVE
        self.paused += row.paused
        self.blocked += not row.ready
        self.ready += row.ready
        self.deferred += row.disposition is Disposition.DEFERRED
        self.selected += row.disposition is Disposition.SELECTED
        self.overdue += row.overdue
        self.due_soon += row.due_soon
        self.effort += row.estimated_minutes or 0
        self.unknown += row.estimated_minutes is None

    def result(
        self, actor_id: UUID, as_of: datetime, due_soon_until: datetime
    ) -> ActorWorkload:
        return ActorWorkload(
            actor_id=actor_id,
            as_of=as_of,
            due_soon_until=due_soon_until,
            unique_associated_work_count=self.unique,
            by_role=dict(self.roles),
            outstanding_assigned_count=self.outstanding,
            pending_count=self.pending,
            active_count=self.active,
            paused_count=self.paused,
            blocked_count=self.blocked,
            ready_count=self.ready,
            deferred_count=self.deferred,
            selected_count=self.selected,
            overdue_count=self.overdue,
            due_soon_count=self.due_soon,
            associated_estimated_effort_minutes=self.effort,
            unknown_estimate_count=self.unknown,
        )


def summarize_workload(
    rows: Iterable[WorkloadSample],
    as_of: datetime,
    due_soon_until: datetime,
    *,
    focus_actor: UUID | None = None,
) -> tuple[WorkloadTotals, list[ActorWorkload]]:
    """Aggregate rows grouped in work-item order using exact integer effort totals."""
    people: dict[UUID, _ActorCounts] = {}
    if focus_actor is not None:
        people[focus_actor] = _ActorCounts(Counter())
    work = responsible = outstanding = effort = unknown = 0
    counts: Counter[AssignmentRole] = Counter()
    for _, group in groupby(rows, key=lambda row: row.work_item_id):
        work += 1
        first = next(group)
        roles: dict[UUID, set[AssignmentRole]] = {}
        for row in chain((first,), group):
            if row.actor_id is not None and row.role is not None:
                roles.setdefault(row.actor_id, set()).add(row.role)
        all_roles: set[AssignmentRole] = set()
        for person, responsibility in roles.items():
            people.setdefault(person, _ActorCounts(Counter())).add(
                first, responsibility
            )
            all_roles.update(responsibility)
        responsible += bool(all_roles)
        outstanding += not first.category.terminal
        counts.update(all_roles)
        if AssignmentRole.ASSIGNEE in all_roles:
            effort += first.estimated_minutes or 0
            unknown += first.estimated_minutes is None
    totals = WorkloadTotals(
        unique_work_count=work,
        unique_responsibility_work_count=responsible,
        unique_assigned_work_count=counts[AssignmentRole.ASSIGNEE],
        unique_owned_work_count=counts[AssignmentRole.OWNER],
        outstanding_work_count=outstanding,
        associated_estimated_effort_minutes=effort,
        unknown_estimate_count=unknown,
        by_role=dict(counts),
    )
    return totals, [
        people[identifier].result(identifier, as_of, due_soon_until)
        for identifier in sorted(people)
    ]
