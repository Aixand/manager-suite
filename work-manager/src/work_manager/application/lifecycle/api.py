"""Typed bindings for lifecycle operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.lifecycle.admin import LifecycleAdministration
from work_manager.application.lifecycle.operations import LifecycleOperations
from work_manager.application.lifecycle.queries import LifecycleQueries
from work_manager.delegation import Methods


def _queries(ctx: ServiceContext) -> LifecycleQueries:
    return LifecycleQueries(ctx.storage)


queries = Methods(_queries)
list_allowed_transitions = queries(LifecycleQueries.list_allowed_transitions)
list_lifecycle_history = queries(LifecycleQueries.list_lifecycle_history)
get_last_lifecycle_transition = queries(LifecycleQueries.get_last_lifecycle_transition)
get_child_lifecycle_summary = queries(LifecycleQueries.get_child_lifecycle_summary)
get_descendant_lifecycle_summary = queries(
    LifecycleQueries.get_descendant_lifecycle_summary
)
get_completion_summary = queries(LifecycleQueries.get_completion_summary)
get_workspace_lifecycle_summary = queries(
    LifecycleQueries.get_workspace_lifecycle_summary
)
get_collection_lifecycle_summary = queries(
    LifecycleQueries.get_collection_lifecycle_summary
)
get_lifecycle_context = queries(LifecycleQueries.get_lifecycle_context)
list_pending_work = queries(LifecycleQueries.list_pending_work)
list_active_work = queries(LifecycleQueries.list_active_work)
list_completed_work = queries(LifecycleQueries.list_completed_work)
list_cancelled_work = queries(LifecycleQueries.list_cancelled_work)
list_paused_work = queries(LifecycleQueries.list_paused_work)


def _operations(ctx: ServiceContext) -> LifecycleOperations:
    return LifecycleOperations(ctx.storage, ctx.max_batch_size)


operations = Methods(_operations)
transition_work_item = operations(LifecycleOperations.transition_work_item)
start_work_item = operations(LifecycleOperations.start_work_item)
pause_work_item = operations(LifecycleOperations.pause_work_item)
resume_work_item = operations(LifecycleOperations.resume_work_item)
complete_work_item = operations(LifecycleOperations.complete_work_item)
cancel_work_item = operations(LifecycleOperations.cancel_work_item)
reopen_work_item = operations(LifecycleOperations.reopen_work_item)
bulk_transition_work_items = operations(LifecycleOperations.bulk_transition_work_items)
bulk_complete_work_items = operations(LifecycleOperations.bulk_complete_work_items)
bulk_cancel_work_items = operations(LifecycleOperations.bulk_cancel_work_items)
bulk_reopen_work_items = operations(LifecycleOperations.bulk_reopen_work_items)
migrate_status_references = operations(LifecycleOperations.migrate_status_references)


def _admin(ctx: ServiceContext) -> LifecycleAdministration:
    return LifecycleAdministration(ctx.storage)


admin = Methods(_admin)
create_status_definition = admin(LifecycleAdministration.create_status_definition)
get_status_definition = admin(LifecycleAdministration.get_status_definition)
list_status_definitions = admin(LifecycleAdministration.list_status_definitions)
update_status_definition = admin(LifecycleAdministration.update_status_definition)
deactivate_status_definition = admin(
    LifecycleAdministration.deactivate_status_definition
)
reactivate_status_definition = admin(
    LifecycleAdministration.reactivate_status_definition
)
create_status_transition = admin(LifecycleAdministration.create_status_transition)
get_status_transition = admin(LifecycleAdministration.get_status_transition)
list_status_transitions = admin(LifecycleAdministration.list_status_transitions)
update_status_transition = admin(LifecycleAdministration.update_status_transition)
remove_status_transition = admin(LifecycleAdministration.remove_status_transition)
get_workspace_lifecycle = admin(LifecycleAdministration.get_workspace_lifecycle)
set_workspace_transition_mode = admin(
    LifecycleAdministration.set_workspace_transition_mode
)
set_workspace_lifecycle_defaults = admin(
    LifecycleAdministration.set_workspace_lifecycle_defaults
)
