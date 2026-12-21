from datetime import datetime
from typing import cast
from uuid import UUID

from sqlalchemy import Select, case, func, or_, select
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from work_manager.application.queries import (
    PlanningRange,
    SortDirection,
    SortField,
    TemporalEvaluation,
    WorkItemQuery,
)
from work_manager.core.planning import PRIORITY_ORDER, PlanningDateField
from work_manager.core.relationships import RelationshipKind
from work_manager.core.work import StatusCategory
from work_manager.persistence.hierarchy import WORK_HIERARCHY
from work_manager.persistence.models import RelationshipRow, StatusRow, WorkItemRow
from work_manager.persistence.relationships import work_link_filters


def status_exists(
    workspace_id: UUID, categories: tuple[StatusCategory, ...]
) -> ColumnElement[bool]:
    return WorkItemRow.status_id.in_(
        select(StatusRow.id)
        .where(
            StatusRow.workspace_id == workspace_id,
            StatusRow.category.in_(tuple(category.value for category in categories)),
        )
        .correlate(None)
    )


def temporal_predicates(
    workspace_id: UUID,
    evaluation: TemporalEvaluation,
) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    outstanding = ~status_exists(
        workspace_id, (StatusCategory.COMPLETED, StatusCategory.CANCELLED)
    )
    due = WorkItemRow.due_at
    return (
        outstanding & due.is_not(None) & (due < evaluation.as_of),
        outstanding
        & due.is_not(None)
        & (due >= evaluation.as_of)
        & (due < evaluation.due_soon_until),
    )


def deferral_conflict() -> ColumnElement[bool]:
    return (
        WorkItemRow.deferral_review_at.is_not(None)
        & WorkItemRow.due_at.is_not(None)
        & (WorkItemRow.deferral_review_at > WorkItemRow.due_at)
    )


def has_planning_conflict(
    workspace_id: UUID, *, available_only: bool = False
) -> ColumnElement[bool]:
    prerequisite = aliased(WorkItemRow)
    available_work = (
        WORK_HIERARCHY.available_ids(workspace_id) if available_only else None
    )
    direct = (
        select(RelationshipRow.id)
        .join(
            prerequisite,
            (prerequisite.id == RelationshipRow.target_id)
            & (prerequisite.workspace_id == workspace_id),
        )
        .where(
            *work_link_filters(RelationshipRow, workspace_id, available_work),
            RelationshipRow.kind == RelationshipKind.DEPENDS_ON.value,
            RelationshipRow.source_id == WorkItemRow.id,
            or_(
                prerequisite.planned_end_at > WorkItemRow.planned_start_at,
                prerequisite.planned_end_at > WorkItemRow.due_at,
            ),
        )
        .correlate(WorkItemRow)
        .exists()
    )
    return or_(
        WorkItemRow.planned_end_at.is_not(None)
        & WorkItemRow.due_at.is_not(None)
        & (WorkItemRow.planned_end_at > WorkItemRow.due_at),
        deferral_conflict(),
        direct,
    )


def planning_interval(interval: PlanningRange) -> ColumnElement[bool]:
    if interval.field is PlanningDateField.WINDOW:
        start = func.coalesce(WorkItemRow.planned_start_at, WorkItemRow.planned_end_at)
        end = func.coalesce(WorkItemRow.planned_end_at, WorkItemRow.planned_start_at)
        return (start < interval.end) & (end >= interval.start)
    column = {
        PlanningDateField.PLANNED_START: WorkItemRow.planned_start_at,
        PlanningDateField.PLANNED_END: WorkItemRow.planned_end_at,
        PlanningDateField.DUE: WorkItemRow.due_at,
    }[interval.field]
    return (column >= interval.start) & (column < interval.end)


def milestone_date() -> ColumnElement[datetime | None]:
    return cast(
        ColumnElement[datetime | None],
        func.coalesce(
            WorkItemRow.due_at,
            WorkItemRow.planned_end_at,
            WorkItemRow.planned_start_at,
        ),
    )


def filter_planning(
    statement: Select[WorkItemRow],
    workspace_id: UUID,
    query: WorkItemQuery,
    *,
    available_only: bool = False,
) -> Select[WorkItemRow]:
    options = query.planning
    if options.priorities:
        statement = statement.where(
            WorkItemRow.priority.in_(tuple(p.value for p in options.priorities))
        )
    for column, start, end in (
        (
            WorkItemRow.planned_start_at,
            options.planned_start_from,
            options.planned_start_to,
        ),
        (WorkItemRow.planned_end_at, options.planned_end_from, options.planned_end_to),
        (WorkItemRow.due_at, options.due_from, options.due_to),
    ):
        if start is not None:
            statement = statement.where(column >= start)
        if end is not None:
            statement = statement.where(column < end)
    for column, low, high in (
        (
            WorkItemRow.estimated_minutes,
            options.estimated_minutes_from,
            options.estimated_minutes_to,
        ),
        (
            WorkItemRow.actual_minutes,
            options.actual_minutes_from,
            options.actual_minutes_to,
        ),
        (WorkItemRow.progress_percent, options.progress_from, options.progress_to),
    ):
        if low is not None:
            statement = statement.where(column >= low)
        if high is not None:
            statement = statement.where(column <= high)
    for expected, absent in (
        (options.missing_estimate, WorkItemRow.estimated_minutes.is_(None)),
        (options.missing_actual_effort, WorkItemRow.actual_minutes.is_(None)),
        (options.missing_progress, WorkItemRow.progress_percent.is_(None)),
        (options.missing_due_date, WorkItemRow.due_at.is_(None)),
        (
            options.missing_planning_window,
            WorkItemRow.planned_start_at.is_(None)
            & WorkItemRow.planned_end_at.is_(None),
        ),
    ):
        if expected is not None:
            statement = statement.where(absent if expected else ~absent)
    if options.unplanned:
        statement = statement.where(
            WorkItemRow.planned_start_at.is_(None),
            WorkItemRow.planned_end_at.is_(None),
            WorkItemRow.due_at.is_(None),
        )
    if options.excluded_category is not None:
        statement = statement.where(
            ~status_exists(workspace_id, (options.excluded_category,))
        )
    if options.planning_conflict is not None:
        match = has_planning_conflict(workspace_id, available_only=available_only)
        statement = statement.where(match if options.planning_conflict else ~match)
    if options.deferral_conflict:
        statement = statement.where(deferral_conflict())
    if options.interval is not None:
        statement = statement.where(planning_interval(options.interval))
    if options.milestone_window is not None:
        statement = statement.where(
            matches_window(milestone_date(), *options.milestone_window)
        )
    if options.evaluation is not None:
        overdue, due_soon = temporal_predicates(workspace_id, options.evaluation)
        eligible = WorkItemRow.planned_start_at.is_(None) | (
            WorkItemRow.planned_start_at <= options.evaluation.as_of
        )
        for outcome, condition in (
            (options.overdue, overdue),
            (options.due_soon, due_soon),
            (options.planned_start_eligible, eligible),
        ):
            if outcome is not None:
                statement = statement.where(condition if outcome else ~condition)
    return statement


def planning_order(
    query: WorkItemQuery,
) -> (
    tuple[
        ColumnElement[int] | ColumnElement[datetime] | ColumnElement[datetime | None],
        ...,
    ]
    | None
):
    if query.sort is SortField.PRIORITY:
        rank = case(
            {priority.value: priority.importance for priority in PRIORITY_ORDER},
            value=WorkItemRow.priority,
        )
        primary = rank.asc() if query.direction is SortDirection.ASC else rank.desc()
        sort = query.planning.secondary_sort
        if sort is SortField.DUE_AT:
            return (
                primary,
                WorkItemRow.due_at.asc().nulls_last(),
                WorkItemRow.created_at.asc(),
            )
        if sort is SortField.UPDATED_AT:
            return primary, WorkItemRow.updated_at.desc(), WorkItemRow.created_at.asc()
        return primary, WorkItemRow.created_at.asc()
    if query.sort is SortField.MILESTONE_DATE:
        moment = milestone_date()
        direction = (
            moment.asc() if query.direction is SortDirection.ASC else moment.desc()
        )
        return direction, WorkItemRow.created_at.asc()
    if query.sort is SortField.DUE_AT:
        order = (
            WorkItemRow.due_at.asc()
            if query.direction is SortDirection.ASC
            else WorkItemRow.due_at.desc()
        )
        return order.nulls_last(), WorkItemRow.created_at.asc()
    return None


def matches_window(
    column: ColumnElement[datetime | None],
    start: datetime,
    end: datetime,
) -> ColumnElement[bool]:
    return (column >= start) & (column < end)
