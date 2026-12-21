from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from work_manager.core.work import StatusCategory


class Priority(StrEnum):
    NONE = "none"
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def importance(self) -> int:
        return PRIORITY_ORDER.index(self)


PRIORITY_ORDER = tuple(Priority)
DEFAULT_DUE_SOON = timedelta(days=7)
MAX_MINUTES = 2**63 - 1


@dataclass(frozen=True, slots=True, kw_only=True)
class Planning:
    priority: Priority = Priority.NONE
    planned_start_at: datetime | None = None
    planned_end_at: datetime | None = None
    due_at: datetime | None = None
    estimated_minutes: int | None = None
    actual_minutes: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Progress:
    percent: int
    reported_at: datetime
    reported_by: UUID
    note: str | None = None


@dataclass(frozen=True, slots=True)
class EffortChange:
    before: int | None
    after: int | None
    actor_id: UUID
    occurred_at: datetime
    reason: str | None
    version: int


@dataclass(frozen=True, slots=True)
class ProgressChange:
    before: Progress | None
    after: Progress | None
    actor_id: UUID
    occurred_at: datetime
    reason: str | None
    version: int


@dataclass(frozen=True, slots=True)
class CompletionTiming:
    completed_at: datetime
    deadline_at_completion: datetime | None

    @property
    def late(self) -> bool | None:
        due = self.deadline_at_completion
        return self.completed_at > due if due is not None else None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkTemporalState:
    as_of: datetime
    due_soon_until: datetime
    overdue: bool
    due_soon: bool
    planned_start_reached: bool
    planned_start_missed: bool
    planned_end_missed: bool
    planned_end_after_due: bool
    completed_late: bool | None
    completed_late_against_current_due: bool | None
    last_completion: CompletionTiming | None


class PlanningDateField(StrEnum):
    PLANNED_START = "planned_start"
    PLANNED_END = "planned_end"
    DUE = "due"
    WINDOW = "window"


class CalendarEventKind(StrEnum):
    PLANNED_START = "planned_start"
    PLANNED_END = "planned_end"
    DUE = "due"
    MILESTONE = "milestone"
    DEFERRAL_REVIEW = "deferral_review"
    STARTED = "started"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    STATUS_CHANGED = "status_changed"


ACTUAL_CALENDAR_EVENTS = frozenset(
    {
        CalendarEventKind.STARTED,
        CalendarEventKind.COMPLETED,
        CalendarEventKind.CANCELLED,
        CalendarEventKind.STATUS_CHANGED,
    }
)


class PlanningConflictCode(StrEnum):
    WORK_PLANNED_END_AFTER_DUE = "WORK_PLANNED_END_AFTER_DUE"
    DEFERRAL_REVIEW_AFTER_DUE = "DEFERRAL_REVIEW_AFTER_DUE"
    PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_START = (
        "PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_START"
    )
    PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_DUE = (
        "PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_DUE"
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanningConflict:
    code: PlanningConflictCode
    work_item_id: UUID
    conflicting_at: datetime
    compared_with: datetime
    prerequisite_id: UUID | None = None
    dependency_id: UUID | None = None


class AggregationScope(StrEnum):
    DIRECT_CHILDREN = "direct_children"
    DESCENDANTS = "descendants"
    LEAF_DESCENDANTS = "leaf_descendants"
    WORKSPACE = "workspace"
    COLLECTION_MEMBERS = "collection_members"


@dataclass(frozen=True, slots=True)
class ProgressSummary:
    scope: AggregationScope
    included_count: int
    reported_count: int
    unknown_count: int
    excluded_count: int
    average_reported_percent: float | None
    coverage_ratio: float | None


@dataclass(frozen=True, slots=True)
class WeightedProgressSummary:
    scope: AggregationScope
    weighted_percent: float | None
    included_effort: int
    total_known_estimated_effort: int
    included_count: int
    eligible_count: int
    excluded_count: int
    unknown_estimate_count: int
    unknown_progress_count: int
    zero_effort_count: int
    effort_coverage_ratio: float | None
    work_item_coverage_ratio: float | None


@dataclass(frozen=True, slots=True)
class EffortSummary:
    scope: AggregationScope
    total_known_estimated_effort: int
    total_known_actual_effort: int
    estimated_effort_coverage: float | None
    actual_effort_coverage: float | None
    comparable_count: int
    effort_variance: int | None
    effort_consumption_ratio: float | None


@dataclass(frozen=True, slots=True)
class CalendarEntry:
    work_item_id: UUID
    title: str
    event_kind: CalendarEventKind
    occurs_at: datetime
    lifecycle_category: StatusCategory
    priority: Priority
    local_date: date


@dataclass(frozen=True, slots=True)
class TimelineEntry:
    work_item_id: UUID
    title: str
    planned_start_at: datetime | None
    planned_end_at: datetime | None
    due_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    cancelled_at: datetime | None
    parent_id: UUID | None
    local_date: date | None
