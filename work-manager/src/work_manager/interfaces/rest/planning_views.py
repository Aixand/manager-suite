from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from fastapi import APIRouter
from pydantic import TypeAdapter
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.outputs import export_work_item_page, page_document
from work_manager.application.queries import Page
from work_manager.application.service import WorkManager
from work_manager.application.validation import WorkItemQueryInput
from work_manager.core.outcome_documents import structured_document
from work_manager.core.work import WorkItem
from work_manager.interfaces.planning import (
    OverduePlanningInput,
    PlanningConflictInput,
    PlanningDateRangeInput,
    PlanningDatesInput,
    PlanningSummaryInput,
    ProjectPlanningSummaryInput,
    UpcomingMilestonesInput,
    work_query_access,
)
from work_manager.interfaces.rest.boundary import ERROR_RESPONSES, HISTORY, Caller

router = APIRouter(
    prefix="/workspaces/{workspace_id}", tags=["Planning"], responses=ERROR_RESPONSES
)
_WORK = "/work-items/{work_item_id}"
_SUMMARY = TypeAdapter(schema.PlanningSummary)
_CONFLICTS = TypeAdapter(schema.PlanningConflictPage)


class _MilestoneWindow(TypedDict, total=False):
    window: timedelta


def _page(caller: Caller, query: WorkItemQueryInput) -> WorkItemQueryInput:
    return {**query, "limit": caller.page_size(query.get("limit"))}


@router.post(_WORK + "/planning/summary", operation_id="get_project_planning_summary")
def project_summary(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ProjectPlanningSummaryInput,
    caller: Caller,
) -> schema.PlanningSummary:
    query = command.get("query", {})
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        op.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=query.get("archive_state", "active") != "active",
            include_deleted=query.get("deletion_state", "active") != "active",
        )
        result = op.manager.get_project_planning_summary(
            workspace_id,
            work_item_id,
            query,
            scope=command.get("aggregation_scope", "leaf_descendants"),
            as_of=command.get("as_of"),
            due_soon_window=command.get("due_soon_window"),
            include_cancelled=command.get("include_cancelled", False),
        )
        return _SUMMARY.validate_python(structured_document(result))


@router.post(
    "/collections/{collection_id}/planning/summary",
    operation_id="get_collection_planning_summary",
)
def collection_summary(
    workspace_id: UUID,
    collection_id: UUID,
    command: PlanningSummaryInput,
    caller: Caller,
) -> schema.PlanningSummary:
    query = command.get("query", {})
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        op.manager.get_collection(
            workspace_id,
            collection_id,
            include_archived=query.get("archive_state", "active") != "active",
            include_deleted=query.get("deletion_state", "active") != "active",
        )
        result = op.manager.get_collection_planning_summary(
            workspace_id,
            collection_id,
            query,
            as_of=command.get("as_of"),
            due_soon_window=command.get("due_soon_window"),
            include_cancelled=command.get("include_cancelled", False),
        )
        return _SUMMARY.validate_python(structured_document(result))


@router.post(
    _WORK + "/planning/dependency-conflicts/query",
    operation_id="get_dependency_planning_conflicts",
)
def conflicts(
    workspace_id: UUID,
    work_item_id: UUID,
    command: PlanningConflictInput,
    caller: Caller,
) -> schema.PlanningConflictPage:
    requested = command.get("query", {})
    with caller.workspace(workspace_id, HISTORY) as op:
        result = op.manager.get_dependency_planning_conflicts(
            workspace_id,
            work_item_id,
            {**requested, "limit": caller.page_size(requested.get("limit"))},
            transitive=command.get("transitive", False),
            graph=command.get("graph"),
        )
        return _CONFLICTS.validate_python(
            {
                **page_document(result, structured_document),
                "truncated": result.truncated,
            }
        )


@router.post("/milestones/upcoming/query", operation_id="list_upcoming_milestones")
def milestones_upcoming(
    workspace_id: UUID,
    command: UpcomingMilestonesInput,
    caller: Caller,
) -> schema.WorkItemPage:
    query = _page(caller, command.get("query", {}))
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        window: _MilestoneWindow = (
            {"window": command["window"]} if "window" in command else {}
        )
        result = op.manager.list_upcoming_milestones(
            workspace_id,
            query,
            as_of=command.get("as_of"),
            **window,
        )
        return export_work_item_page(result)


@router.post("/planning/work/due-between/query", operation_id="list_work_due_between")
def due_between(
    workspace_id: UUID,
    command: PlanningDateRangeInput,
    caller: Caller,
) -> schema.WorkItemPage:
    query = _page(caller, command.get("query", {}))
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        return export_work_item_page(
            op.manager.list_work_due_between(
                workspace_id,
                command["start"],
                command["end"],
                query,
                timezone=command.get("timezone"),
            )
        )


class TemporalQueue(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        scope: UUID,
        query: WorkItemQueryInput,
        /,
        *,
        as_of: datetime | None,
    ) -> Page[WorkItem]: ...


class DueSoonQueue(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        scope: UUID,
        query: WorkItemQueryInput,
        /,
        *,
        as_of: datetime | None,
        due_soon_window: timedelta | None,
    ) -> Page[WorkItem]: ...


def _add_overdue(queue: str, name: str, read: TemporalQueue) -> None:
    def get(
        workspace_id: UUID, command: OverduePlanningInput, caller: Caller
    ) -> schema.WorkItemPage:
        query = _page(caller, command.get("query", {}))
        with caller.workspace(workspace_id, work_query_access(query)) as op:
            return export_work_item_page(
                read(op.manager, workspace_id, query, as_of=command.get("as_of"))
            )

    router.add_api_route(
        f"/planning/work/{queue}/query", get, methods=["POST"], operation_id=name
    )


def _add_due_soon(queue: str, name: str, read: DueSoonQueue) -> None:
    def get(
        workspace_id: UUID, command: PlanningDatesInput, caller: Caller
    ) -> schema.WorkItemPage:
        query = _page(caller, command.get("query", {}))
        with caller.workspace(workspace_id, work_query_access(query)) as op:
            return export_work_item_page(
                read(
                    op.manager,
                    workspace_id,
                    query,
                    as_of=command.get("as_of"),
                    due_soon_window=command.get("due_soon_window"),
                )
            )

    router.add_api_route(
        f"/planning/work/{queue}/query", get, methods=["POST"], operation_id=name
    )


def _add_work_queue(
    path: str,
    name: str,
    read: Callable[[WorkManager, UUID, WorkItemQueryInput], Page[WorkItem]],
) -> None:
    def get(
        workspace_id: UUID, command: WorkItemQueryInput, caller: Caller
    ) -> schema.WorkItemPage:
        with caller.workspace(workspace_id, work_query_access(command)) as op:
            return export_work_item_page(
                read(op.manager, workspace_id, _page(caller, command))
            )

    router.add_api_route(path, get, methods=["POST"], operation_id=name)


_add_overdue("overdue", "list_overdue_work", WorkManager.list_overdue_work)
_add_overdue(
    "deferred-overdue",
    "list_deferred_overdue_work",
    WorkManager.list_deferred_overdue_work,
)
_add_due_soon("due-soon", "list_due_soon_work", WorkManager.list_due_soon_work)
_add_due_soon(
    "deferred-due-soon",
    "list_deferred_work_due_soon",
    WorkManager.list_deferred_work_due_soon,
)
_add_work_queue("/milestones/query", "list_milestones", WorkManager.list_milestones)
_add_work_queue(
    "/planning/work/unplanned/query",
    "list_unplanned_work",
    WorkManager.list_unplanned_work,
)
_add_work_queue(
    "/planning/work/conflicts/query",
    "list_work_with_planning_conflicts",
    WorkManager.list_work_with_planning_conflicts,
)
_add_work_queue(
    "/planning/work/deferral-conflicts/query",
    "list_deferral_planning_conflicts",
    WorkManager.list_deferral_planning_conflicts,
)
