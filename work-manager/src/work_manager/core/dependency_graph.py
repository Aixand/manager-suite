from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from typing import TypeVar
from uuid import UUID

from work_manager.core.relationships import RelationshipDirection
from work_manager.core.work import WorkItem


@dataclass(frozen=True, slots=True)
class RelationshipEdge:
    id: UUID
    source_id: UUID
    target_id: UUID


NodeT = TypeVar("NodeT", UUID, str)


def find_cycle(adjacency: Mapping[NodeT, Iterable[NodeT]]) -> tuple[NodeT, ...]:
    """Return a representative directed cycle without Python recursion."""
    visited: set[NodeT] = set()
    for start in sorted(adjacency):
        if start in visited:
            continue
        stack: list[tuple[NodeT, Iterator[NodeT]]] = [(start, iter(adjacency[start]))]
        active = {start: 0}
        while stack:
            current, neighbors = stack[-1]
            neighbor = next(neighbors, None)
            if neighbor is None:
                stack.pop()
                del active[current]
                visited.add(current)
            elif neighbor in active:
                return (*[node for node, _ in stack[active[neighbor] :]], neighbor)
            elif neighbor not in visited:
                active[neighbor] = len(stack)
                stack.append((neighbor, iter(adjacency.get(neighbor, ()))))
    return ()


def find_path(
    adjacency: Mapping[UUID, Iterable[UUID]],
    start: UUID,
    destination: UUID,
) -> tuple[UUID, ...]:
    """Return one shortest path, choosing neighbors in the supplied order."""
    pending = deque([start])
    parents: dict[UUID, UUID | None] = {start: None}
    while pending:
        current = pending.popleft()
        if current == destination:
            path: list[UUID] = []
            step: UUID | None = current
            while step is not None:
                path.append(step)
                step = parents[step]
            return tuple(reversed(path))
        for neighbor in adjacency.get(current, ()):
            if neighbor not in parents:
                parents[neighbor] = current
                pending.append(neighbor)
    return ()


def endpoint_adjacency(edges: Iterable[RelationshipEdge]) -> dict[UUID, list[UUID]]:
    result: dict[UUID, list[UUID]] = {}
    for edge in edges:
        result.setdefault(edge.source_id, []).append(edge.target_id)
    for neighbors in result.values():
        neighbors.sort()
    return result


@dataclass(frozen=True, slots=True, kw_only=True)
class GraphLimits:
    max_depth: int = 20
    max_nodes: int = 200
    max_edges: int = 500


@dataclass(frozen=True, slots=True)
class GraphSlice:
    depths: dict[UUID, int]
    edges: tuple[RelationshipEdge, ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class DependencyNode:
    work_item: WorkItem
    depth: int

    @property
    def work_item_id(self) -> UUID:
        return self.work_item.id


@dataclass(frozen=True, slots=True)
class DependencyGraph:
    root_id: UUID
    direction: RelationshipDirection
    nodes: tuple[DependencyNode, ...]
    edges: tuple[RelationshipEdge, ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class DependencyPaths:
    source_id: UUID
    target_id: UUID
    paths: tuple[tuple[UUID, ...], ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class DependencyOrder:
    ordered_work_item_ids: tuple[UUID, ...]
    dependency_layers: tuple[tuple[UUID, ...], ...]
    external_prerequisites: tuple[UUID, ...]
    unsatisfied_external_prerequisites: tuple[UUID, ...]


def neighbors(
    edges: Iterable[RelationshipEdge],
    direction: RelationshipDirection,
) -> dict[UUID, list[tuple[UUID, RelationshipEdge]]]:
    adjacency: dict[UUID, list[tuple[UUID, RelationshipEdge]]] = {}
    for edge in edges:
        if direction is not RelationshipDirection.INCOMING:
            adjacency.setdefault(edge.source_id, []).append((edge.target_id, edge))
        if direction is not RelationshipDirection.OUTGOING:
            adjacency.setdefault(edge.target_id, []).append((edge.source_id, edge))
    for linked in adjacency.values():
        linked.sort(key=lambda pair: (pair[0], pair[1].id))
    return adjacency


def bounded_graph(
    edges: Iterable[RelationshipEdge],
    root_id: UUID,
    direction: RelationshipDirection,
    limits: GraphLimits,
) -> GraphSlice:
    adjacency = neighbors(edges, direction)
    depths = {root_id: 0}
    pending = deque([root_id])
    kept: dict[UUID, RelationshipEdge] = {}
    truncated = False
    while pending:
        current = pending.popleft()
        for neighbor, edge in adjacency.get(current, ()):
            if edge.id in kept:
                continue
            if len(kept) == limits.max_edges:
                return GraphSlice(depths, tuple(kept.values()), True)
            if neighbor not in depths:
                if (
                    depths[current] >= limits.max_depth
                    or len(depths) >= limits.max_nodes
                ):
                    truncated = True
                    continue
                depths[neighbor] = depths[current] + 1
                pending.append(neighbor)
            kept[edge.id] = edge
    return GraphSlice(depths, tuple(kept.values()), truncated)


def reachable(
    adjacency: Mapping[UUID, Iterable[UUID]],
    roots: Iterable[UUID],
) -> set[UUID]:
    found = set(roots)
    pending = deque(found)
    while pending:
        for neighbor in adjacency.get(pending.popleft(), ()):
            if neighbor not in found:
                found.add(neighbor)
                pending.append(neighbor)
    return found


def _prerequisites(
    nodes: set[UUID],
    edges: Iterable[RelationshipEdge],
) -> tuple[dict[UUID, int], dict[UUID, list[UUID]]]:
    prerequisite_counts = dict.fromkeys(nodes, 0)
    dependents: dict[UUID, list[UUID]] = {}
    for edge in edges:
        if edge.source_id in nodes and edge.target_id in nodes:
            prerequisite_counts[edge.source_id] += 1
            dependents.setdefault(edge.target_id, []).append(edge.source_id)
    return prerequisite_counts, dependents


def dependency_layers(
    nodes: set[UUID],
    edges: Iterable[RelationshipEdge],
) -> tuple[tuple[UUID, ...], ...]:
    prerequisite_counts, dependents = _prerequisites(nodes, edges)
    layer = sorted(node for node, count in prerequisite_counts.items() if count == 0)
    layers: list[tuple[UUID, ...]] = []
    remaining = len(nodes)
    while layer:
        layers.append(tuple(layer))
        remaining -= len(layer)
        next_layer: list[UUID] = []
        for node in layer:
            for dependent in dependents.get(node, ()):
                prerequisite_counts[dependent] -= 1
                if prerequisite_counts[dependent] == 0:
                    next_layer.append(dependent)
        layer = sorted(next_layer)
    if remaining:
        raise ValueError("Cannot order a cyclic dependency graph")
    return tuple(layers)


def priority_dependency_order(
    nodes: set[UUID],
    edges: Iterable[RelationshipEdge],
    ranks: Mapping[UUID, int],
) -> tuple[UUID, ...]:
    counts, dependents = _prerequisites(nodes, edges)
    ready = [
        (-ranks[node], node) for node, remaining in counts.items() if remaining == 0
    ]
    heapify(ready)
    order: list[UUID] = []
    while ready:
        _, prerequisite = heappop(ready)
        order.append(prerequisite)
        for dependent in dependents.get(prerequisite, ()):
            counts[dependent] -= 1
            if counts[dependent] == 0:
                heappush(ready, (-ranks[dependent], dependent))
    if len(order) != len(nodes):
        raise ValueError("Cannot order a cyclic dependency graph")
    return tuple(order)


def bounded_paths(
    graph: GraphSlice,
    source_id: UUID,
    target_id: UUID,
    direction: RelationshipDirection,
    limits: GraphLimits,
    max_paths: int,
) -> DependencyPaths:
    if source_id == target_id:
        return DependencyPaths(source_id, target_id, ((source_id,),), False)
    if target_id not in graph.depths:
        return DependencyPaths(source_id, target_id, (), graph.truncated)

    links = neighbors(graph.edges, direction)
    inward: dict[UUID, list[UUID]] = {}
    for source, outgoing in links.items():
        for target, _ in outgoing:
            inward.setdefault(target, []).append(source)
    can_reach_target = reachable(inward, [target_id])
    path = [source_id]
    active = {source_id}
    stack = [iter(links.get(source_id, ()))]
    paths: list[tuple[UUID, ...]] = []
    truncated = graph.truncated
    expansions = 0
    while stack:
        neighbor = next(stack[-1], None)
        if neighbor is None:
            stack.pop()
            active.remove(path.pop())
            continue
        candidate, _ = neighbor
        if candidate in active or candidate not in can_reach_target:
            continue
        expansions += 1
        if expansions > limits.max_edges * (max_paths + 1):
            truncated = True
            break
        if len(path) > limits.max_depth:
            truncated = True
            continue
        if candidate == target_id:
            if len(paths) >= max_paths:
                truncated = True
                break
            paths.append((*path, candidate))
        else:
            active.add(candidate)
            path.append(candidate)
            stack.append(iter(links.get(candidate, ())))
    return DependencyPaths(source_id, target_id, tuple(paths), truncated)
