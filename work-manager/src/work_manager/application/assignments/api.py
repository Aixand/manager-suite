"""Typed bindings for assignments operations on WorkManager."""

from work_manager.application.assignments.actors import ActorOperations
from work_manager.application.assignments.batches import AssignmentBatches
from work_manager.application.assignments.context import AccountabilityContexts
from work_manager.application.assignments.operations import AssignmentOperations
from work_manager.application.assignments.queries import AccountabilityQueries
from work_manager.application.context import ServiceContext
from work_manager.delegation import Methods


def _context(ctx: ServiceContext) -> AccountabilityContexts:
    return AccountabilityContexts(ctx.storage)


context = Methods(_context)
get_actor_activity = context(AccountabilityContexts.get_actor_activity)
get_actor_context = context(AccountabilityContexts.get_actor_context)
get_actor_retirement_impact = context(
    AccountabilityContexts.get_actor_retirement_impact
)
get_work_accountability = context(AccountabilityContexts.get_work_accountability)
get_work_accountability_context = context(
    AccountabilityContexts.get_work_accountability_context
)
get_assignment_context = context(AccountabilityContexts.get_assignment_context)


def _queries(ctx: ServiceContext) -> AccountabilityQueries:
    return AccountabilityQueries(ctx.storage)


queries = Methods(_queries)
list_actor_work = queries(AccountabilityQueries.list_actor_work)
list_actor_work_details = queries(AccountabilityQueries.list_actor_work_details)
list_actor_owned_work = queries(AccountabilityQueries.list_actor_owned_work)
list_actor_assigned_work = queries(AccountabilityQueries.list_actor_assigned_work)
list_actor_review_work = queries(AccountabilityQueries.list_actor_review_work)
list_actor_approval_work = queries(AccountabilityQueries.list_actor_approval_work)
list_actor_watched_work = queries(AccountabilityQueries.list_actor_watched_work)
list_unassigned_work = queries(AccountabilityQueries.list_unassigned_work)
list_unowned_work = queries(AccountabilityQueries.list_unowned_work)
get_actor_workload = queries(AccountabilityQueries.get_actor_workload)
get_workspace_workload_summary = queries(
    AccountabilityQueries.get_workspace_workload_summary
)
get_project_workload_summary = queries(
    AccountabilityQueries.get_project_workload_summary
)
get_collection_workload_summary = queries(
    AccountabilityQueries.get_collection_workload_summary
)
list_accountability_issues = queries(AccountabilityQueries.list_accountability_issues)


def _batches(ctx: ServiceContext) -> AssignmentBatches:
    return AssignmentBatches(ctx.storage, ctx.max_batch_size)


batches = Methods(_batches)
bulk_create_assignments = batches(AssignmentBatches.bulk_create_assignments)
bulk_assign_work = batches(AssignmentBatches.bulk_assign_work)
bulk_end_assignments = batches(AssignmentBatches.bulk_end_assignments)
bulk_reassign_work = batches(AssignmentBatches.bulk_reassign_work)
bulk_set_work_owners = batches(AssignmentBatches.bulk_set_work_owners)


def _operations(ctx: ServiceContext) -> AssignmentOperations:
    return AssignmentOperations(ctx.storage)


operations = Methods(_operations)
create_assignment = operations(AssignmentOperations.create_assignment)
assign_work_item = operations(AssignmentOperations.assign_work_item)
get_assignment = operations(AssignmentOperations.get_assignment)
list_assignments = operations(AssignmentOperations.list_assignments)
list_active_assignments = operations(AssignmentOperations.list_active_assignments)
list_ended_assignments = operations(AssignmentOperations.list_ended_assignments)
list_assignment_history = operations(AssignmentOperations.list_assignment_history)
update_assignment = operations(AssignmentOperations.update_assignment)
end_assignment = operations(AssignmentOperations.end_assignment)
unassign_work_item = operations(AssignmentOperations.unassign_work_item)
get_work_owner = operations(AssignmentOperations.get_work_owner)
set_work_owner = operations(AssignmentOperations.set_work_owner)
clear_work_owner = operations(AssignmentOperations.clear_work_owner)
transfer_work_ownership = operations(AssignmentOperations.transfer_work_ownership)
list_work_assignees = operations(AssignmentOperations.list_work_assignees)
is_actor_assigned = operations(AssignmentOperations.is_actor_assigned)
reassign_work_responsibility = operations(
    AssignmentOperations.reassign_work_responsibility
)
get_reassignment_receipt = operations(AssignmentOperations.get_reassignment_receipt)
delegate_work = operations(AssignmentOperations.delegate_work)


def _actors(ctx: ServiceContext) -> ActorOperations:
    return ActorOperations(ctx.storage)


actors = Methods(_actors)
create_actor = actors(ActorOperations.create_actor)
get_actor = actors(ActorOperations.get_actor)
list_actors = actors(ActorOperations.list_actors)
update_actor = actors(ActorOperations.update_actor)
deactivate_actor = actors(ActorOperations.deactivate_actor)
reactivate_actor = actors(ActorOperations.reactivate_actor)
set_workspace_system_actor = actors(ActorOperations.set_workspace_system_actor)
add_actor_external_identity = actors(ActorOperations.add_actor_external_identity)
remove_actor_external_identity = actors(ActorOperations.remove_actor_external_identity)
resolve_actor_by_external_identity = actors(
    ActorOperations.resolve_actor_by_external_identity
)
list_actor_external_identities = actors(ActorOperations.list_actor_external_identities)
