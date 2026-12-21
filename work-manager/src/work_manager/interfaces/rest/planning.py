from collections.abc import Callable
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.outputs import export_work_item, page_document
from work_manager.application.planning.validation import (
    CalendarCommand,
    CalendarQuery,
    CreateMilestone,
    PlanningContextQuery,
    PlanningHorizonQuery,
    PlanningPatch,
)
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    CallerContext,
    Timestamp,
    WorkItemQueryInput,
)
from work_manager.core.documents import planning_document, progress_document
from work_manager.core.outcome_documents import structured_document
from work_manager.core.work import WorkItem
from work_manager.interfaces.execution import ensure_command_scope
from work_manager.interfaces.planning import (
    ActualEffortInput,
    AddEffortInput,
    ChangeDueDate,
    ChangeEstimate,
    ChangePlanningWindow,
    ChangePriority,
    CorrectProgressInput,
    PlanningBatch,
    PlanningContextInput,
    PlanningSummaryInput,
    ReportProgressInput,
    export_planning_context,
    work_query_access,
)
from work_manager.interfaces.requests import OffsetPage, PatchInput, VersionInput
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    HISTORY,
    IDEMPOTENCY_HEADER,
    READ,
    VERSION_HEADER,
    WRITE,
    Caller,
    expected_version,
    set_etag,
)

router = APIRouter(
    prefix="/workspaces/{workspace_id}", tags=["Planning"], responses=ERROR_RESPONSES
)
_WORK = "/work-items/{work_item_id}"
_PLAN = _WORK + "/planning"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_PLANNING = TypeAdapter(schema.Planning)
_PROGRESS = TypeAdapter(schema.Progress)
_TEMPORAL = TypeAdapter(schema.WorkTemporalState)
_SUMMARY = TypeAdapter(schema.PlanningSummary)
_WORK_ITEMS = TypeAdapter(schema.WorkItemPage)
_EFFORT_HISTORY = TypeAdapter(OffsetPage[schema.EffortChange])
_PROGRESS_HISTORY = TypeAdapter(OffsetPage[schema.ProgressChange])
_CALENDAR = TypeAdapter(schema.CalendarPage)
_TIMELINE = TypeAdapter(schema.TimelinePage)
_CONTEXT = TypeAdapter(schema.PlanningContext)


class EffortChange(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        workspace: UUID,
        work: UUID,
        minutes: int | None,
        version: int,
        caller: CallerContext,
        /,
        *,
        reason: str | None,
    ) -> WorkItem: ...


@router.post("/planning/batch", operation_id="execute_planning_batch")
def planning_batch(
    workspace_id: UUID,
    command: Annotated[PlanningBatch, Body(discriminator="action")],
    caller: Caller,
) -> schema.BulkResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        if command["action"] == "update":
            result = op.manager.bulk_update_work_planning(
                workspace_id, command["commands"], op.context
            )
        elif command["action"] == "set_priority":
            result = op.manager.bulk_set_work_priority(
                workspace_id, command["commands"], op.context
            )
        elif command["action"] == "set_due_date":
            result = op.manager.bulk_set_due_dates(
                workspace_id, command["commands"], op.context
            )
        elif command["action"] == "set_effort_estimate":
            result = op.manager.bulk_set_effort_estimates(
                workspace_id, command["commands"], op.context
            )
        else:
            result = op.manager.bulk_report_progress(
                workspace_id, command["commands"], op.context
            )
        return {"items": [export_work_item(item) for item in result.items]}


@router.get(_PLAN, operation_id="get_work_planning")
def get_planning(
    workspace_id: UUID, work_item_id: UUID, caller: Caller
) -> schema.Planning | None:
    with caller.workspace(workspace_id, READ) as op:
        item = op.manager.get_work_item(workspace_id, work_item_id)
        return (
            _PLANNING.validate_python(planning_document(item.planning))
            if item.planning is not None
            else None
        )


@router.get(_WORK + "/progress", operation_id="get_work_progress")
def get_progress(
    workspace_id: UUID, work_item_id: UUID, caller: Caller
) -> schema.Progress | None:
    with caller.workspace(workspace_id, READ) as op:
        item = op.manager.get_work_item(workspace_id, work_item_id)
        return (
            _PROGRESS.validate_python(progress_document(item.progress))
            if item.progress is not None
            else None
        )


@router.patch(_PLAN, operation_id="update_work_planning")
def update_planning(
    workspace_id: UUID,
    work_item_id: UUID,
    command: PatchInput[PlanningPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.update_work_planning(
            workspace_id,
            work_item_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_PLAN + "/actions/set-priority", operation_id="set_work_priority")
def set_priority(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangePriority,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        item = op.manager.set_work_priority(
            workspace_id,
            work_item_id,
            command.priority,
            expected_version(request, if_match, command.expected_version),
            op.context,
            reason=command.reason,
        )
    set_etag(response, item.version)
    return export_work_item(item)


@router.post(_PLAN + "/actions/set-window", operation_id="set_work_planning_window")
def set_window(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangePlanningWindow,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    """Replace both window boundaries. Omitted or null boundaries are cleared."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        item = op.manager.set_work_planning_window(
            workspace_id,
            work_item_id,
            expected_version(request, if_match, command.expected_version),
            op.context,
            planned_start_at=command.planned_start_at,
            planned_end_at=command.planned_end_at,
            timezone=command.timezone,
            reason=command.reason,
        )
    set_etag(response, item.version)
    return export_work_item(item)


@router.post(_PLAN + "/actions/set-due-date", operation_id="set_work_due_date")
def set_due_date(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangeDueDate,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        item = op.manager.set_work_due_date(
            workspace_id,
            work_item_id,
            command.due_at,
            expected_version(request, if_match, command.expected_version),
            op.context,
            timezone=command.timezone,
            reason=command.reason,
        )
    set_etag(response, item.version)
    return export_work_item(item)


@router.post(
    _PLAN + "/actions/set-effort-estimate", operation_id="set_work_effort_estimate"
)
def set_effort_estimate(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangeEstimate,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        item = op.manager.set_work_effort_estimate(
            workspace_id,
            work_item_id,
            command.estimated_minutes,
            expected_version(request, if_match, command.expected_version),
            op.context,
            reason=command.reason,
        )
    set_etag(response, item.version)
    return export_work_item(item)


def _clear_action(
    path: str,
    operation_id: str,
    method: Callable[[WorkManager, UUID, UUID, int, CallerContext], WorkItem],
) -> None:
    def clear(
        workspace_id: UUID,
        work_item_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.WorkItem:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = method(op.manager, workspace_id, work_item_id, version, op.context)
        set_etag(response, result.version)
        return export_work_item(result)

    router.add_api_route(
        _WORK + path, clear, methods=["POST"], operation_id=operation_id
    )


_clear_action(
    "/planning/actions/clear", "clear_work_planning", WorkManager.clear_work_planning
)
_clear_action(
    "/progress/actions/clear", "clear_work_progress", WorkManager.clear_work_progress
)


@router.post(_WORK + "/progress/actions/report", operation_id="report_work_progress")
def report_progress(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ReportProgressInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.report_work_progress(
            workspace_id,
            work_item_id,
            command.percent,
            expected_version(request, if_match, command.expected_version),
            op.context,
            note=command.note,
            reason=command.reason,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_WORK + "/progress/actions/correct", operation_id="correct_work_progress")
def correct_progress(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CorrectProgressInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.correct_work_progress(
            workspace_id,
            work_item_id,
            command.percent,
            expected_version(request, if_match, command.expected_version),
            op.context,
            note=command.note,
            reason=command.reason,
        )
    set_etag(response, result.version)
    return export_work_item(result)


def _effort_action(action: str, method: EffortChange) -> None:
    def change(
        workspace_id: UUID,
        work_item_id: UUID,
        command: ActualEffortInput,
        caller: Caller,
        request: Request,
        response: Response,
        if_match: VERSION_HEADER = None,
    ) -> schema.WorkItem:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(request, if_match, command.expected_version)
            result = method(
                op.manager,
                workspace_id,
                work_item_id,
                command.minutes,
                version,
                op.context,
                reason=command.reason,
            )
        set_etag(response, result.version)
        return export_work_item(result)

    router.add_api_route(
        _WORK + f"/effort/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_actual_effort",
    )


_effort_action("set", WorkManager.set_actual_effort)
_effort_action("correct", WorkManager.correct_actual_effort)


@router.post(_WORK + "/effort/actions/add", operation_id="add_actual_effort")
def add_effort(
    workspace_id: UUID,
    work_item_id: UUID,
    command: AddEffortInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.add_actual_effort(
            workspace_id,
            work_item_id,
            command.minutes,
            expected_version(request, if_match, command.expected_version),
            op.context,
            reason=command.reason,
            idempotency_key=op.idempotency_key(key),
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post("/milestones", operation_id="create_milestone", status_code=201)
def create_milestone(
    workspace_id: UUID,
    command: CreateMilestone,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.create_milestone(
            command, op.context, idempotency_key=op.idempotency_key(key)
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.id}"
    )
    set_etag(response, result.version)
    return export_work_item(result)


@router.get(_PLAN + "/temporal-state", operation_id="get_work_temporal_state")
def temporal(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    as_of: Timestamp | None = None,
) -> schema.WorkTemporalState:
    with caller.workspace(workspace_id, READ) as op:
        op.manager.get_work_item(workspace_id, work_item_id)
        value = op.manager.get_work_temporal_state(workspace_id, work_item_id, as_of)
        return _TEMPORAL.validate_python(structured_document(value))


@router.post(_PLAN + "/context", operation_id="get_planning_context")
def context(
    workspace_id: UUID,
    work_item_id: UUID,
    command: PlanningContextInput,
    caller: Caller,
) -> schema.PlanningContext:
    return _planning_context(
        workspace_id, work_item_id, command, caller, milestone=False
    )


@router.post(
    "/milestones/{work_item_id}/planning/context", operation_id="get_milestone_context"
)
def milestone_context(
    workspace_id: UUID,
    work_item_id: UUID,
    command: PlanningContextInput,
    caller: Caller,
) -> schema.PlanningContext:
    return _planning_context(
        workspace_id, work_item_id, command, caller, milestone=True
    )


def _planning_context(
    workspace_id: UUID,
    work_item_id: UUID,
    command: PlanningContextInput,
    caller: Caller,
    *,
    milestone: bool,
) -> schema.PlanningContext:
    query: PlanningContextQuery = {
        "limit": caller.page_size(command.get("limit"), default=20),
        "offset": command.get("offset", 0),
        "include_archived": command.get("include_archived", False),
        "include_deleted": command.get("include_deleted", False),
        "aggregation_scope": command.get("aggregation_scope", "leaf_descendants"),
        "max_depth": command.get("max_depth", 20),
        "include_cancelled": command.get("include_cancelled", False),
    }
    access = HISTORY if query["include_archived"] or query["include_deleted"] else READ
    with caller.workspace(workspace_id, access) as op:
        read = (
            op.manager.get_milestone_context
            if milestone
            else op.manager.get_planning_context
        )
        result = export_planning_context(
            read(
                workspace_id,
                work_item_id,
                query,
                as_of=command.get("as_of"),
                due_soon_window=command.get("due_soon_window"),
            )
        )
        maximum = caller.settings.maximum_context_bytes
        if len(_CONTEXT.dump_json(result)) > maximum:
            raise WorkManagerError(
                ErrorCode.CONTEXT_BUDGET_EXCEEDED,
                "Planning context exceeds the configured byte budget",
                {"limit": maximum},
            )
        return result


@router.post("/planning/summary", operation_id="get_workspace_planning_summary")
def planning_summary(
    workspace_id: UUID, command: PlanningSummaryInput, caller: Caller
) -> schema.PlanningSummary:
    query = command.get("query", {})
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        value = op.manager.get_workspace_planning_summary(
            workspace_id,
            query,
            as_of=command.get("as_of"),
            due_soon_window=command.get("due_soon_window"),
            include_cancelled=command.get("include_cancelled", False),
        )
        return _SUMMARY.validate_python(structured_document(value))


@router.post("/planning/horizon", operation_id="list_work_in_planning_horizon")
def horizon(
    workspace_id: UUID, command: PlanningHorizonQuery, caller: Caller
) -> schema.WorkItemPage:
    query: WorkItemQueryInput = {**command.get("query", {})}
    query["limit"] = caller.page_size(query.get("limit"))
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        page = op.manager.list_work_in_planning_horizon(
            workspace_id,
            command["horizon"],
            command["timezone"],
            as_of=command.get("as_of"),
            query=query,
            start=command.get("start"),
            end=command.get("end"),
            date_field=command.get("date_field", "due"),
        )
        return _WORK_ITEMS.validate_python(page_document(page, export_work_item))


@router.get(_WORK + "/effort/history", operation_id="list_actual_effort_history")
def effort_history(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> OffsetPage[schema.EffortChange]:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_actual_effort_history(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _EFFORT_HISTORY.validate_python(page_document(page, structured_document))


@router.get(_WORK + "/estimates/history", operation_id="list_effort_estimate_history")
def estimate_history(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> OffsetPage[schema.EffortChange]:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_effort_estimate_history(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _EFFORT_HISTORY.validate_python(page_document(page, structured_document))


@router.get(_WORK + "/progress/history", operation_id="list_work_progress_history")
def progress_history(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> OffsetPage[schema.ProgressChange]:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_work_progress_history(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _PROGRESS_HISTORY.validate_python(
            page_document(page, structured_document)
        )


def _calendar_query(command: CalendarCommand, caller: Caller) -> CalendarQuery:
    events: CalendarQuery = {
        "limit": caller.page_size(command.get("limit")),
        "offset": command.get("offset", 0),
        "include_actual": command.get("include_actual", False),
    }
    if "event_kinds" in command:
        events["event_kinds"] = command["event_kinds"]
    return events


@router.post("/planning/calendar", operation_id="get_work_calendar")
def calendar(
    workspace_id: UUID, command: CalendarCommand, caller: Caller
) -> schema.CalendarPage:
    query = command.get("query", {})
    events = _calendar_query(command, caller)
    access = HISTORY if events.get("include_actual") else work_query_access(query)
    with caller.workspace(workspace_id, access) as op:
        page = op.manager.get_work_calendar(
            workspace_id,
            command.get("start"),
            command.get("end"),
            query,
            timezone=command.get("timezone"),
            events=events,
        )
        return _CALENDAR.validate_python(page_document(page, structured_document))


@router.post("/planning/timeline", operation_id="get_work_timeline")
def timeline(
    workspace_id: UUID, command: CalendarCommand, caller: Caller
) -> schema.TimelinePage:
    query = command.get("query", {})
    events = _calendar_query(command, caller)
    access = HISTORY if events.get("include_actual") else work_query_access(query)
    with caller.workspace(workspace_id, access) as op:
        page = op.manager.get_work_timeline(
            workspace_id,
            command.get("start"),
            command.get("end"),
            query,
            timezone=command.get("timezone"),
            events=events,
        )
        return _TIMELINE.validate_python(page_document(page, structured_document))
