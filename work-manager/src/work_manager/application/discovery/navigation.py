from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, TypeAdapter, ValidationError, with_config
from typing_extensions import TypedDict

from work_manager.application.discovery.fields import MAX_CANDIDATES
from work_manager.application.discovery.queries import (
    DiscoveryQueries,
    Spec,
    bound_session,
    execution,
    matching,
    page_items,
    sort_matches,
)
from work_manager.application.discovery.validation import (
    ID,
    STRICT,
    VisibilityInput,
    parse_query,
    query_document,
)
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.validation import HistoryTarget, history_target
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import Storage
from work_manager.application.queries import (
    HierarchyPage,
    RelationshipQuery,
    Visibility,
)
from work_manager.application.validation import CallerContext, validate
from work_manager.core.discovery import (
    DiscoveryRecord,
    DiscoveryVisibility,
    QueryAll,
    QueryOperator,
    QueryPage,
    QueryPredicate,
    QuerySpec,
    ResourceFamily,
)
from work_manager.core.relationships import (
    Relationship,
    RelationshipDirection,
    RelationshipKind,
)
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef

MAX_TRAVERSAL_DEPTH = 12
MAX_TRAVERSAL_NODES = 300
MAX_TRAVERSAL_EDGES = 600
RelationName = Literal[
    "relates_to",
    "depends_on",
    "duplicates",
    "supersedes",
    "contributes_to",
    "documents",
    "informs",
    "produced_by",
    "applies_to",
]
HierarchyScope = Literal[
    "children", "descendants", "ancestors", "roots", "leaves", "project"
]
_HIERARCHY = TypeAdapter(HierarchyScope)
_DEPTH = TypeAdapter(Annotated[int, Field(ge=0, le=MAX_TRAVERSAL_DEPTH)])
_VISIBILITY = TypeAdapter(VisibilityInput)


@with_config(STRICT)
class RelationshipTraversalInput(TypedDict, total=False):
    relationship_kinds: Annotated[list[RelationName], Field(min_length=1, max_length=9)]
    direction: Literal["incoming", "outgoing", "both"]
    maximum_depth: Annotated[int, Field(ge=0, le=MAX_TRAVERSAL_DEPTH)]
    maximum_nodes: Annotated[int, Field(ge=1, le=MAX_TRAVERSAL_NODES)]
    maximum_edges: Annotated[int, Field(ge=0, le=MAX_TRAVERSAL_EDGES)]
    include_paths: bool
    visibility: VisibilityInput


_TRAVERSAL = TypeAdapter(RelationshipTraversalInput)


@dataclass(frozen=True, slots=True)
class TraversalNode:
    target: ResourceRef
    depth: int


@dataclass(frozen=True, slots=True)
class RelationshipPath:
    target: ResourceRef
    resources: tuple[ResourceRef, ...]
    relationship_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class RelationshipTraversalResult:
    root: ResourceRef
    nodes: tuple[TraversalNode, ...]
    edges: tuple[Relationship, ...]
    paths: tuple[RelationshipPath, ...]
    truncated: bool
    diagnostics: tuple[str, ...]


def _hierarchy_page(
    view: DiscoveryView, depth: int | None = None, limit: int = MAX_CANDIDATES
) -> HierarchyPage:
    return HierarchyPage(
        limit=limit,
        max_depth=depth,
        archive_state=Visibility.ACTIVE
        if view.visibility is DiscoveryVisibility.AVAILABLE
        else Visibility.ANY,
        deletion_state=Visibility.ANY
        if view.visibility is DiscoveryVisibility.HISTORICAL
        else Visibility.ACTIVE,
    )


def _only_work(raw: Spec | None) -> QuerySpec:
    spec = (
        parse_query(raw)
        if raw is not None
        else QuerySpec(
            1,
            ResourceFamily.WORK_ITEM,
            QueryAll(()),
            (),
            DiscoveryVisibility.AVAILABLE,
        )
    )
    if spec.family is not ResourceFamily.WORK_ITEM:
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_QUERY_FAMILY, "Scope returns work items"
        )
    return spec


def _scoped_ids(
    view: DiscoveryView,
    root: UUID | None,
    relation: HierarchyScope,
    depth: int,
    include_root: bool,
) -> tuple[UUID, ...] | None:
    if relation in {"roots", "leaves"} and root is None:
        return None
    if root is None:
        raise WorkManagerError(
            ErrorCode.INVALID_TRAVERSAL, "This scope requires a root work item"
        )
    view.require(ResourceRef(ResourceKind.WORK_ITEM, root))
    depth = 1 if relation == "children" else depth
    result = view.repo.work_navigation(
        view.scope,
        root,
        _hierarchy_page(view, depth),
        ancestors=relation == "ancestors",
    )
    if result.has_more:
        raise WorkManagerError(
            ErrorCode.TRAVERSAL_LIMIT_EXCEEDED,
            "Hierarchy exceeds the exact scope limit",
        )
    ids = [
        value.id
        for value in result.items
        if view.visible(ResourceRef(ResourceKind.WORK_ITEM, value.id))
    ]
    if include_root:
        ids.insert(0, root)
    return tuple(dict.fromkeys(ids))


def _collection_ids(
    view: DiscoveryView, root: UUID, nested: bool, depth: int
) -> tuple[UUID, ...]:
    view.require(ResourceRef(ResourceKind.COLLECTION, root))
    collections = [root]
    if nested and depth:
        tree = view.repo.collection_navigation(
            view.scope, root, _hierarchy_page(view, depth)
        )
        if tree.has_more:
            raise WorkManagerError(
                ErrorCode.TRAVERSAL_LIMIT_EXCEEDED,
                "Collection scope exceeds the exact traversal limit",
            )
        collections.extend(
            value.id
            for value in tree.items
            if view.visible(ResourceRef(ResourceKind.COLLECTION, value.id))
        )
    found: dict[UUID, None] = {}
    for identifier in dict.fromkeys(collections):
        members = view.repo.list_members(
            view.scope, _hierarchy_page(view), collection_id=identifier
        )
        if members.has_more:
            raise WorkManagerError(
                ErrorCode.TRAVERSAL_LIMIT_EXCEEDED,
                "Collection membership exceeds the exact scope limit",
            )
        for member in members.items:
            if view.visible(ResourceRef(ResourceKind.MEMBERSHIP, member.membership.id)):
                found[member.item.id] = None
        if len(found) > MAX_CANDIDATES:
            raise WorkManagerError(
                ErrorCode.TRAVERSAL_LIMIT_EXCEEDED,
                "Combined collection scope exceeds the exact limit",
            )
    return tuple(found)


def traverse(
    view: DiscoveryView,
    root: ResourceRef,
    kinds: tuple[RelationshipKind, ...],
    direction: RelationshipDirection,
    depth: int,
    nodes: int,
    edges: int,
    paths: bool,
) -> RelationshipTraversalResult:
    if root.kind not in {ResourceKind.WORK_ITEM, ResourceKind.KNOWLEDGE_RECORD}:
        raise WorkManagerError(
            ErrorCode.INVALID_TRAVERSAL,
            "Only work and knowledge are relationship endpoints",
        )
    view.require(root)
    visited = {root: TraversalNode(root, 0)}
    route = {root: RelationshipPath(root, (root,), ())}
    queue = deque([root])
    links: dict[UUID, Relationship] = {}
    diagnostics: set[str] = set()
    while queue:
        current = queue.popleft()
        step = visited[current].depth
        adjacent: list[Relationship] = []
        for kind in kinds:
            with view.repo.scan_relationships(
                view.scope,
                RelationshipQuery(
                    kind=kind,
                    direction=direction,
                    work_item_id=current.id
                    if current.kind is ResourceKind.WORK_ITEM
                    else None,
                    knowledge_record_id=current.id
                    if current.kind is ResourceKind.KNOWLEDGE_RECORD
                    else None,
                    available_only=view.visibility is DiscoveryVisibility.AVAILABLE,
                    removal_state=Visibility.ANY
                    if view.visibility is DiscoveryVisibility.HISTORICAL
                    else Visibility.ACTIVE,
                ),
            ) as candidates:
                before = len(adjacent)
                for link in candidates:
                    if not view.visible(
                        ResourceRef(ResourceKind.RELATIONSHIP, link.id)
                    ):
                        continue
                    if len(adjacent) - before == MAX_CANDIDATES:
                        raise WorkManagerError(
                            ErrorCode.TRAVERSAL_LIMIT_EXCEEDED,
                            "Relationship evaluation exceeds the exact candidate limit",
                        )
                    adjacent.append(link)
        for link in sorted(adjacent, key=lambda value: (value.kind.value, value.id)):
            peer = link.target if link.source == current else link.source
            if step >= depth and peer not in visited:
                diagnostics.add("depth_limit")
                continue
            if peer not in visited and len(visited) - 1 >= nodes:
                diagnostics.add("node_limit")
                continue
            if link.id not in links and len(links) >= edges:
                diagnostics.add("relationship_limit")
                continue
            if step >= depth:
                continue
            links[link.id] = link
            if peer in visited:
                continue
            visited[peer] = TraversalNode(peer, step + 1)
            prior = route[current]
            route[peer] = RelationshipPath(
                peer, (*prior.resources, peer), (*prior.relationship_ids, link.id)
            )
            queue.append(peer)
    return RelationshipTraversalResult(
        root,
        tuple(value for ref, value in visited.items() if ref != root),
        tuple(links.values()),
        tuple(value for ref, value in route.items() if ref != root) if paths else (),
        bool(diagnostics),
        tuple(sorted(diagnostics)),
    )


@dataclass(slots=True)
class NavigationDiscovery:
    _storage: Storage
    _queries: DiscoveryQueries

    def query_work_hierarchy(
        self,
        workspace_id: UUID,
        root_id: UUID | None = None,
        query: Spec | None = None,
        *,
        relation: HierarchyScope = "descendants",
        max_depth: int = MAX_TRAVERSAL_DEPTH,
        page_size: int | None = None,
        cursor: str | None = None,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        scope = validate(ID, workspace_id)
        root = validate(ID, root_id) if root_id is not None else None
        kind, depth = validate(_HIERARCHY, relation), validate(_DEPTH, max_depth)
        spec = _only_work(query)
        if kind in {"roots", "leaves"}:
            field = "root" if kind == "roots" else "structural_leaf"
            spec = replace(
                spec,
                where=QueryAll(
                    (spec.where, QueryPredicate(field, QueryOperator.EQ, True))
                ),
            )
        return self._scoped_work(
            scope,
            spec,
            page_size,
            cursor,
            as_of,
            context,
            {
                "relation": kind,
                "root": str(root) if root is not None else None,
                "depth": depth,
            },
            hierarchy=(root, kind, depth),
        )

    def query_project_work(
        self,
        workspace_id: UUID,
        project_id: UUID,
        query: Spec | None = None,
        *,
        max_depth: int = MAX_TRAVERSAL_DEPTH,
        page_size: int | None = None,
        cursor: str | None = None,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        return self.query_work_hierarchy(
            workspace_id,
            project_id,
            query,
            relation="project",
            max_depth=max_depth,
            page_size=page_size,
            cursor=cursor,
            as_of=as_of,
            context=context,
        )

    def query_collection_work(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: Spec | None = None,
        *,
        include_nested: bool = False,
        max_depth: int = MAX_TRAVERSAL_DEPTH,
        page_size: int | None = None,
        cursor: str | None = None,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        scope, root = validate(ID, workspace_id), validate(ID, collection_id)
        depth = validate(_DEPTH, max_depth)
        return self._scoped_work(
            scope,
            _only_work(query),
            page_size,
            cursor,
            as_of,
            context,
            {"collection": str(root), "nested": include_nested, "depth": depth},
            collection=(root, include_nested, depth),
        )

    def _scoped_work(
        self,
        scope: UUID,
        spec: QuerySpec,
        page_size: int | None,
        cursor: str | None,
        as_of: datetime | None,
        context: CallerContext | None,
        scope_document: JsonObject,
        *,
        hierarchy: tuple[UUID | None, HierarchyScope, int] | None = None,
        collection: tuple[UUID, bool, int] | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        size, after, at = execution(page_size, cursor, as_of)
        ctx = caller_context(context)
        with self._storage.transaction() as repo:
            run = bound_session(
                repo,
                scope,
                ctx,
                {"query": query_document(spec), "scope": scope_document},
                at,
                after,
                bind_history_visibility=True,
            )
            view = DiscoveryView(repo, scope, spec.visibility)
            identifiers = None
            if hierarchy is not None:
                root, relation, depth = hierarchy
                identifiers = _scoped_ids(
                    view, root, relation, depth, relation == "project"
                )
            if collection is not None:
                identifiers = _collection_ids(view, *collection)
            matched = matching(
                repo, view, spec, run.evaluated_at, identifiers=identifiers
            )
            if not spec.sort and identifiers is not None:
                table = {value.record.target.id: value for value in matched}
                records = [
                    table[identifier].record
                    for identifier in identifiers
                    if identifier in table
                ]
            else:
                records = [value.record for value in sort_matches(matched, spec)]
            return replace(
                page_items(records, run, size, lambda value: value.target.id.hex),
                scope=scope_document,
            )

    def get_ancestor_context(
        self, workspace_id: UUID, work_item_id: UUID, *, max_depth: int = 5
    ) -> QueryPage[DiscoveryRecord]:
        return self.query_work_hierarchy(
            workspace_id, work_item_id, relation="ancestors", max_depth=max_depth
        )

    def get_descendant_context(
        self, workspace_id: UUID, work_item_id: UUID, *, max_depth: int = 5
    ) -> QueryPage[DiscoveryRecord]:
        return self.query_work_hierarchy(
            workspace_id, work_item_id, relation="descendants", max_depth=max_depth
        )

    def traverse_relationships(
        self,
        workspace_id: UUID,
        root: ResourceRef | HistoryTarget,
        request: RelationshipTraversalInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> RelationshipTraversalResult:
        scope, ref = validate(ID, workspace_id), history_target(root)
        try:
            data = _TRAVERSAL.validate_python(request or {})
        except ValidationError as exc:
            raise WorkManagerError(
                ErrorCode.INVALID_TRAVERSAL, "Invalid relationship traversal parameters"
            ) from exc
        mode = DiscoveryVisibility(data.get("visibility", "available"))
        kinds = tuple(
            dict.fromkeys(
                RelationshipKind(value)
                for value in data.get("relationship_kinds", ["depends_on"])
            )
        )
        ctx = caller_context(context)
        with self._storage.transaction() as repo:
            bound_session(repo, scope, ctx, {"traversal": ref.kind.value}, None, None)
            return traverse(
                DiscoveryView(repo, scope, mode),
                ref,
                kinds,
                RelationshipDirection(data.get("direction", "outgoing")),
                data.get("maximum_depth", 3),
                data.get("maximum_nodes", 100),
                data.get("maximum_edges", 150),
                data.get("include_paths", False),
            )

    def query_related_resources(
        self,
        workspace_id: UUID,
        root: ResourceRef | HistoryTarget,
        request: RelationshipTraversalInput | None = None,
    ) -> RelationshipTraversalResult:
        return self.traverse_relationships(
            workspace_id,
            root,
            {
                "relationship_kinds": [
                    "relates_to",
                    "documents",
                    "produced_by",
                    "informs",
                    "applies_to",
                ],
                "direction": "both",
                "maximum_depth": 1,
                **(request or {}),
            },
        )

    def query_prerequisites(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: RelationshipTraversalInput | None = None,
    ) -> RelationshipTraversalResult:
        return self.traverse_relationships(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, work_item_id),
            {
                "maximum_depth": 1,
                **(request or {}),
                "direction": "outgoing",
                "relationship_kinds": ["depends_on"],
            },
        )

    def query_dependents(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: RelationshipTraversalInput | None = None,
    ) -> RelationshipTraversalResult:
        return self.traverse_relationships(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, work_item_id),
            {
                "maximum_depth": 1,
                **(request or {}),
                "direction": "incoming",
                "relationship_kinds": ["depends_on"],
            },
        )

    def query_ready_work(
        self,
        workspace_id: UUID,
        query: Spec | None = None,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        as_of: datetime | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        spec = _only_work(query)
        scoped = replace(
            spec,
            where=QueryAll(
                (spec.where, QueryPredicate("ready", QueryOperator.EQ, True))
            ),
        )
        return self._queries.query_resources(
            workspace_id, scoped, page_size=page_size, cursor=cursor, as_of=as_of
        )

    def query_blocked_work(
        self,
        workspace_id: UUID,
        query: Spec | None = None,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        as_of: datetime | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        spec = _only_work(query)
        scoped = replace(
            spec,
            where=QueryAll(
                (spec.where, QueryPredicate("ready", QueryOperator.EQ, False))
            ),
        )
        return self._queries.query_resources(
            workspace_id, scoped, page_size=page_size, cursor=cursor, as_of=as_of
        )
