from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.discovery.navigation import RelationshipTraversalInput
from work_manager.application.history.validation import HistoryTarget
from work_manager.application.organization.validation import (
    CollectionPatch,
    CreateCollection,
    OrganizationPageInput,
    TraversalInput,
)
from work_manager.application.relationships.validation import (
    AddDependency,
    CreateWorkBlocker,
    DependencyGraphQueryInput,
)
from work_manager.interfaces.client_transport import (
    Transport,
    query_params,
    request_document,
    resource_path,
    workspace_path,
)
from work_manager.interfaces.requests import (
    MoveInput,
    OffsetPage,
    OrderInput,
    PatchInput,
)

_WORK = TypeAdapter(schema.WorkItem)
_PARENT = TypeAdapter(schema.WorkItem | None)
_WORK_PAGE = TypeAdapter(schema.WorkItemPage)
_TYPES = TypeAdapter(list[schema.WorkType])
_ORGANIZATION = TypeAdapter(schema.OrganizationContext)
_TREE = TypeAdapter(schema.WorkTree)
_COLLECTION_TREE = TypeAdapter(schema.CollectionTree)
_COLLECTION = TypeAdapter(schema.Collection)
_COLLECTIONS = TypeAdapter(OffsetPage[schema.Collection])
_CREATE_COLLECTION = TypeAdapter(CreateCollection)
_HIERARCHY = TypeAdapter(OrganizationPageInput)
_TRAVERSAL = TypeAdapter(TraversalInput)
_ADD_DEPENDENCY = TypeAdapter(AddDependency)
_CREATE_BLOCKER = TypeAdapter(CreateWorkBlocker)
_GRAPH_QUERY = TypeAdapter(DependencyGraphQueryInput)
_RELATION = TypeAdapter(schema.Relationship)
_READINESS = TypeAdapter(schema.DependencyReadiness)
_GRAPH = TypeAdapter(schema.DependencyGraph)
_BLOCKER = TypeAdapter(schema.WorkBlocker)
_RELATIONSHIP_TRAVERSAL = TypeAdapter(schema.RelationshipTraversalResult)
_RELATIONSHIP_QUERY = TypeAdapter(RelationshipTraversalInput)
_TARGET = TypeAdapter(HistoryTarget)


class Organization:
    """Work hierarchies, collections, and their membership."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def parent(self, workspace_id: UUID, work_item_id: UUID) -> schema.WorkItem | None:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id) + "/parent",
            _PARENT,
        )

    def children(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> schema.WorkItemPage:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id) + "/children",
            _WORK_PAGE,
            params=query_params(_HIERARCHY.validate_python(query or {})),
        )

    def descendants(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: TraversalInput | None = None,
    ) -> schema.WorkItemPage:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id) + "/descendants",
            _WORK_PAGE,
            params=query_params(_TRAVERSAL.validate_python(query or {})),
        )

    def ancestors(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: TraversalInput | None = None,
    ) -> schema.WorkItemPage:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id) + "/ancestors",
            _WORK_PAGE,
            params=query_params(_TRAVERSAL.validate_python(query or {})),
        )

    def context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> schema.OrganizationContext:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id) + "/organization",
            _ORGANIZATION,
            params=query_params(_HIERARCHY.validate_python(query or {})),
        )

    def work_tree(
        self,
        workspace_id: UUID,
        *,
        max_nodes: int | None = None,
        max_depth: int = 20,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> schema.WorkTree:
        params: dict[str, str | int | bool] = {
            "max_depth": max_depth,
            "include_archived": include_archived,
            "include_deleted": include_deleted,
        }
        if max_nodes is not None:
            params["max_nodes"] = max_nodes
        return self._transport.send(
            "GET",
            workspace_path(workspace_id) + "/organization/work-tree",
            _TREE,
            params=params,
        )

    def collection_tree(
        self,
        workspace_id: UUID,
        collection_id: UUID | None = None,
        *,
        max_nodes: int | None = None,
        max_depth: int = 20,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> schema.CollectionTree:
        params: dict[str, str | int | bool] = {
            "max_depth": max_depth,
            "include_archived": include_archived,
            "include_deleted": include_deleted,
        }
        if max_nodes is not None:
            params["max_nodes"] = max_nodes
        if collection_id is not None:
            params["collection_id"] = str(collection_id)
        return self._transport.send(
            "GET",
            workspace_path(workspace_id) + "/organization/collection-tree",
            _COLLECTION_TREE,
            params=params,
        )

    def reorder(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        *,
        before_id: UUID | None = None,
        after_id: UUID | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/actions/reorder",
            _WORK,
            document=OrderInput(before_id=before_id, after_id=after_id).model_dump(
                mode="json"
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def work_types(self, workspace_id: UUID) -> list[schema.WorkType]:
        return self._transport.send(
            "GET", workspace_path(workspace_id) + "/work-types", _TYPES
        )

    def list_collections(
        self,
        workspace_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> OffsetPage[schema.Collection]:
        return self._transport.send(
            "GET",
            workspace_path(workspace_id) + "/collections",
            _COLLECTIONS,
            params=query_params(_HIERARCHY.validate_python(query or {})),
        )

    def get_collection(
        self, workspace_id: UUID, collection_id: UUID
    ) -> schema.Collection:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "collections", collection_id),
            _COLLECTION,
        )

    def create_collection(
        self,
        workspace_id: UUID,
        command: CreateCollection,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.Collection:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/collections",
            _COLLECTION,
            document=request_document(_CREATE_COLLECTION, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def update_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        patch: CollectionPatch,
        expected_version: int,
    ) -> schema.Collection:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "collections", collection_id),
            _COLLECTION,
            document=PatchInput[CollectionPatch](patch=patch).model_dump(mode="json"),
            expected_version=expected_version,
        )

    def delete_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        expected_version: int,
    ) -> schema.Collection:
        return self._transport.send(
            "DELETE",
            resource_path(workspace_id, "collections", collection_id),
            _COLLECTION,
            expected_version=expected_version,
        )

    def move_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        new_parent_id: UUID | None,
        expected_version: int,
    ) -> schema.Collection:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "collections", collection_id) + "/actions/move",
            _COLLECTION,
            document=MoveInput(new_parent_id=new_parent_id).model_dump(mode="json"),
            expected_version=expected_version,
        )


class Dependencies:
    """Dependency links, blockers, traversal, and readiness."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def add(
        self,
        workspace_id: UUID,
        command: AddDependency,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.Relationship:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/dependencies",
            _RELATION,
            document=request_document(_ADD_DEPENDENCY, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def readiness(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        historical: bool = False,
    ) -> schema.DependencyReadiness:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id) + "/readiness",
            _READINESS,
            params={"historical": historical},
        )

    def graph(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: DependencyGraphQueryInput | None = None,
    ) -> schema.DependencyGraph:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/dependency-graph",
            _GRAPH,
            document=request_document(_GRAPH_QUERY, query or {}),
        )

    def traverse(
        self,
        workspace_id: UUID,
        root: HistoryTarget,
        query: RelationshipTraversalInput | None = None,
    ) -> schema.RelationshipTraversalResult:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/relationships/traverse",
            _RELATIONSHIP_TRAVERSAL,
            document={
                "root": request_document(_TARGET, root),
                "query": request_document(_RELATIONSHIP_QUERY, query or {}),
            },
        )

    def create_blocker(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: CreateWorkBlocker,
        *,
        correlation_id: str | None = None,
    ) -> schema.WorkBlocker:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id) + "/blockers",
            _BLOCKER,
            document=request_document(_CREATE_BLOCKER, command),
            correlation_id=correlation_id,
        )
