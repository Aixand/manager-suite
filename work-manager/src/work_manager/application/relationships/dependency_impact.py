from dataclasses import dataclass
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import Storage, WorkRepository
from work_manager.application.relationships.dependency_graph import (
    graph_limits,
    graph_nodes,
)
from work_manager.application.relationships.rules import (
    require_relationship,
    validate_new_link,
    validate_relationship_endpoints,
    validated_edges,
)
from work_manager.application.relationships.validation import (
    DependencyChange,
    DependencyGraphQueryInput,
)
from work_manager.application.validation import Identifier, validate
from work_manager.application.work.mutations import category
from work_manager.core.coordination import (
    BlockerReason,
    DependencyChangeKind,
    DependencyEffect,
    DependencyImpact,
    PrerequisiteOverride,
)
from work_manager.core.dependency_graph import GraphLimits, bounded_graph
from work_manager.core.relationships import RelationshipDirection, RelationshipKind
from work_manager.core.work import StatusCategory, WorkItem

_ID = TypeAdapter(Identifier)
_PREVIEW = TypeAdapter(DependencyChange)
_GRAPH = TypeAdapter(DependencyGraphQueryInput)
_KIND = RelationshipKind.DEPENDS_ON
_INCOMING = RelationshipDirection.INCOMING


def _impact_limits(query: DependencyGraphQueryInput | None) -> GraphLimits:
    data = validate(_GRAPH, {} if query is None else query)
    if data.get("direction", "incoming") != "incoming":
        raise WorkManagerError(
            ErrorCode.INVALID_GRAPH_QUERY, "Dependency impact follows dependents"
        )
    return graph_limits(data)


def _effect(
    repo: WorkRepository,
    scope: UUID,
    dependent: WorkItem,
    relationship_id: UUID | None,
    before: BlockerReason | None,
    after: BlockerReason | None,
    *,
    present_before: bool = True,
    present_after: bool = True,
) -> DependencyEffect:
    counts = repo.dependency_counts(scope, dependent.id)
    return DependencyEffect(
        dependent_id=dependent.id,
        relationship_id=relationship_id,
        lifecycle_category=category(repo, dependent),
        present_before=present_before,
        present_after=present_after,
        reason_before=before,
        reason_after=after,
        blocker_count_before=counts.total_blockers,
        blocker_count_after=counts.total_blockers
        - int(before is not None)
        + int(after is not None),
    )


def prerequisite_change_impact(
    repo: WorkRepository,
    scope: UUID,
    identifier: UUID,
    limits: GraphLimits,
    scenario: DependencyChangeKind | None = None,
    override: PrerequisiteOverride | None = None,
) -> DependencyImpact:
    require_work_item(repo, scope, identifier)
    edges = validated_edges(repo, scope, _KIND)
    graph = bounded_graph(edges, identifier, _INCOMING, limits)
    nodes = {node.work_item.id: node for node in graph_nodes(repo, scope, graph)}
    before = repo.prerequisite_issue(scope, identifier)
    after = (
        before
        if override is None
        else repo.prerequisite_issue(scope, identifier, override)
    )
    direct = tuple(
        _effect(repo, scope, nodes[edge.source_id].work_item, edge.id, before, after)
        for edge in graph.edges
        if edge.target_id == identifier
    )
    inspected = {entry.dependent_id for entry in direct} | {identifier}
    return DependencyImpact(
        identifier,
        scenario,
        direct,
        tuple(node for key, node in nodes.items() if key not in inspected),
        graph.truncated,
    )


def dependency_edge_impact(
    repo: WorkRepository,
    scope: UUID,
    dependent_id: UUID,
    prerequisite_id: UUID,
    limits: GraphLimits,
    *,
    adding: bool,
    relationship_id: UUID | None,
) -> DependencyImpact:
    dependent = require_work_item(repo, scope, dependent_id)
    prerequisite = require_work_item(repo, scope, prerequisite_id)
    current = repo.relationship_pair(scope, _KIND, dependent_id, prerequisite_id)
    active = current is not None and current.deleted_at is None
    if adding:
        validate_relationship_endpoints(
            repo, scope, _KIND, dependent_id, prerequisite_id
        )
        if not active:
            validate_new_link(repo, scope, _KIND, dependent_id, prerequisite_id)
    edges = validated_edges(repo, scope, _KIND)
    graph = bounded_graph(edges, dependent_id, _INCOMING, limits)
    issue = repo.prerequisite_issue(scope, prerequisite.id)
    effect = _effect(
        repo,
        scope,
        dependent,
        current.id if current else relationship_id,
        issue if active else None,
        issue if adding else None,
        present_before=active,
        present_after=adding,
    )
    return DependencyImpact(
        prerequisite_id,
        DependencyChangeKind.ADD_DEPENDENCY
        if adding
        else DependencyChangeKind.REMOVE_DEPENDENCY,
        (effect,),
        graph_nodes(repo, scope, graph)[1:],
        graph.truncated,
    )


@dataclass(slots=True)
class DependencyImpactOperations:
    _storage: Storage

    def get_dependency_impact(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: DependencyGraphQueryInput | None = None,
    ) -> DependencyImpact:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        limits = _impact_limits(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return prerequisite_change_impact(repo, scope, identifier, limits)

    def preview_dependency_change(
        self,
        workspace_id: UUID,
        change: DependencyChange,
        query: DependencyGraphQueryInput | None = None,
    ) -> DependencyImpact:
        scope = validate(_ID, workspace_id)
        data, limits = validate(_PREVIEW, change), _impact_limits(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if data["kind"] == "add_dependency":
                return dependency_edge_impact(
                    repo,
                    scope,
                    data["dependent_id"],
                    data["prerequisite_id"],
                    limits,
                    adding=True,
                    relationship_id=None,
                )
            if data["kind"] == "remove_dependency":
                value = require_relationship(
                    repo, scope, data["relationship_id"], dependencies_only=True
                )
                return dependency_edge_impact(
                    repo,
                    scope,
                    value.source.id,
                    value.target.id,
                    limits,
                    adding=False,
                    relationship_id=value.id,
                )
            item_id = data["work_item_id"]
            item = require_work_item(repo, scope, item_id)
            match data["kind"]:
                case "reopen_prerequisite":
                    if category(repo, item) is not StatusCategory.COMPLETED:
                        raise WorkManagerError(
                            ErrorCode.INVALID_SOURCE_STATUS,
                            "This preview requires a completed prerequisite",
                        )
                    override = PrerequisiteOverride(
                        category=StatusCategory(
                            data.get("destination_category", "pending")
                        )
                    )
                case "cancel_prerequisite":
                    if category(repo, item).terminal:
                        raise WorkManagerError(
                            ErrorCode.INVALID_SOURCE_STATUS,
                            "This preview requires an incomplete prerequisite",
                        )
                    override = PrerequisiteOverride(category=StatusCategory.CANCELLED)
                case "delete_prerequisite":
                    override = PrerequisiteOverride(deleted=True)
                case "supersede_prerequisite":
                    override = PrerequisiteOverride(superseded=True)
            return prerequisite_change_impact(
                repo,
                scope,
                item_id,
                limits,
                DependencyChangeKind(data["kind"]),
                override,
            )
