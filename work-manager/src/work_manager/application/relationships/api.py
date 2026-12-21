"""Typed bindings for relationships operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.relationships.blockers import WorkBlockerOperations
from work_manager.application.relationships.coordination import CoordinationOperations
from work_manager.application.relationships.dependency_graph import (
    DependencyGraphOperations,
)
from work_manager.application.relationships.dependency_impact import (
    DependencyImpactOperations,
)
from work_manager.application.relationships.operations import RelationshipOperations
from work_manager.delegation import Methods


def _dependency_impact(ctx: ServiceContext) -> DependencyImpactOperations:
    return DependencyImpactOperations(ctx.storage)


dependency_impact = Methods(_dependency_impact)
get_dependency_impact = dependency_impact(
    DependencyImpactOperations.get_dependency_impact
)
preview_dependency_change = dependency_impact(
    DependencyImpactOperations.preview_dependency_change
)


def _dependency_graph(ctx: ServiceContext) -> DependencyGraphOperations:
    return DependencyGraphOperations(ctx.storage)


dependency_graph = Methods(_dependency_graph)
get_dependency_graph = dependency_graph(DependencyGraphOperations.get_dependency_graph)
list_transitive_prerequisites = dependency_graph(
    DependencyGraphOperations.list_transitive_prerequisites
)
list_transitive_dependents = dependency_graph(
    DependencyGraphOperations.list_transitive_dependents
)
get_dependency_paths = dependency_graph(DependencyGraphOperations.get_dependency_paths)
get_dependency_order = dependency_graph(DependencyGraphOperations.get_dependency_order)


def _coordination(ctx: ServiceContext) -> CoordinationOperations:
    return CoordinationOperations(ctx.storage)


coordination = Methods(_coordination)
list_prerequisites = coordination(CoordinationOperations.list_prerequisites)
list_dependents = coordination(CoordinationOperations.list_dependents)
list_direct_prerequisites = coordination(
    CoordinationOperations.list_direct_prerequisites
)
list_direct_dependents = coordination(CoordinationOperations.list_direct_dependents)
get_dependency_readiness = coordination(CoordinationOperations.get_dependency_readiness)
list_blockers = coordination(CoordinationOperations.list_blockers)
get_blocker_summary = coordination(CoordinationOperations.get_blocker_summary)
get_dependency_summary = coordination(CoordinationOperations.get_dependency_summary)
list_ready_work = coordination(CoordinationOperations.list_ready_work)
list_blocked_work = coordination(CoordinationOperations.list_blocked_work)
list_actionable_work = coordination(CoordinationOperations.list_actionable_work)
get_coordination_context = coordination(CoordinationOperations.get_coordination_context)


def _blockers(ctx: ServiceContext) -> WorkBlockerOperations:
    return WorkBlockerOperations(ctx.storage)


blockers = Methods(_blockers)
create_work_blocker = blockers(WorkBlockerOperations.create_work_blocker)
get_work_blocker = blockers(WorkBlockerOperations.get_work_blocker)
list_work_blockers = blockers(WorkBlockerOperations.list_work_blockers)
update_work_blocker = blockers(WorkBlockerOperations.update_work_blocker)
resolve_work_blocker = blockers(WorkBlockerOperations.resolve_work_blocker)
reopen_work_blocker = blockers(WorkBlockerOperations.reopen_work_blocker)


def _operations(ctx: ServiceContext) -> RelationshipOperations:
    return RelationshipOperations(ctx.storage, ctx.max_batch_size)


operations = Methods(_operations)
create_relationship = operations(RelationshipOperations.create_relationship)
get_relationship = operations(RelationshipOperations.get_relationship)
get_dependency = operations(RelationshipOperations.get_dependency)
list_relationships = operations(RelationshipOperations.list_relationships)
list_related_work = operations(RelationshipOperations.list_related_work)
update_relationship = operations(RelationshipOperations.update_relationship)
remove_relationship = operations(RelationshipOperations.remove_relationship)
remove_dependency = operations(RelationshipOperations.remove_dependency)
restore_relationship = operations(RelationshipOperations.restore_relationship)
add_dependency = operations(RelationshipOperations.add_dependency)
replace_dependency = operations(RelationshipOperations.replace_dependency)
bulk_create_relationships = operations(RelationshipOperations.bulk_create_relationships)
bulk_add_dependencies = operations(RelationshipOperations.bulk_add_dependencies)
bulk_remove_relationships = operations(RelationshipOperations.bulk_remove_relationships)
bulk_remove_dependencies = operations(RelationshipOperations.bulk_remove_dependencies)
