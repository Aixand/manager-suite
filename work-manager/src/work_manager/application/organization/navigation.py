from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import require_workspace
from work_manager.application.organization.rules import (
    build_tree,
    visible_collection,
    visible_work_item,
)
from work_manager.application.organization.validation import (
    Depth,
    OrganizationPageInput,
    TraversalInput,
)
from work_manager.application.ports import Storage, WorkRepository
from work_manager.application.queries import (
    CollectionQuery,
    CollectionTree,
    CollectionTreeNode,
    HierarchyPage,
    OrganizationContext,
    Page,
    SortDirection,
    SortField,
    Visibility,
    WorkItemQuery,
    WorkTree,
    WorkTreeNode,
)
from work_manager.application.validation import Identifier, Pagination, validate
from work_manager.core.organization import Collection
from work_manager.core.work import WorkItem

_ID = TypeAdapter(Identifier)
_FLAG = TypeAdapter(bool)
_PAGING = TypeAdapter(Pagination)
_ORG_PAGE = TypeAdapter(OrganizationPageInput)
_TRAVERSAL = TypeAdapter(TraversalInput)
_DEPTH = TypeAdapter(Depth)


def historical_view(include_archived: bool, include_deleted: bool) -> HierarchyPage:
    return HierarchyPage(
        archive_state=Visibility.ANY
        if validate(_FLAG, include_archived)
        else Visibility.ACTIVE,
        deletion_state=Visibility.ANY
        if validate(_FLAG, include_deleted)
        else Visibility.ACTIVE,
    )


def hierarchy_page(query: OrganizationPageInput | None) -> HierarchyPage:
    data = validate(_ORG_PAGE, {} if query is None else query)
    return HierarchyPage(
        limit=data.get("limit", 50),
        offset=data.get("offset", 0),
        archive_state=Visibility(data.get("archive_state", "active")),
        deletion_state=Visibility(data.get("deletion_state", "active")),
    )


def _traversal(query: TraversalInput | None) -> HierarchyPage:
    data = validate(_TRAVERSAL, {} if query is None else query)
    return HierarchyPage(
        limit=data.get("limit", 50),
        offset=data.get("offset", 0),
        archive_state=Visibility(data.get("archive_state", "active")),
        deletion_state=Visibility(data.get("deletion_state", "active")),
        max_depth=data.get("max_depth"),
    )


def _tree_query(
    max_depth: int, max_nodes: int, include_archived: bool, include_deleted: bool
) -> HierarchyPage:
    options = historical_view(include_archived, include_deleted)
    return replace(
        options,
        limit=validate(_PAGING, {"limit": max_nodes}).get("limit", 200) + 1,
        max_depth=validate(_DEPTH, max_depth),
    )


@dataclass(slots=True)
class HierarchyNavigation:
    _storage: Storage

    def get_parent(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> WorkItem | None:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        view = historical_view(include_archived, include_deleted)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, identifier, view)
            if item.parent_id is None:
                return None
            return visible_work_item(repo, scope, item.parent_id, view)

    def list_children(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> Page[WorkItem]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = hierarchy_page(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            visible_work_item(repo, scope, identifier, page)
            return repo.list_work_items(
                scope,
                WorkItemQuery(
                    limit=page.limit,
                    offset=page.offset,
                    direction=SortDirection.ASC,
                    sort=SortField.POSITION,
                    archive_state=page.archive_state,
                    deletion_state=page.deletion_state,
                    parent_id=identifier,
                    parent_filtered=True,
                ),
            )

    def list_root_work_items(
        self, workspace_id: UUID, query: OrganizationPageInput | None = None
    ) -> Page[WorkItem]:
        scope = validate(_ID, workspace_id)
        page = hierarchy_page(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_work_items(
                scope,
                WorkItemQuery(
                    limit=page.limit,
                    offset=page.offset,
                    direction=SortDirection.ASC,
                    sort=SortField.POSITION,
                    archive_state=page.archive_state,
                    deletion_state=page.deletion_state,
                    root_only=True,
                ),
            )

    def _work_navigation(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: TraversalInput | None,
        *,
        ancestors: bool,
    ) -> Page[WorkItem]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = _traversal(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            visible_work_item(repo, scope, identifier, page)
            return repo.work_navigation(scope, identifier, page, ancestors=ancestors)

    def list_ancestors(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: TraversalInput | None = None,
    ) -> Page[WorkItem]:
        return self._work_navigation(workspace_id, work_item_id, query, ancestors=True)

    def list_descendants(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: TraversalInput | None = None,
    ) -> Page[WorkItem]:
        return self._work_navigation(workspace_id, work_item_id, query, ancestors=False)

    def get_work_item_path(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int = 200,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> Page[WorkItem]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        limit = validate(_PAGING, {"limit": limit}).get("limit", 200)
        page = historical_view(include_archived, include_deleted)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, identifier, page)
            ancestors = repo.work_navigation(
                scope, identifier, replace(page, limit=limit - 1), ancestors=True
            )
            offset = max(0, ancestors.total + 1 - limit)
            if offset and limit > 1:
                ancestors = repo.work_navigation(
                    scope,
                    identifier,
                    replace(page, limit=limit - 1, offset=offset),
                    ancestors=True,
                )
            return Page([*ancestors.items, item], ancestors.total + 1, limit, offset)

    def _work_tree(
        self,
        workspace_id: UUID,
        root: UUID | None,
        max_depth: int,
        max_nodes: int,
        include_archived: bool,
        include_deleted: bool,
    ) -> WorkTree:
        scope = validate(_ID, workspace_id)
        page = _tree_query(max_depth, max_nodes, include_archived, include_deleted)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if root is not None:
                visible_work_item(repo, scope, root, page)
            rows = repo.work_tree_rows(scope, root, page)
        roots, truncated = build_tree(
            rows, max_nodes, lambda item: item.parent_id, WorkTreeNode
        )
        return WorkTree(roots, truncated)

    def get_work_tree(
        self,
        workspace_id: UUID,
        *,
        max_depth: int = 20,
        max_nodes: int = 200,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> WorkTree:
        return self._work_tree(
            workspace_id, None, max_depth, max_nodes, include_archived, include_deleted
        )

    def get_work_subtree(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        max_depth: int = 20,
        max_nodes: int = 200,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> WorkTreeNode:
        return self._work_tree(
            workspace_id,
            validate(_ID, work_item_id),
            max_depth,
            max_nodes,
            include_archived,
            include_deleted,
        ).roots[0]

    def count_children(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> int:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        view = hierarchy_page(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            visible_work_item(repo, scope, identifier, view)
            return repo.list_work_items(
                scope,
                WorkItemQuery(
                    limit=1,
                    archive_state=view.archive_state,
                    deletion_state=view.deletion_state,
                    parent_id=identifier,
                    parent_filtered=True,
                ),
            ).total

    def count_descendants(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: TraversalInput | None = None,
    ) -> int:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = replace(_traversal(query), limit=1, offset=0)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            visible_work_item(repo, scope, identifier, page)
            return repo.work_navigation(scope, identifier, page).total

    def get_parent_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> Collection | None:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        view = historical_view(include_archived, include_deleted)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            value = visible_collection(repo, scope, identifier, view)
            if value.parent_collection_id is None:
                return None
            return visible_collection(repo, scope, value.parent_collection_id, view)

    def list_child_collections(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> Page[Collection]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        page = hierarchy_page(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            visible_collection(repo, scope, identifier, page)
            return repo.list_collections(
                scope,
                CollectionQuery(
                    limit=page.limit,
                    offset=page.offset,
                    archive_state=page.archive_state,
                    deletion_state=page.deletion_state,
                    sort=SortField.NAME,
                    direction=SortDirection.ASC,
                    parent_filtered=True,
                    parent_id=identifier,
                ),
            )

    def _collection_navigation(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: TraversalInput | None,
        *,
        ancestors: bool,
    ) -> Page[Collection]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        page = _traversal(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            visible_collection(repo, scope, identifier, page)
            return repo.collection_navigation(
                scope, identifier, page, ancestors=ancestors
            )

    def list_collection_ancestors(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: TraversalInput | None = None,
    ) -> Page[Collection]:
        return self._collection_navigation(
            workspace_id, collection_id, query, ancestors=True
        )

    def list_collection_descendants(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: TraversalInput | None = None,
    ) -> Page[Collection]:
        return self._collection_navigation(
            workspace_id, collection_id, query, ancestors=False
        )

    def get_collection_tree(
        self,
        workspace_id: UUID,
        collection_id: UUID | None = None,
        *,
        max_depth: int = 20,
        max_nodes: int = 200,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> CollectionTree:
        scope = validate(_ID, workspace_id)
        root = validate(_ID, collection_id) if collection_id is not None else None
        page = _tree_query(max_depth, max_nodes, include_archived, include_deleted)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if root is not None:
                visible_collection(repo, scope, root, page)
            rows = repo.collection_tree_rows(scope, root, page)
        roots, truncated = build_tree(
            rows, max_nodes, lambda c: c.parent_collection_id, CollectionTreeNode
        )
        return CollectionTree(roots, truncated)

    def get_organization_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> OrganizationContext:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = hierarchy_page(query)
        with self._storage.transaction() as repo:
            return organization_context(repo, scope, identifier, page)


def organization_context(
    repo: WorkRepository, scope: UUID, identifier: UUID, page: HierarchyPage
) -> OrganizationContext:
    workspace = require_workspace(repo, scope)
    item = visible_work_item(repo, scope, identifier, page)
    parent = (
        visible_work_item(repo, scope, item.parent_id, page)
        if item.parent_id is not None
        else None
    )
    ancestors = repo.work_navigation(scope, identifier, page, ancestors=True)
    children = repo.list_work_items(
        scope,
        WorkItemQuery(
            limit=page.limit,
            offset=page.offset,
            archive_state=page.archive_state,
            deletion_state=page.deletion_state,
            direction=SortDirection.ASC,
            sort=SortField.POSITION,
            parent_filtered=True,
            parent_id=identifier,
        ),
    )
    memberships = repo.list_members(scope, page, work_item_id=identifier)
    return OrganizationContext(
        workspace, item, parent, ancestors, children, memberships
    )
