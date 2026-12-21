from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import TypeAdapter, ValidationError, with_config
from typing_extensions import TypedDict

from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.queries import work_query
from work_manager.application.planning.time import (
    date_bounds,
    evaluate_at,
    horizon_bounds,
    invalid_range,
    timezone_for,
    with_evaluation,
)
from work_manager.application.planning.validation import (
    STRICT,
    DateField,
    Horizon,
    PlanningDate,
    PlanningHistoryQuery,
)
from work_manager.application.ports import PlanningStore, Storage
from work_manager.application.queries import (
    Page,
    PageQuery,
    PlanningRange,
    SortDirection,
    SortField,
    TemporalEvaluation,
    WorkItemQuery,
)
from work_manager.application.relationships.coordination import CoordinationOperations
from work_manager.application.relationships.validation import ActionableProfile
from work_manager.application.validation import (
    EffortMinutes,
    Identifier,
    ProgressPercent,
    Text,
    Timestamp,
    Version,
    WorkItemQueryInput,
    validate,
)
from work_manager.application.work.mutations import category
from work_manager.core.planning import (
    CompletionTiming,
    EffortChange,
    Planning,
    PlanningDateField,
    Progress,
    ProgressChange,
    WorkTemporalState,
)
from work_manager.core.shared import ActivityEvent, ActivityType
from work_manager.core.work import Disposition, StatusCategory, WorkItem

_ID = TypeAdapter(Identifier)
_FLAG = TypeAdapter(bool)
_QUERY = TypeAdapter(WorkItemQueryInput)
_HISTORY = TypeAdapter(PlanningHistoryQuery)
_HORIZON = TypeAdapter(Horizon)
_DATE_FIELD = TypeAdapter(DateField)
_UPCOMING_WINDOW = timedelta(days=30)


@with_config(STRICT)
class _EffortDiff(TypedDict):
    before: EffortMinutes | None
    after: EffortMinutes | None


@with_config(STRICT)
class _ProgressSnapshot(TypedDict):
    percent: ProgressPercent
    reported_at: Timestamp
    reported_by: Identifier
    note: Text | None


@with_config(STRICT)
class _ProgressDiff(TypedDict):
    before: _ProgressSnapshot | None
    after: _ProgressSnapshot | None


@with_config(STRICT)
class _DeadlineSnapshot(TypedDict):
    before: None
    after: Timestamp | None


_EFFORT_DIFF = TypeAdapter(_EffortDiff)
_PROGRESS_DIFF = TypeAdapter(_ProgressDiff)
_PROGRESS_VERSION = TypeAdapter(Version)
_DEADLINE_SNAPSHOT = TypeAdapter(_DeadlineSnapshot)


def _activity_error(event: ActivityEvent) -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.PERSISTENCE_ERROR,
        "Invalid planning history record",
        {"event_id": str(event.id)},
    )


def _activity_version(event: ActivityEvent) -> int:
    change = event.changes.get("version")
    return _PROGRESS_VERSION.validate_python(
        change.get("after") if isinstance(change, dict) else None
    )


def _effort_change(event: ActivityEvent, field: str) -> EffortChange:
    try:
        value = _EFFORT_DIFF.validate_python(event.changes[field])
        version = _activity_version(event)
    except (KeyError, ValidationError) as error:
        raise _activity_error(event) from error
    return EffortChange(
        value["before"],
        value["after"],
        event.actor_id,
        event.occurred_at,
        event.reason,
        version,
    )


def _progress_change(event: ActivityEvent) -> ProgressChange:
    try:
        value = _PROGRESS_DIFF.validate_python(event.changes["progress"])
        version = _activity_version(event)
    except (KeyError, ValidationError) as error:
        raise _activity_error(event) from error
    before, after = value["before"], value["after"]
    return ProgressChange(
        Progress(**before) if before is not None else None,
        Progress(**after) if after is not None else None,
        event.actor_id,
        event.occurred_at,
        event.reason,
        version,
    )


def temporal_state(
    repo: PlanningStore,
    item: WorkItem,
    status: StatusCategory,
    evaluation: TemporalEvaluation,
) -> WorkTemporalState:
    at, end = evaluation.as_of, evaluation.due_soon_until
    planning = item.planning or Planning()
    due, start, finish = (
        planning.due_at,
        planning.planned_start_at,
        planning.planned_end_at,
    )
    events = repo.list_planning_activity(
        item.workspace_id,
        item.id,
        PageQuery(limit=1),
        event=ActivityType.WORK_ITEM_COMPLETED,
        latest_first=True,
    )
    timing: CompletionTiming | None = None
    if events.items:
        event = events.items[0]
        snapshot = event.changes.get("deadline_at_completion")
        try:
            snapshot_due = (
                _DEADLINE_SNAPSHOT.validate_python(snapshot)["after"]
                if snapshot is not None
                else None
            )
        except ValidationError as error:
            raise _activity_error(event) from error
        timing = CompletionTiming(event.occurred_at, snapshot_due)
    elif status is StatusCategory.COMPLETED and item.completed_at is not None:
        timing = CompletionTiming(item.completed_at, None)
    known_never_started = item.started_at is None and (
        status is StatusCategory.PENDING
        or item.completed_at is not None
        or item.cancelled_at is not None
    )
    return WorkTemporalState(
        as_of=at,
        due_soon_until=end,
        overdue=not status.terminal and due is not None and due < at,
        due_soon=not status.terminal and due is not None and at <= due < end,
        planned_start_reached=start is not None and start <= at,
        planned_start_missed=start is not None and start < at and known_never_started,
        planned_end_missed=not status.terminal and finish is not None and finish < at,
        planned_end_after_due=finish is not None and due is not None and finish > due,
        completed_late=timing.late
        if timing is not None and status is StatusCategory.COMPLETED
        else None,
        completed_late_against_current_due=(
            item.completed_at > due
            if status is StatusCategory.COMPLETED
            and item.completed_at is not None
            and due is not None
            else None
        ),
        last_completion=timing,
    )


def _item_query(query: WorkItemQueryInput | None) -> WorkItemQueryInput:
    return validate(_QUERY, {} if query is None else query)


def milestone_query(query: WorkItemQueryInput | None) -> WorkItemQuery:
    data = _item_query(query)
    if data.get("type_key") not in {None, "milestone"}:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "The type filter conflicts with the milestone query",
        )
    return work_query({**data, "type_key": "milestone"})


def _priority_query(query: WorkItemQueryInput | None) -> WorkItemQueryInput:
    data = _item_query(query)
    if data.get("sort") not in {None, "priority"}:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "The sort conflicts with the priority query"
        )
    return {**data, "sort": "priority"}


@dataclass(slots=True)
class PlanningQueries:
    _storage: Storage
    _coordination: CoordinationOperations

    def list_effort_estimate_history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: PlanningHistoryQuery | None = None,
    ) -> Page[EffortChange]:
        return self._effort_history(
            workspace_id, work_item_id, query, "estimated_minutes"
        )

    def get_initial_effort_estimate(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> int | None:
        history = self.list_effort_estimate_history(
            workspace_id, work_item_id, {"limit": 1}
        )
        return history.items[0].after if history.items else None

    def list_actual_effort_history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: PlanningHistoryQuery | None = None,
    ) -> Page[EffortChange]:
        return self._effort_history(workspace_id, work_item_id, query, "actual_minutes")

    def _effort_history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: PlanningHistoryQuery | None,
        field: str,
    ) -> Page[EffortChange]:
        events = self._planning_history(workspace_id, work_item_id, query, field)
        return Page(
            [_effort_change(event, field) for event in events.items],
            events.total,
            events.limit,
            events.offset,
        )

    def list_work_progress_history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: PlanningHistoryQuery | None = None,
    ) -> Page[ProgressChange]:
        events = self._planning_history(workspace_id, work_item_id, query, "progress")
        return Page(
            [_progress_change(event) for event in events.items],
            events.total,
            events.limit,
            events.offset,
        )

    def _planning_history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: PlanningHistoryQuery | None,
        field: str,
    ) -> Page[ActivityEvent]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        data = validate(_HISTORY, {} if query is None else query)
        page = PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0))
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.list_planning_activity(
                scope,
                identifier,
                page,
                field=field,
                latest_first=data.get("latest_first", False),
            )

    def get_work_temporal_state(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> WorkTemporalState:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        evaluation = evaluate_at(as_of, due_soon_window)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            return temporal_state(repo, item, category(repo, item), evaluation)

    def list_work_by_priority(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_planning_items(
            workspace_id, work_query(_priority_query(query))
        )

    def get_prioritized_actionable_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        profile: ActionableProfile = "default",
        as_of: datetime | None = None,
        require_planned_start: bool | None = None,
    ) -> Page[WorkItem]:
        data = _priority_query(query)
        if as_of is not None:
            data["as_of"] = as_of
        if require_planned_start is not None and validate(_FLAG, require_planned_start):
            data["planned_start_eligible"] = True
        return self._coordination.list_actionable_work(
            workspace_id, data, profile=profile
        )

    def list_milestones(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_planning_items(workspace_id, milestone_query(query))

    def list_upcoming_milestones(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        window: timedelta = _UPCOMING_WINDOW,
    ) -> Page[WorkItem]:
        page, at = with_evaluation(milestone_query(query), as_of, None)
        evaluation = evaluate_at(at.as_of, window)
        return self._list_planning_items(
            workspace_id,
            replace(
                page,
                include_terminal=False,
                sort=page.sort
                if query and "sort" in query
                else SortField.MILESTONE_DATE,
                direction=page.direction
                if query and ("sort" in query or "direction" in query)
                else SortDirection.ASC,
                planning=replace(
                    page.planning,
                    milestone_window=(evaluation.as_of, evaluation.due_soon_until),
                ),
            ),
        )

    def list_overdue_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
    ) -> Page[WorkItem]:
        return self._list_temporal(workspace_id, query, as_of, None, soon=False)

    def list_due_soon_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> Page[WorkItem]:
        return self._list_temporal(
            workspace_id, query, as_of, due_soon_window, soon=True
        )

    def list_deferred_overdue_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
    ) -> Page[WorkItem]:
        return self._list_temporal(
            workspace_id, query, as_of, None, soon=False, deferred=True
        )

    def list_deferred_work_due_soon(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> Page[WorkItem]:
        return self._list_temporal(
            workspace_id, query, as_of, due_soon_window, soon=True, deferred=True
        )

    def _list_temporal(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None,
        as_of: datetime | None,
        window: timedelta | None,
        *,
        soon: bool,
        deferred: bool = False,
    ) -> Page[WorkItem]:
        data = _item_query(query)
        field = "due_soon" if soon else "overdue"
        if data.get(field) is False or (
            deferred and data.get("disposition") not in {None, "deferred"}
        ):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "The filters conflict with the temporal query",
            )
        if soon:
            data["due_soon"] = True
        else:
            data["overdue"] = True
        if deferred:
            data["disposition"] = "deferred"
        if as_of is not None:
            data["as_of"] = as_of
        if window is not None:
            data["due_soon_window"] = window
        return self._list_planning_items(workspace_id, work_query(data))

    def list_unplanned_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        page = work_query(query)
        return self._list_planning_items(
            workspace_id, replace(page, planning=replace(page.planning, unplanned=True))
        )

    def list_work_due_between(
        self,
        workspace_id: UUID,
        start: PlanningDate,
        end: PlanningDate,
        query: WorkItemQueryInput | None = None,
        *,
        timezone: str | None = None,
    ) -> Page[WorkItem]:
        lower, upper = date_bounds(
            start, end, timezone_for(timezone) if timezone is not None else None
        )
        data = _item_query(query)
        if "sort" not in data:
            data["sort"] = "due_at"
            data.setdefault("direction", "asc")
        page = work_query(data)
        interval = PlanningRange(PlanningDateField.DUE, lower, upper)
        return self._list_planning_items(
            workspace_id,
            replace(page, planning=replace(page.planning, interval=interval)),
        )

    def list_work_in_planning_horizon(
        self,
        workspace_id: UUID,
        horizon: Horizon,
        timezone: str,
        as_of: datetime | None = None,
        query: WorkItemQueryInput | None = None,
        *,
        start: PlanningDate | None = None,
        end: PlanningDate | None = None,
        date_field: DateField = "due",
    ) -> Page[WorkItem]:
        chosen = validate(_HORIZON, horizon)
        zone = timezone_for(timezone)
        page, evaluation = with_evaluation(work_query(query), as_of, None)
        lower, upper = horizon_bounds(chosen, zone, evaluation.as_of, start, end)
        if lower >= upper:
            raise invalid_range()
        interval = PlanningRange(
            PlanningDateField(validate(_DATE_FIELD, date_field)), lower, upper
        )
        return self._list_planning_items(
            workspace_id,
            replace(page, planning=replace(page.planning, interval=interval)),
        )

    def list_work_with_planning_conflicts(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        page = work_query(query)
        if page.planning.planning_conflict is False:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "The filter conflicts with the planning-conflict query",
            )
        return self._list_planning_items(
            workspace_id,
            replace(page, planning=replace(page.planning, planning_conflict=True)),
        )

    def list_deferral_planning_conflicts(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        page = work_query(query)
        if (
            page.disposition not in {None, Disposition.DEFERRED}
            or page.planning.planning_conflict is False
        ):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "The filters conflict with the deferral-conflict query",
            )
        return self._list_planning_items(
            workspace_id,
            replace(
                page,
                disposition=Disposition.DEFERRED,
                planning=replace(page.planning, deferral_conflict=True),
            ),
        )

    def _list_planning_items(
        self, workspace_id: UUID, page: WorkItemQuery
    ) -> Page[WorkItem]:
        scope = validate(_ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_work_items(scope, page)
