from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.discovery.outputs import (
    export_query_aggregation,
    export_query_page,
)
from work_manager.application.discovery.saved_views import (
    CreateSavedView,
    SavedView,
    SavedViewPatch,
)
from work_manager.application.discovery.validation import (
    QueryExecutionInput,
    QuerySpecInput,
    query_document,
)
from work_manager.application.outputs import page_document
from work_manager.application.productivity_outputs import (
    export_saved_view,
    export_saved_view_context,
)
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext
from work_manager.interfaces.discovery import query_access
from work_manager.interfaces.execution import AuthorizedApplication
from work_manager.interfaces.productivity import (
    DuplicateSavedView,
    SavedViewAggregation,
    SavedViewValidation,
)
from work_manager.interfaces.requests import OffsetPage, PatchInput, VersionInput
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    HISTORY,
    READ,
    VERSION_HEADER,
    WRITE,
    Caller,
    expected_version,
    set_etag,
)

router = APIRouter(
    prefix="/workspaces/{workspace_id}/saved-views",
    tags=["Saved views"],
    responses=ERROR_RESPONSES,
)
_VIEW = "/{view_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_PAGE = TypeAdapter(OffsetPage[schema.SavedView])
_QUERY = TypeAdapter(QuerySpecInput)


class ViewStateChange(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        workspace: UUID,
        view: UUID,
        version: int,
        /,
        *,
        context: CallerContext,
    ) -> SavedView: ...


def _authorize_filter(op: AuthorizedApplication, filter: QuerySpecInput) -> None:
    if Capability.HISTORY_READ in query_access(filter):
        op.require(Capability.HISTORY_READ)


def _authorize_stored_filter(
    op: AuthorizedApplication, workspace: UUID, view: UUID
) -> None:
    _authorize_filter(
        op, _QUERY.validate_python(op.manager.get_saved_view(workspace, view).filter)
    )


@router.post("/validate", operation_id="validate_saved_view")
def validate_saved_view(
    workspace_id: UUID, command: SavedViewValidation, caller: Caller
) -> QuerySpecInput:
    query = command["filter"]
    with caller.workspace(workspace_id, query_access(query)) as op:
        validated = op.manager.validate_saved_view(query, command.get("presentation"))
        return _QUERY.validate_python(query_document(validated))


@router.get("", operation_id="list_saved_views")
def list_saved_views(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    include_archived: bool = False,
) -> OffsetPage[schema.SavedView]:
    with caller.workspace(workspace_id, HISTORY if include_archived else READ) as op:
        page = op.manager.list_saved_views(
            workspace_id,
            {
                "limit": caller.page_size(limit),
                "offset": offset,
                "include_archived": include_archived,
            },
        )
        return _PAGE.validate_python(page_document(page, export_saved_view))


@router.post("", operation_id="create_saved_view", status_code=201)
def create_saved_view(
    workspace_id: UUID,
    command: CreateSavedView,
    caller: Caller,
    response: Response,
) -> schema.SavedView:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        _authorize_filter(op, command["filter"])
        result = op.manager.create_saved_view(workspace_id, command, context=op.context)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/saved-views/{result.id}"
    )
    set_etag(response, result.version)
    return export_saved_view(result)


@router.get(_VIEW, operation_id="get_saved_view")
def get_saved_view(
    workspace_id: UUID,
    view_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
) -> schema.SavedView:
    with caller.workspace(workspace_id, HISTORY if include_archived else READ) as op:
        result = op.manager.get_saved_view(
            workspace_id, view_id, include_archived=include_archived
        )
    set_etag(response, result.version)
    return export_saved_view(result)


@router.patch(_VIEW, operation_id="update_saved_view")
def update_saved_view(
    workspace_id: UUID,
    view_id: UUID,
    command: PatchInput[SavedViewPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.SavedView:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        if "filter" in command.patch:
            _authorize_filter(op, command.patch["filter"])
        else:
            _authorize_stored_filter(op, workspace_id, view_id)
        result = op.manager.update_saved_view(
            workspace_id,
            view_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            context=op.context,
        )
    set_etag(response, result.version)
    return export_saved_view(result)


@router.post(
    _VIEW + "/actions/duplicate", operation_id="duplicate_saved_view", status_code=201
)
def duplicate(
    workspace_id: UUID,
    view_id: UUID,
    command: DuplicateSavedView,
    caller: Caller,
    response: Response,
) -> schema.SavedView:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        _authorize_stored_filter(op, workspace_id, view_id)
        result = op.manager.duplicate_saved_view(
            workspace_id, view_id, name=command.get("name"), context=op.context
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/saved-views/{result.id}"
    )
    set_etag(response, result.version)
    return export_saved_view(result)


def _availability(action: str, method: ViewStateChange) -> None:
    def change(
        workspace_id: UUID,
        view_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.SavedView:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            current = op.manager.get_saved_view(
                workspace_id, view_id, include_archived=True
            )
            _authorize_filter(op, _QUERY.validate_python(current.filter))
            result = method(
                op.manager, workspace_id, view_id, version, context=op.context
            )
        set_etag(response, result.version)
        return export_saved_view(result)

    router.add_api_route(
        _VIEW + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_saved_view",
    )


_availability("archive", WorkManager.archive_saved_view)
_availability("restore", WorkManager.restore_saved_view)


@router.post(_VIEW + "/query", operation_id="execute_saved_view")
def execute_saved_view(
    workspace_id: UUID,
    view_id: UUID,
    command: QueryExecutionInput,
    caller: Caller,
) -> schema.QueryPage:
    """Authorize the stored filter in the same snapshot used to execute it."""
    with caller.workspace(workspace_id, READ) as op:
        _authorize_stored_filter(op, workspace_id, view_id)
        return export_query_page(
            op.manager.execute_saved_view(
                workspace_id,
                view_id,
                page_size=caller.page_size(command.get("page_size")),
                cursor=command.get("cursor"),
                as_of=command.get("as_of"),
                context=op.context,
            )
        )


@router.post(_VIEW + "/aggregate", operation_id="aggregate_saved_view")
def aggregate_saved_view(
    workspace_id: UUID,
    view_id: UUID,
    command: SavedViewAggregation,
    caller: Caller,
) -> schema.QueryAggregation:
    with caller.workspace(workspace_id, READ) as op:
        _authorize_stored_filter(op, workspace_id, view_id)
        return export_query_aggregation(
            op.manager.aggregate_saved_view(
                workspace_id,
                view_id,
                group_by=command.get("group_by"),
                metrics=command.get("metrics"),
                as_of=command.get("as_of"),
                context=op.context,
            )
        )


@router.get(_VIEW + "/context", operation_id="get_saved_view_context")
def view_context(
    workspace_id: UUID,
    view_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    include_archived: bool = False,
) -> schema.SavedViewContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_saved_view_context(
            op.manager.get_saved_view_context(
                workspace_id,
                view_id,
                limit=caller.page_size(limit, default=20),
                include_archived=include_archived,
            )
        )
