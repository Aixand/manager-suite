from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from work_manager.core.planning import (
    AggregationScope,
    EffortSummary,
    Priority,
    ProgressSummary,
    WeightedProgressSummary,
)
from work_manager.core.work import StatusCategory


@dataclass(frozen=True, slots=True)
class PlanningSample:
    priority: Priority
    lifecycle_category: StatusCategory
    planned_start_at: datetime | None
    planned_end_at: datetime | None
    due_at: datetime | None
    estimated_minutes: int | None
    actual_minutes: int | None
    progress_percent: int | None
    milestone: bool
    has_conflict: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanningSummary:
    scope: AggregationScope
    as_of: datetime
    due_soon_until: datetime
    upcoming_milestones_until: datetime
    total: int
    outstanding: int
    by_priority: dict[Priority, int]
    overdue: int
    due_soon: int
    without_deadline: int
    without_estimate: int
    without_actual_effort: int
    without_progress: int
    conflicts: int
    upcoming_milestones: int
    progress: ProgressSummary
    weighted_progress: WeightedProgressSummary
    effort: EffortSummary


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def summarize_planning(
    samples: Iterable[PlanningSample],
    scope: AggregationScope,
    *,
    candidate_count: int,
    include_cancelled: bool,
    as_of: datetime,
    due_soon_until: datetime,
    milestones_until: datetime,
) -> PlanningSummary:
    priorities: Counter[Priority] = Counter()
    total = outstanding = overdue = due_soon = upcoming = conflicts = 0
    without_deadline = without_estimate = without_actual = without_progress = 0
    included = estimated_count = actual_count = reported_count = 0
    total_estimated = total_actual = percent_sum = 0
    comparable_count = comparable_estimated = comparable_actual = 0
    weighted_count = weighted_effort = weighted_sum = zero_estimates = 0
    for row in samples:
        total += 1
        priorities[row.priority] += 1
        conflicts += row.has_conflict
        estimate, actual, percent = (
            row.estimated_minutes,
            row.actual_minutes,
            row.progress_percent,
        )
        without_estimate += estimate is None
        without_actual += actual is None
        without_progress += percent is None
        without_deadline += row.due_at is None
        if not row.lifecycle_category.terminal:
            outstanding += 1
            if row.due_at is not None:
                overdue += row.due_at < as_of
                due_soon += as_of <= row.due_at < due_soon_until
            if row.milestone:
                when = row.due_at or row.planned_end_at or row.planned_start_at
                upcoming += when is not None and as_of <= when < milestones_until
        if not include_cancelled and row.lifecycle_category is StatusCategory.CANCELLED:
            continue
        included += 1
        if estimate is not None:
            estimated_count += 1
            total_estimated += estimate
            zero_estimates += estimate == 0
        if actual is not None:
            actual_count += 1
            total_actual += actual
        if percent is not None:
            reported_count += 1
            percent_sum += percent
        if estimate is not None and actual is not None:
            comparable_count += 1
            comparable_estimated += estimate
            comparable_actual += actual
        if estimate is not None and estimate > 0 and percent is not None:
            weighted_count += 1
            weighted_effort += estimate
            weighted_sum += estimate * percent
    return PlanningSummary(
        scope=scope,
        as_of=as_of,
        due_soon_until=due_soon_until,
        upcoming_milestones_until=milestones_until,
        total=total,
        outstanding=outstanding,
        by_priority=dict(priorities),
        overdue=overdue,
        due_soon=due_soon,
        without_deadline=without_deadline,
        without_estimate=without_estimate,
        without_actual_effort=without_actual,
        without_progress=without_progress,
        conflicts=conflicts,
        upcoming_milestones=upcoming,
        progress=ProgressSummary(
            scope,
            included,
            reported_count,
            included - reported_count,
            candidate_count - included,
            _ratio(percent_sum, reported_count),
            _ratio(reported_count, included),
        ),
        weighted_progress=WeightedProgressSummary(
            scope,
            _ratio(weighted_sum, weighted_effort),
            weighted_effort,
            total_estimated,
            weighted_count,
            included,
            candidate_count - included,
            included - estimated_count,
            included - reported_count,
            zero_estimates,
            _ratio(weighted_effort, total_estimated),
            _ratio(weighted_count, included),
        ),
        effort=EffortSummary(
            scope,
            total_estimated,
            total_actual,
            _ratio(estimated_count, included),
            _ratio(actual_count, included),
            comparable_count,
            comparable_actual - comparable_estimated if comparable_count else None,
            _ratio(comparable_actual, comparable_estimated),
        ),
    )
