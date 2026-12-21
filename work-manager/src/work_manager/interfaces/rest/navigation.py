from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.organization.validation import (
    OrganizationPageInput,
    TraversalInput,
)
from work_manager.application.outputs import (
    export_collection,
    export_collection_tree,
    export_organization_context,
    export_work_item,
    export_work_item_page,
    export_work_tree,
    export_work_tree_node,
    export_work_type,
    page_document,
)
from work_manager.application.queries import Page
from work_manager.application.service import WorkManager
from work_manager.application.validation import VisibilityInput
from work_manager.core.organization import Collection
from work_manager.core.work import WorkItem
from work_manager.interfaces.requests import (
    ChangeWorkType,
    OffsetPage,
    OrderInput,
)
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
    prefix="/workspaces/{workspace_id}",
    tags=["Organization"],
    responses=ERROR_RESPONSES,
)
_ITEM = "/work-items/{work_item_id}"
_COLLECTION = "/collections/{collection_id}"
_COLLECTION_PAGE = TypeAdapter(OffsetPage[schema.Collection])


class HierarchyQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: Annotated[int | None, Field(ge=1, le=100)] = None
    offset: Annotated[int, Field(ge=0, le=2**63 - 1)] = 0
    archive_state: VisibilityInput = "active"
    deletion_state: VisibilityInput = "active"

    @property
    def required(self) -> frozenset[Capability]:
        return (
            READ if self.archive_state == self.deletion_state == "active" else HISTORY
        )

    def page(self, caller: Caller) -> OrganizationPageInput:
        return {
            "limit": caller.page_size(self.limit),
            "offset": self.offset,
            "archive_state": self.archive_state,
            "deletion_state": self.deletion_state,
        }


class TraversalQuery(HierarchyQuery):
    max_depth: Annotated[int | None, Field(ge=0, le=2**31 - 1)] = None

    def traversal(self, caller: Caller) -> TraversalInput:
        result: TraversalInput = {**self.page(caller)}
        if self.max_depth is not None:
            result["max_depth"] = self.max_depth
        return result


class VisibilityQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_archived: bool = False
    include_deleted: bool = False

    @property
    def required(self) -> frozenset[Capability]:
        return HISTORY if self.include_deleted or self.include_archived else READ


class TreeQuery(VisibilityQuery):
    max_depth: Annotated[int, Field(ge=0, le=2**31 - 1)] = 20
    max_nodes: Annotated[int | None, Field(ge=1, le=100)] = None


class CollectionTreeQuery(TreeQuery):
    collection_id: UUID | None = None


class PathQuery(VisibilityQuery):
    limit: Annotated[int | None, Field(ge=1, le=100)] = None


@router.get("/work-types", operation_id="list_work_types")
def list_work_types(workspace_id: UUID, caller: Caller) -> list[schema.WorkType]:
    with caller.workspace(workspace_id, READ) as op:
        return [
            export_work_type(value)
            for value in op.manager.list_work_types(workspace_id)
        ]


@router.get("/work-types/{type_id}", operation_id="get_work_type")
def get_work_type(workspace_id: UUID, type_id: UUID, caller: Caller) -> schema.WorkType:
    with caller.workspace(workspace_id, READ) as op:
        return export_work_type(op.manager.get_work_type(workspace_id, type_id))


@router.get("/work-types/by-key/{key}", operation_id="resolve_work_type")
def resolve_work_type(workspace_id: UUID, key: str, caller: Caller) -> schema.WorkType:
    with caller.workspace(workspace_id, READ) as op:
        return export_work_type(op.manager.resolve_work_type_by_key(workspace_id, key))


@router.post(_ITEM + "/actions/change-type", operation_id="change_work_item_type")
def change_work_type(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangeWorkType,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        item = op.manager.change_work_item_type(
            workspace_id,
            work_item_id,
            command.type_id,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, item.version)
    return export_work_item(item)


@router.post(_ITEM + "/actions/reorder", operation_id="reorder_work_item")
def reorder_work(
    workspace_id: UUID,
    work_item_id: UUID,
    command: OrderInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        item = op.manager.reorder_work_item(
            workspace_id,
            work_item_id,
            command.before_id,
            command.after_id,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, item.version)
    return export_work_item(item)


@router.get("/organization/root-work-items", operation_id="list_root_work_items")
def list_root_work(
    workspace_id: UUID, query: Annotated[HierarchyQuery, Query()], caller: Caller
) -> schema.WorkItemPage:
    with caller.workspace(workspace_id, query.required) as op:
        return export_work_item_page(
            op.manager.list_root_work_items(workspace_id, query.page(caller))
        )


@router.get(_ITEM + "/parent", operation_id="get_work_item_parent")
def work_parent(
    workspace_id: UUID,
    work_item_id: UUID,
    query: Annotated[VisibilityQuery, Query()],
    caller: Caller,
) -> schema.WorkItem | None:
    with caller.workspace(workspace_id, query.required) as op:
        value = op.manager.get_parent(
            workspace_id,
            work_item_id,
            include_archived=query.include_archived,
            include_deleted=query.include_deleted,
        )
        return export_work_item(value) if value else None


@router.get(_ITEM + "/children", operation_id="list_work_item_children")
def work_children(
    workspace_id: UUID,
    work_item_id: UUID,
    query: Annotated[HierarchyQuery, Query()],
    caller: Caller,
) -> schema.WorkItemPage:
    with caller.workspace(workspace_id, query.required) as op:
        page = op.manager.list_children(workspace_id, work_item_id, query.page(caller))
        return export_work_item_page(page)


def _work_walk(
    path: str,
    operation_id: str,
    read: Callable[[WorkManager, UUID, UUID, TraversalInput], Page[WorkItem]],
) -> None:
    def get(
        workspace_id: UUID,
        work_item_id: UUID,
        query: Annotated[TraversalQuery, Query()],
        caller: Caller,
    ) -> schema.WorkItemPage:
        with caller.workspace(workspace_id, query.required) as op:
            return export_work_item_page(
                read(op.manager, workspace_id, work_item_id, query.traversal(caller))
            )

    router.add_api_route(_ITEM + path, get, methods=["GET"], operation_id=operation_id)


_work_walk("/ancestors", "list_work_item_ancestors", WorkManager.list_ancestors)
_work_walk("/descendants", "list_work_item_descendants", WorkManager.list_descendants)


@router.get(_ITEM + "/path", operation_id="get_work_item_path")
def work_path(
    workspace_id: UUID,
    work_item_id: UUID,
    query: Annotated[PathQuery, Query()],
    caller: Caller,
) -> schema.WorkItemPage:
    with caller.workspace(workspace_id, query.required) as op:
        return export_work_item_page(
            op.manager.get_work_item_path(
                workspace_id,
                work_item_id,
                limit=caller.page_size(query.limit),
                include_archived=query.include_archived,
                include_deleted=query.include_deleted,
            )
        )


@router.get("/organization/work-tree", operation_id="get_work_tree")
def work_tree(
    workspace_id: UUID, query: Annotated[TreeQuery, Query()], caller: Caller
) -> schema.WorkTree:
    with caller.workspace(workspace_id, query.required) as op:
        return export_work_tree(
            op.manager.get_work_tree(
                workspace_id,
                max_depth=query.max_depth,
                max_nodes=caller.page_size(query.max_nodes),
                include_archived=query.include_archived,
                include_deleted=query.include_deleted,
            )
        )


@router.get(_ITEM + "/subtree", operation_id="get_work_subtree")
def work_subtree(
    workspace_id: UUID,
    work_item_id: UUID,
    query: Annotated[TreeQuery, Query()],
    caller: Caller,
) -> schema.WorkTreeNode:
    with caller.workspace(workspace_id, query.required) as op:
        return export_work_tree_node(
            op.manager.get_work_subtree(
                workspace_id,
                work_item_id,
                max_depth=query.max_depth,
                max_nodes=caller.page_size(query.max_nodes),
                include_archived=query.include_archived,
                include_deleted=query.include_deleted,
            )
        )


@router.get(_ITEM + "/organization", operation_id="get_organization_context")
def work_organization(
    workspace_id: UUID,
    work_item_id: UUID,
    query: Annotated[HierarchyQuery, Query()],
    caller: Caller,
) -> schema.OrganizationContext:
    with caller.workspace(workspace_id, query.required) as op:
        return export_organization_context(
            op.manager.get_organization_context(
                workspace_id, work_item_id, query.page(caller)
            )
        )


@router.get(_COLLECTION + "/parent", operation_id="get_parent_collection")
def collection_parent(
    workspace_id: UUID,
    collection_id: UUID,
    query: Annotated[VisibilityQuery, Query()],
    caller: Caller,
) -> schema.Collection | None:
    with caller.workspace(workspace_id, query.required) as op:
        value = op.manager.get_parent_collection(
            workspace_id,
            collection_id,
            include_archived=query.include_archived,
            include_deleted=query.include_deleted,
        )
        return export_collection(value) if value else None


@router.get(_COLLECTION + "/children", operation_id="list_collection_children")
def collection_children(
    workspace_id: UUID,
    collection_id: UUID,
    query: Annotated[HierarchyQuery, Query()],
    caller: Caller,
) -> OffsetPage[schema.Collection]:
    with caller.workspace(workspace_id, query.required) as op:
        page = op.manager.list_child_collections(
            workspace_id, collection_id, query.page(caller)
        )
        return _COLLECTION_PAGE.validate_python(page_document(page, export_collection))


def _collection_walk(
    path: str,
    operation_id: str,
    read: Callable[[WorkManager, UUID, UUID, TraversalInput], Page[Collection]],
) -> None:
    def get(
        workspace_id: UUID,
        collection_id: UUID,
        query: Annotated[TraversalQuery, Query()],
        caller: Caller,
    ) -> OffsetPage[schema.Collection]:
        with caller.workspace(workspace_id, query.required) as op:
            page = read(
                op.manager, workspace_id, collection_id, query.traversal(caller)
            )
            return _COLLECTION_PAGE.validate_python(
                page_document(page, export_collection)
            )

    router.add_api_route(
        _COLLECTION + path, get, methods=["GET"], operation_id=operation_id
    )


_collection_walk(
    "/ancestors", "list_collection_ancestors", WorkManager.list_collection_ancestors
)
_collection_walk(
    "/descendants",
    "list_collection_descendants",
    WorkManager.list_collection_descendants,
)


@router.get("/organization/collection-tree", operation_id="get_collection_tree")
def collection_tree(
    workspace_id: UUID,
    query: Annotated[CollectionTreeQuery, Query()],
    caller: Caller,
) -> schema.CollectionTree:
    with caller.workspace(workspace_id, query.required) as op:
        return export_collection_tree(
            op.manager.get_collection_tree(
                workspace_id,
                query.collection_id,
                max_depth=query.max_depth,
                max_nodes=caller.page_size(query.max_nodes),
                include_archived=query.include_archived,
                include_deleted=query.include_deleted,
            )
        )
