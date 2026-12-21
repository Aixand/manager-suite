from dataclasses import dataclass, replace
from typing import Annotated
from uuid import UUID

from pydantic import Field, TypeAdapter

from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import Storage, WorkItemStore, WorkRepository
from work_manager.application.relationships.rules import validated_edges
from work_manager.application.relationships.validation import (
    DependencyGraphQueryInput,
    DependencyPathQueryInput,
)
from work_manager.application.validation import Identifier, validate
from work_manager.core.dependency_graph import (
    DependencyGraph,
    DependencyNode,
    DependencyOrder,
    DependencyPaths,
    GraphLimits,
    GraphSlice,
    bounded_graph,
    bounded_paths,
    dependency_layers,
    endpoint_adjacency,
    priority_dependency_order,
    reachable,
)
from work_manager.core.planning import Priority
from work_manager.core.relationships import RelationshipDirection, RelationshipKind
from work_manager.core.work import WorkItem

_ID = TypeAdapter(Identifier)
_FLAG = TypeAdapter(bool)
_IDS = TypeAdapter(Annotated[list[Identifier], Field(min_length=1)])
_GRAPH = TypeAdapter(DependencyGraphQueryInput)
_PATH = TypeAdapter(DependencyPathQueryInput)


def graph_limits(query: DependencyGraphQueryInput) -> GraphLimits:
    return GraphLimits(
        max_depth=query.get("max_depth", 20),
        max_nodes=query.get("max_nodes", 200),
        max_edges=query.get("max_edges", 500),
    )


def graph_nodes(
    repo: WorkItemStore, scope: UUID, graph: GraphSlice
) -> tuple[DependencyNode, ...]:
    items = repo.work_items_by_ids(scope, tuple(graph.depths))
    for identifier in graph.depths:
        if identifier not in items:
            raise WorkManagerError(
                ErrorCode.DEPENDENCY_GRAPH_CORRUPTED,
                "Dependency graph references a missing work item",
                {"work_item_id": str(identifier)},
            )
    return tuple(
        DependencyNode(items[identifier], depth)
        for identifier, depth in graph.depths.items()
    )


def _graph_direction(
    query: DependencyGraphQueryInput,
    direction: RelationshipDirection | None,
) -> RelationshipDirection:
    choice = query.get("direction")
    if direction is not None and choice is not None and choice != direction.value:
        raise WorkManagerError(
            ErrorCode.INVALID_GRAPH_QUERY,
            "Graph direction conflicts with this operation",
        )
    return direction or RelationshipDirection(choice or "outgoing")


def _load_graph(
    repo: WorkRepository,
    scope: UUID,
    root_id: UUID,
    direction: RelationshipDirection,
    limits: GraphLimits,
) -> DependencyGraph:
    require_workspace(repo, scope)
    require_work_item(repo, scope, root_id)
    edges = validated_edges(repo, scope, RelationshipKind.DEPENDS_ON)
    result = bounded_graph(edges, root_id, direction, limits)
    return DependencyGraph(
        root_id,
        direction,
        graph_nodes(repo, scope, result),
        result.edges,
        result.truncated,
    )


@dataclass(slots=True)
class DependencyGraphOperations:
    _storage: Storage

    def get_dependency_graph(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: DependencyGraphQueryInput | None = None,
    ) -> DependencyGraph:
        return self._dependency_graph(workspace_id, work_item_id, query)

    def list_transitive_prerequisites(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: DependencyGraphQueryInput | None = None,
    ) -> DependencyGraph:
        graph = self._dependency_graph(
            workspace_id, work_item_id, query, direction=RelationshipDirection.OUTGOING
        )
        return replace(graph, nodes=graph.nodes[1:])

    def list_transitive_dependents(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: DependencyGraphQueryInput | None = None,
    ) -> DependencyGraph:
        graph = self._dependency_graph(
            workspace_id, work_item_id, query, direction=RelationshipDirection.INCOMING
        )
        return replace(graph, nodes=graph.nodes[1:])

    def _dependency_graph(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: DependencyGraphQueryInput | None,
        *,
        direction: RelationshipDirection | None = None,
    ) -> DependencyGraph:
        scope, root_id = validate(_ID, workspace_id), validate(_ID, work_item_id)
        data = validate(_GRAPH, {} if query is None else query)
        chosen = _graph_direction(data, direction)
        with self._storage.transaction() as repo:
            return _load_graph(repo, scope, root_id, chosen, graph_limits(data))

    def get_dependency_paths(
        self,
        workspace_id: UUID,
        source_id: UUID,
        target_id: UUID,
        query: DependencyPathQueryInput | None = None,
    ) -> DependencyPaths:
        scope = validate(_ID, workspace_id)
        start, end = validate(_ID, source_id), validate(_ID, target_id)
        data = validate(_PATH, {} if query is None else query)
        direction, limits = _graph_direction(data, None), graph_limits(data)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, start)
            require_work_item(repo, scope, end)
            edges = validated_edges(repo, scope, RelationshipKind.DEPENDS_ON)
            result = bounded_graph(edges, start, direction, limits)
            graph_nodes(repo, scope, result)
            return bounded_paths(
                result, start, end, direction, limits, data.get("max_paths", 20)
            )

    def get_dependency_order(
        self,
        workspace_id: UUID,
        work_item_ids: list[UUID],
        include_external_prerequisites: bool = False,
        *,
        priority_tiebreak: bool = False,
    ) -> DependencyOrder:
        scope = validate(_ID, workspace_id)
        identifiers = validate(_IDS, work_item_ids)
        include_external = validate(_FLAG, include_external_prerequisites)
        use_priority = validate(_FLAG, priority_tiebreak)
        selected = set(identifiers)
        if len(selected) != len(identifiers):
            raise WorkManagerError(
                ErrorCode.INVALID_GRAPH_QUERY, "Work item identifiers must be distinct"
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            edges = validated_edges(repo, scope, RelationshipKind.DEPENDS_ON)
            graph = reachable(endpoint_adjacency(edges), selected)
            items = repo.work_items_by_ids(scope, tuple(sorted(graph)))
            _check_order_nodes(repo, scope, selected, graph, items)
            layers = dependency_layers(graph, edges)
            order = tuple(identifier for layer in layers for identifier in layer)
            if use_priority:
                ranks = {
                    identifier: (
                        item.planning.priority if item.planning else Priority.NONE
                    ).importance
                    for identifier, item in items.items()
                }
                order = priority_dependency_order(graph, edges, ranks)
                layers = tuple(
                    tuple(
                        sorted(
                            layer,
                            key=lambda identifier: (-ranks[identifier], identifier),
                        )
                    )
                    for layer in layers
                )
            external = tuple(
                ident for layer in layers for ident in layer if ident not in selected
            )
            unsatisfied = repo.unsatisfied_prerequisite_ids(scope, external)
            missing = tuple(ident for ident in external if ident in unsatisfied)
            if not include_external:
                layers = tuple(
                    retained
                    for layer in layers
                    if (
                        retained := tuple(ident for ident in layer if ident in selected)
                    )
                )
                order = tuple(
                    identifier for identifier in order if identifier in selected
                )
            return DependencyOrder(order, layers, external, missing)


def _check_order_nodes(
    repo: WorkItemStore,
    scope: UUID,
    selected: set[UUID],
    graph: set[UUID],
    items: dict[UUID, WorkItem],
) -> None:
    for identifier in sorted(selected - items.keys()):
        require_work_item(repo, scope, identifier)
    invalid = sorted(graph - items.keys())
    if invalid:
        raise WorkManagerError(
            ErrorCode.DEPENDENCY_GRAPH_CORRUPTED,
            "Dependency graph references a missing work item",
            {"work_item_id": str(invalid[0])},
        )
