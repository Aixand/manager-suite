from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.organization.validation import (
    CollectionKindInput,
    CollectionPatch,
    CollectionQueryInput,
    CreateCollection,
)
from work_manager.application.outputs import (
    export_collection,
    export_member_entry,
    export_membership,
    page_document,
)
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    CallerContext,
    VisibilityInput,
)
from work_manager.core.organization import Collection
from work_manager.interfaces.requests import (
    AddMember,
    CollectionPage,
    MoveInput,
    OrderInput,
    PatchInput,
    VersionInput,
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

router = APIRouter(
    prefix="/workspaces/{workspace_id}",
    tags=["Organization"],
    responses=ERROR_RESPONSES,
)
_COLLECTION = "/collections/{collection_id}"
_MEMBERSHIP = "/memberships/{membership_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]


_COLLECTION_PAGE = TypeAdapter(CollectionPage)
_MEMBER_PAGE = TypeAdapter(schema.MemberPage)


@router.get("/collections", operation_id="list_collections")
def list_collections(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    archive_state: VisibilityInput = "active",
    deletion_state: VisibilityInput = "active",
    kind: CollectionKindInput | None = None,
    parent_collection_id: UUID | None = None,
    root_only: bool = False,
) -> CollectionPage:
    query: CollectionQueryInput = {
        "limit": caller.page_size(limit),
        "offset": offset,
        "archive_state": archive_state,
        "deletion_state": deletion_state,
        "root_only": root_only,
    }
    if kind is not None:
        query["kind"] = kind
    if parent_collection_id is not None:
        query["parent_collection_id"] = parent_collection_id
    required = READ if archive_state == deletion_state == "active" else HISTORY
    with caller.workspace(workspace_id, required) as operation:
        page = operation.manager.list_collections(workspace_id, query)
        return _COLLECTION_PAGE.validate_python(page_document(page, export_collection))


@router.post("/collections", operation_id="create_collection", status_code=201)
def create_collection(
    workspace_id: UUID,
    command: CreateCollection,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.Collection:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        if command.get("workspace_id", workspace_id) != workspace_id:
            raise WorkManagerError(
                ErrorCode.WORKSPACE_MISMATCH, "Command workspace must match the route"
            )
        result = operation.manager.create_collection(
            command,
            operation.context,
            idempotency_key=operation.idempotency_key(key),
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/collections/{result.id}"
    )
    return export_collection(result)


@router.get(_COLLECTION, operation_id="get_collection")
def get_collection(
    workspace_id: UUID,
    collection_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
    include_deleted: bool = False,
) -> schema.Collection:
    required = HISTORY if include_archived or include_deleted else READ
    with caller.workspace(workspace_id, required) as operation:
        result = operation.manager.get_collection(
            workspace_id,
            collection_id,
            include_archived=include_archived,
            include_deleted=include_deleted,
        )
    set_etag(response, result.version)
    return export_collection(result)


@router.patch(_COLLECTION, operation_id="update_collection")
def update_collection(
    workspace_id: UUID,
    collection_id: UUID,
    command: PatchInput[CollectionPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Collection:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.update_collection(
            workspace_id,
            collection_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_collection(result)


@router.delete(_COLLECTION, operation_id="delete_collection")
def delete_collection(
    workspace_id: UUID,
    collection_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Collection:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.delete_collection(
            workspace_id,
            collection_id,
            expected_version(request, if_match, None),
            operation.context,
        )
    set_etag(response, result.version)
    return export_collection(result)


@router.post(_COLLECTION + "/actions/move", operation_id="move_collection")
def move_collection(
    workspace_id: UUID,
    collection_id: UUID,
    command: MoveInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Collection:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.move_collection(
            workspace_id,
            collection_id,
            command.new_parent_id,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_collection(result)


@router.get(_COLLECTION + "/members", operation_id="list_collection_members")
def list_members(
    workspace_id: UUID,
    collection_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    archive_state: VisibilityInput = "active",
    deletion_state: VisibilityInput = "active",
) -> schema.MemberPage:
    required = READ if archive_state == deletion_state == "active" else HISTORY
    with caller.workspace(workspace_id, required) as operation:
        page = operation.manager.list_collection_members(
            workspace_id,
            collection_id,
            {
                "limit": caller.page_size(limit),
                "offset": offset,
                "archive_state": archive_state,
                "deletion_state": deletion_state,
            },
        )
        return _MEMBER_PAGE.validate_python(page_document(page, export_member_entry))


@router.post(
    _COLLECTION + "/members", operation_id="add_collection_member", status_code=201
)
def add_member(
    workspace_id: UUID,
    collection_id: UUID,
    command: AddMember,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Membership:
    version = (
        expected_version(request, if_match, command.expected_version)
        if if_match is not None
        else command.expected_version
    )
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.add_collection_member(
            workspace_id,
            collection_id,
            command.work_item_id,
            operation.context,
            metadata=command.metadata,
            expected_version=version,
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/memberships/{result.id}"
    )
    return export_membership(result)


@router.get(_MEMBERSHIP, operation_id="get_membership")
def get_membership(
    workspace_id: UUID,
    membership_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
    include_deleted: bool = False,
) -> schema.Membership:
    required = HISTORY if include_archived or include_deleted else READ
    with caller.workspace(workspace_id, required) as operation:
        result = operation.manager.get_membership(
            workspace_id,
            membership_id,
            include_archived=include_archived,
            include_deleted=include_deleted,
        )
    set_etag(response, result.version)
    return export_membership(result)


@router.delete(_MEMBERSHIP, operation_id="remove_collection_member")
def remove_membership(
    workspace_id: UUID,
    membership_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Membership:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.remove_collection_member(
            workspace_id,
            membership_id,
            expected_version(request, if_match, None),
            operation.context,
        )
    set_etag(response, result.version)
    return export_membership(result)


@router.post(_MEMBERSHIP + "/actions/reorder", operation_id="reorder_collection_member")
def reorder_member(
    workspace_id: UUID,
    membership_id: UUID,
    command: OrderInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Membership:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.reorder_collection_member(
            workspace_id,
            membership_id,
            command.before_id,
            command.after_id,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_membership(result)


def _register_state(
    action: str,
    method: Callable[[WorkManager, UUID, UUID, int, CallerContext], Collection],
) -> None:
    def change(
        workspace_id: UUID,
        collection_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.Collection:
        with caller.workspace(workspace_id, WRITE, write=True) as operation:
            result = method(
                operation.manager,
                workspace_id,
                collection_id,
                expected_version(
                    request, if_match, command.expected_version if command else None
                ),
                operation.context,
            )
        set_etag(response, result.version)
        return export_collection(result)

    router.add_api_route(
        _COLLECTION + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_collection",
    )


_register_state("archive", WorkManager.archive_collection)
_register_state("unarchive", WorkManager.unarchive_collection)
_register_state("restore", WorkManager.restore_collection)
