from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import DateTime, Select, Uuid, func, literal, select, union_all
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import CTE

from work_manager.application.queries import Page, PageQuery
from work_manager.core.planning import (
    CalendarEntry,
    CalendarEventKind,
    PlanningConflict,
    PlanningConflictCode,
    Priority,
    TimelineEntry,
)
from work_manager.core.planning_metrics import PlanningSample
from work_manager.core.relationships import RelationshipKind
from work_manager.core.work import StatusCategory
from work_manager.persistence.hierarchy import WORK_HIERARCHY
from work_manager.persistence.models import (
    RelationshipRow,
    StatusRow,
    WorkItemRow,
    WorkTypeRow,
)
from work_manager.persistence.planning import (
    deferral_conflict,
    has_planning_conflict,
    matches_window,
)
from work_manager.persistence.relationships import work_link_filters


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _optional_utc(value: datetime | None) -> datetime | None:
    return _utc(value) if value is not None else None


def _with_labels(statement: Select[WorkItemRow], scope: UUID) -> Select[WorkItemRow]:
    return statement.join(
        StatusRow,
        (StatusRow.workspace_id == scope) & (StatusRow.id == WorkItemRow.status_id),
    ).join(
        WorkTypeRow,
        (WorkTypeRow.workspace_id == scope) & (WorkTypeRow.id == WorkItemRow.type_id),
    )


def planning_samples(
    session: Session,
    statement: Select[WorkItemRow],
    scope: UUID,
    *,
    available_only: bool = False,
) -> Iterator[PlanningSample]:
    projection = _with_labels(statement, scope).with_only_columns(
        WorkItemRow.priority,
        StatusRow.category,
        WorkItemRow.planned_start_at,
        WorkItemRow.planned_end_at,
        WorkItemRow.due_at,
        WorkItemRow.estimated_minutes,
        WorkItemRow.actual_minutes,
        WorkItemRow.progress_percent,
        WorkTypeRow.key,
        has_planning_conflict(scope, available_only=available_only),
    )
    for (
        priority,
        category,
        start,
        end,
        due,
        estimate,
        actual,
        percent,
        kind,
        conflict,
    ) in session.execute(projection).yield_per(200):
        yield PlanningSample(
            Priority(priority),
            StatusCategory(category),
            _optional_utc(start),
            _optional_utc(end),
            _optional_utc(due),
            estimate,
            actual,
            percent,
            kind == "milestone",
            bool(conflict),
        )


def planning_conflicts(
    session: Session,
    scope: UUID,
    item_id: UUID,
    page: PageQuery,
    *,
    include_local: bool,
    edge_ids: tuple[UUID, ...] | None,
    available_only: bool = False,
) -> Page[PlanningConflict]:
    other = aliased(WorkItemRow)
    dependent_start = WorkItemRow.planned_start_at
    dependent_due = WorkItemRow.due_at
    planned_end = WorkItemRow.planned_end_at
    available_work = WORK_HIERARCHY.available_ids(scope) if available_only else None
    paths: list[Select[str, UUID, datetime | None, datetime | None, UUID, UUID]] = []
    for code, considered in (
        (
            PlanningConflictCode.PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_START,
            dependent_start,
        ),
        (
            PlanningConflictCode.PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_DUE,
            dependent_due,
        ),
    ):
        rows = (
            select(
                literal(code.value).label("code"),
                WorkItemRow.id.label("work_item_id"),
                other.planned_end_at.label("conflicting_at"),
                considered.label("compared_with"),
                other.id.label("prerequisite_id"),
                RelationshipRow.id.label("dependency_id"),
            )
            .select_from(RelationshipRow)
            .join(
                WorkItemRow,
                (RelationshipRow.source_id == WorkItemRow.id)
                & (WorkItemRow.workspace_id == scope),
            )
            .join(
                other,
                (RelationshipRow.target_id == other.id) & (other.workspace_id == scope),
            )
            .where(
                *work_link_filters(RelationshipRow, scope, available_work),
                RelationshipRow.kind == RelationshipKind.DEPENDS_ON.value,
                other.planned_end_at > considered,
            )
        )
        if edge_ids is not None:
            rows = rows.where(RelationshipRow.id.in_(edge_ids))
        else:
            rows = rows.where(RelationshipRow.source_id == item_id)
        paths.append(rows)

    if include_local:
        for code, proposed, condition in (
            (
                PlanningConflictCode.WORK_PLANNED_END_AFTER_DUE,
                planned_end,
                planned_end > dependent_due,
            ),
            (
                PlanningConflictCode.DEFERRAL_REVIEW_AFTER_DUE,
                WorkItemRow.deferral_review_at,
                deferral_conflict(),
            ),
        ):
            paths.append(
                select(
                    literal(code.value).label("code"),
                    WorkItemRow.id.label("work_item_id"),
                    proposed.label("conflicting_at"),
                    dependent_due.label("compared_with"),
                    literal(None, type_=Uuid()).label("prerequisite_id"),
                    literal(None, type_=Uuid()).label("dependency_id"),
                ).where(
                    WorkItemRow.workspace_id == scope,
                    WorkItemRow.id == item_id,
                    condition,
                )
            )
    findings = union_all(*paths).subquery()
    total = session.scalar(select(func.count()).select_from(findings)) or 0
    rows = session.execute(
        select(findings)
        .order_by(
            findings.c.work_item_id,
            findings.c.code,
            findings.c.prerequisite_id,
            findings.c.dependency_id,
        )
        .limit(page.limit)
        .offset(page.offset)
    )
    values = [
        PlanningConflict(
            code=PlanningConflictCode(code),
            work_item_id=identifier,
            conflicting_at=_utc(at),
            compared_with=_utc(compare),
            prerequisite_id=prerequisite,
            dependency_id=dependency,
        )
        for code, identifier, at, compare, prerequisite, dependency in rows
    ]
    return Page(values, total, page.limit, page.offset)


def _calendar_source(statement: Select[WorkItemRow], scope: UUID) -> CTE:
    return (
        _with_labels(statement, scope)
        .with_only_columns(
            WorkItemRow.id.label("identifier"),
            WorkItemRow.title,
            WorkItemRow.parent_id,
            StatusRow.category,
            WorkItemRow.priority,
            WorkTypeRow.key.label("type_key"),
            WorkItemRow.planned_start_at,
            WorkItemRow.planned_end_at,
            WorkItemRow.due_at,
            WorkItemRow.deferral_review_at,
            WorkItemRow.started_at,
            WorkItemRow.completed_at,
            WorkItemRow.cancelled_at,
            WorkItemRow.status_changed_at,
        )
        .cte()
    )


def _calendar_events(
    source: CTE,
    kinds: tuple[CalendarEventKind, ...],
    bounds: tuple[datetime, datetime] | None,
) -> list[Select[UUID, str, str, datetime | None, str, str]]:
    moments = {
        CalendarEventKind.PLANNED_START: source.c.planned_start_at,
        CalendarEventKind.PLANNED_END: source.c.planned_end_at,
        CalendarEventKind.DUE: source.c.due_at,
        CalendarEventKind.DEFERRAL_REVIEW: source.c.deferral_review_at,
        CalendarEventKind.STARTED: source.c.started_at,
        CalendarEventKind.COMPLETED: source.c.completed_at,
        CalendarEventKind.CANCELLED: source.c.cancelled_at,
        CalendarEventKind.STATUS_CHANGED: source.c.status_changed_at,
        CalendarEventKind.MILESTONE: func.coalesce(
            source.c.due_at,
            source.c.planned_end_at,
            source.c.planned_start_at,
        ),
    }
    events: list[Select[UUID, str, str, datetime | None, str, str]] = []
    for kind in kinds:
        time = cast(ColumnElement[datetime | None], moments[kind])
        query = select(
            source.c.identifier,
            source.c.title,
            literal(kind.value).label("kind"),
            time.label("at"),
            source.c.category,
            source.c.priority,
        ).where(time.is_not(None))
        if kind is CalendarEventKind.MILESTONE:
            query = query.where(source.c.type_key == "milestone")
        if bounds is not None:
            query = query.where(matches_window(time, *bounds))
        events.append(query)
    return events


def calendar_entries(
    session: Session,
    statement: Select[WorkItemRow],
    scope: UUID,
    page: PageQuery,
    kinds: tuple[CalendarEventKind, ...],
    bounds: tuple[datetime, datetime] | None,
    zone: ZoneInfo,
) -> Page[CalendarEntry]:
    source = _calendar_source(statement, scope)
    merged = union_all(*_calendar_events(source, kinds, bounds)).subquery()
    total = session.scalar(select(func.count()).select_from(merged)) or 0
    rows = session.execute(
        select(merged)
        .order_by(merged.c.at, merged.c.identifier, merged.c.kind)
        .limit(page.limit)
        .offset(page.offset)
    )
    values: list[CalendarEntry] = []
    for identifier, title, kind, time, category, priority in rows:
        at = _utc(time)
        values.append(
            CalendarEntry(
                identifier,
                title,
                CalendarEventKind(kind),
                at,
                StatusCategory(category),
                Priority(priority),
                at.astimezone(zone).date(),
            )
        )
    return Page(values, total, page.limit, page.offset)


def timeline_entries(
    session: Session,
    statement: Select[WorkItemRow],
    scope: UUID,
    page: PageQuery,
    kinds: tuple[CalendarEventKind, ...],
    bounds: tuple[datetime, datetime] | None,
    zone: ZoneInfo,
    *,
    include_undated: bool,
) -> Page[TimelineEntry]:
    source = _calendar_source(statement, scope)
    events = _calendar_events(source, kinds, bounds)
    if bounds is not None and {
        CalendarEventKind.PLANNED_START,
        CalendarEventKind.PLANNED_END,
    }.issubset(kinds):
        at = cast(
            ColumnElement[datetime | None],
            literal(bounds[0].replace(tzinfo=None), type_=DateTime()),
        ).label("at")
        events.append(
            select(
                source.c.identifier,
                source.c.title,
                literal("overlap").label("kind"),
                at,
                source.c.category,
                source.c.priority,
            ).where(
                source.c.planned_start_at < bounds[1],
                source.c.planned_end_at >= bounds[0],
            )
        )
    dated = union_all(*events).subquery()
    first = (
        select(dated.c.identifier, func.min(dated.c.at).label("at"))
        .group_by(dated.c.identifier)
        .subquery()
    )
    entries = select(
        source.c.identifier,
        source.c.title,
        source.c.parent_id,
        source.c.planned_start_at,
        source.c.planned_end_at,
        source.c.due_at,
        source.c.started_at,
        source.c.completed_at,
        source.c.cancelled_at,
        first.c.at,
    ).join(first, first.c.identifier == source.c.identifier, isouter=include_undated)
    total = session.scalar(select(func.count()).select_from(entries.subquery())) or 0
    rows = session.execute(
        entries.order_by(first.c.at.asc().nulls_last(), source.c.identifier)
        .limit(page.limit)
        .offset(page.offset)
    )
    result: list[TimelineEntry] = []
    for (
        identifier,
        title,
        parent,
        start,
        end,
        due,
        started,
        complete,
        cancel,
        match,
    ) in rows:
        result.append(
            TimelineEntry(
                identifier,
                title,
                _optional_utc(start),
                _optional_utc(end),
                _optional_utc(due),
                _optional_utc(started),
                _optional_utc(complete),
                _optional_utc(cancel),
                parent,
                _utc(match).astimezone(zone).date() if match is not None else None,
            )
        )
    return Page(result, total, page.limit, page.offset)
