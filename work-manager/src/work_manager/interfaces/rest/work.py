from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.validation import QuickCapture
from work_manager.application.outputs import (
    export_work_item,
    export_workspace,
    page_document,
)
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    CallerContext,
    CreateWorkItem,
    CreateWorkspace,
    VisibilityInput,
    WorkItemPatch,
    WorkItemQueryInput,
    WorkspacePatch,
)
from work_manager.core.shared import Workspace, WorkspaceDefaults
from work_manager.core.work import WorkItem
from work_manager.interfaces.requests import (
    MoveInput,
    PatchInput,
    ReopenInput,
    SetWorkspaceSystemActor,
    TransitionInput,
    VersionInput,
    WorkspacePage,
)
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

router = APIRouter(prefix="/workspaces", responses=ERROR_RESPONSES)
_SCOPE = "/{workspace_id}"
_ITEMS = _SCOPE + "/work-items"
_ITEM = _ITEMS + "/{work_item_id}"
_OFFSET = Annotated[int, Query(ge=0, le=2**63 - 1)]
_LIMIT = Annotated[int | None, Query(ge=1, le=100)]
_ETAG: dict[int | str, dict[str, object]] = {
    200: {
        "headers": {
            "ETag": {
                "schema": {"type": "string"},
                "description": "Strong resource version",
            }
        }
    },
}
_CREATED: dict[int | str, dict[str, object]] = {
    201: {
        "headers": {
            "ETag": {
                "schema": {"type": "string"},
                "description": "Strong resource version",
            },
            "Location": {
                "schema": {"type": "string"},
                "description": "URI of the resource",
            },
        }
    }
}


_WORKSPACE_PAGE = TypeAdapter(WorkspacePage)
_ITEM_PAGE = TypeAdapter(schema.WorkItemPage)


@router.get("", operation_id="list_workspaces", tags=["Workspaces"])
def list_workspaces(
    caller: Caller, limit: _LIMIT = None, offset: _OFFSET = 0
) -> WorkspacePage:
    page = caller.gateway.list_workspaces(
        caller.token, caller.page_size(limit), offset, deadline=caller.deadline
    )
    return _WORKSPACE_PAGE.validate_python(page_document(page, export_workspace))


@router.post(
    "",
    operation_id="create_workspace",
    tags=["Workspaces"],
    status_code=201,
    responses=_CREATED,
)
def create_workspace(
    command: CreateWorkspace,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.Workspace:
    result = caller.gateway.create_workspace(
        caller.token,
        command,
        caller.context,
        idempotency_key=key,
        deadline=caller.deadline,
    )
    set_etag(response, result.version)
    response.headers["Location"] = f"/api/v1/workspaces/{result.id}"
    return export_workspace(result)


@router.get(_SCOPE, operation_id="get_workspace", tags=["Workspaces"], responses=_ETAG)
def get_workspace(
    workspace_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
) -> schema.Workspace:
    with caller.workspace(
        workspace_id, HISTORY if include_archived else READ
    ) as operation:
        result = operation.manager.get_workspace(
            workspace_id, include_archived=include_archived
        )
    set_etag(response, result.version)
    return export_workspace(result)


@router.patch(
    _SCOPE, operation_id="update_workspace", tags=["Workspaces"], responses=_ETAG
)
def update_workspace(
    workspace_id: UUID,
    command: PatchInput[WorkspacePatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Workspace:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.update_workspace(
            workspace_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_workspace(result)


@router.get(
    _SCOPE + "/defaults",
    operation_id="get_workspace_defaults",
    tags=["Workspaces"],
    responses=_ETAG,
)
def get_workspace_defaults(
    workspace_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
) -> WorkspaceDefaults:
    with caller.workspace(workspace_id, HISTORY if include_archived else READ) as op:
        workspace = op.manager.get_workspace(
            workspace_id, include_archived=include_archived
        )
        defaults = op.manager.get_workspace_defaults(workspace_id)
    set_etag(response, workspace.version)
    return defaults


@router.post(
    _SCOPE + "/defaults/actions/set-system-actor",
    operation_id="set_workspace_system_actor",
    tags=["Workspaces"],
    responses=_ETAG,
)
def set_workspace_system_actor(
    workspace_id: UUID,
    command: SetWorkspaceSystemActor,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> WorkspaceDefaults:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        defaults = op.manager.set_workspace_system_actor(
            workspace_id,
            command.actor_id,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
        workspace = op.manager.get_workspace(workspace_id)
    set_etag(response, workspace.version)
    return defaults


@router.get(_ITEMS, operation_id="list_work_items", tags=["Work items"])
def list_work_items(
    workspace_id: UUID,
    caller: Caller,
    limit: _LIMIT = None,
    offset: _OFFSET = 0,
    archive_state: VisibilityInput = "active",
    deletion_state: VisibilityInput = "active",
) -> schema.WorkItemPage:
    query: WorkItemQueryInput = {
        "limit": caller.page_size(limit),
        "offset": offset,
        "archive_state": archive_state,
        "deletion_state": deletion_state,
    }
    required = (
        HISTORY if archive_state != "active" or deletion_state != "active" else READ
    )
    with caller.workspace(workspace_id, required) as operation:
        page = operation.manager.list_work_items(workspace_id, query)
    return _ITEM_PAGE.validate_python(page_document(page, export_work_item))


@router.post(
    _ITEMS,
    operation_id="create_work_item",
    tags=["Work items"],
    status_code=201,
    responses=_CREATED,
)
def create_work_item(
    workspace_id: UUID,
    command: CreateWorkItem,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        if command.get("workspace_id", workspace_id) != workspace_id:
            raise WorkManagerError(
                ErrorCode.WORKSPACE_MISMATCH, "Command workspace must match the route"
            )
        result = operation.manager.create_work_item(
            command, operation.context, idempotency_key=operation.idempotency_key(key)
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.id}"
    )
    return export_work_item(result)


@router.post(
    _ITEMS + "/capture",
    operation_id="quick_capture",
    tags=["Work items"],
    status_code=201,
    responses=_CREATED,
)
def quick_capture(
    workspace_id: UUID,
    command: QuickCapture,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        if command.get("workspace_id", workspace_id) != workspace_id:
            raise WorkManagerError(
                ErrorCode.WORKSPACE_MISMATCH, "Command workspace must match the route"
            )
        result = operation.manager.quick_capture(
            command, operation.context, idempotency_key=operation.idempotency_key(key)
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.id}"
    )
    return export_work_item(result)


@router.get(_ITEM, operation_id="get_work_item", tags=["Work items"], responses=_ETAG)
def get_work_item(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
    include_deleted: bool = False,
) -> schema.WorkItem:
    with caller.workspace(
        workspace_id, HISTORY if include_archived or include_deleted else READ
    ) as operation:
        result = operation.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=include_archived,
            include_deleted=include_deleted,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.patch(
    _ITEM, operation_id="update_work_item", tags=["Work items"], responses=_ETAG
)
def update_work_item(
    workspace_id: UUID,
    work_item_id: UUID,
    command: PatchInput[WorkItemPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.update_work_item(
            workspace_id,
            work_item_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.delete(
    _ITEM, operation_id="delete_work_item", tags=["Work items"], responses=_ETAG
)
def delete_work_item(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.delete_work_item(
            workspace_id,
            work_item_id,
            expected_version(request, if_match, None),
            operation.context,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(
    _ITEM + "/actions/move",
    operation_id="move_work_item",
    tags=["Work items"],
    responses=_ETAG,
)
def move_work_item(
    workspace_id: UUID,
    work_item_id: UUID,
    command: MoveInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.move_work_item(
            workspace_id,
            work_item_id,
            command.new_parent_id,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(
    _ITEM + "/actions/transition",
    operation_id="transition_work_item",
    tags=["Work items"],
    responses=_ETAG,
)
def transition_work_item(
    workspace_id: UUID,
    work_item_id: UUID,
    command: TransitionInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.transition_work_item(
            workspace_id,
            work_item_id,
            command.target_status_id,
            expected_version(request, if_match, command.expected_version),
            operation.context,
            reason=command.reason,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(
    _ITEM + "/actions/reopen",
    operation_id="reopen_work_item",
    tags=["Work items"],
    responses=_ETAG,
)
def reopen_work_item(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    command: ReopenInput | None = None,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    data = command if command is not None else ReopenInput()
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.reopen_work_item(
            workspace_id,
            work_item_id,
            expected_version(request, if_match, data.expected_version),
            operation.context,
            target_status_id=data.target_status_id,
            disposition=data.disposition,
            reason=data.reason,
            deferral=data.deferral,
        )
    set_etag(response, result.version)
    return export_work_item(result)


def _register_workspace_action(
    action: str,
    method: Callable[[WorkManager, UUID, int, CallerContext], Workspace],
) -> None:
    def change(
        workspace_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.Workspace:
        with caller.workspace(workspace_id, WRITE, write=True) as operation:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = method(operation.manager, workspace_id, version, operation.context)
        set_etag(response, result.version)
        return export_workspace(result)

    router.add_api_route(
        _SCOPE + f"/actions/{action}",
        change,
        operation_id=f"{action}_workspace",
        methods=["POST"],
        tags=["Workspaces"],
        responses=_ETAG,
    )


def _register_work_item_action(
    action: str,
    method: Callable[[WorkManager, UUID, UUID, int, CallerContext], WorkItem],
) -> None:
    def change(
        workspace_id: UUID,
        work_item_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.WorkItem:
        with caller.workspace(workspace_id, WRITE, write=True) as operation:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = method(
                operation.manager,
                workspace_id,
                work_item_id,
                version,
                operation.context,
            )
        set_etag(response, result.version)
        return export_work_item(result)

    router.add_api_route(
        _ITEM + f"/actions/{action}",
        change,
        operation_id=f"{action}_work_item",
        methods=["POST"],
        tags=["Work items"],
        responses=_ETAG,
    )


_register_workspace_action("archive", WorkManager.archive_workspace)
_register_workspace_action("unarchive", WorkManager.unarchive_workspace)
_register_work_item_action("archive", WorkManager.archive_work_item)
_register_work_item_action("unarchive", WorkManager.unarchive_work_item)
_register_work_item_action("restore", WorkManager.restore_work_item)
