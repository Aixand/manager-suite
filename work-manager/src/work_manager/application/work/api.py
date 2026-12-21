"""Typed bindings for work operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.work.resources import WorkOperations
from work_manager.delegation import Methods


def _resources(ctx: ServiceContext) -> WorkOperations:
    return WorkOperations(ctx.storage)


resources = Methods(_resources)
initialize_storage = resources(WorkOperations.initialize_storage)
create_workspace = resources(WorkOperations.create_workspace)
get_workspace = resources(WorkOperations.get_workspace)
list_workspaces = resources(WorkOperations.list_workspaces)
get_workspace_defaults = resources(WorkOperations.get_workspace_defaults)
list_work_types = resources(WorkOperations.list_work_types)
update_workspace = resources(WorkOperations.update_workspace)
archive_workspace = resources(WorkOperations.archive_workspace)
unarchive_workspace = resources(WorkOperations.unarchive_workspace)
create_work_item = resources(WorkOperations.create_work_item)
create_child_work_item = resources(WorkOperations.create_child_work_item)
get_work_item = resources(WorkOperations.get_work_item)
list_work_items = resources(WorkOperations.list_work_items)
update_work_item = resources(WorkOperations.update_work_item)
archive_work_item = resources(WorkOperations.archive_work_item)
unarchive_work_item = resources(WorkOperations.unarchive_work_item)
delete_work_item = resources(WorkOperations.delete_work_item)
restore_work_item = resources(WorkOperations.restore_work_item)
move_work_item = resources(WorkOperations.move_work_item)
reorder_work_item = resources(WorkOperations.reorder_work_item)
list_leaf_work_items = resources(WorkOperations.list_leaf_work_items)
get_work_type = resources(WorkOperations.get_work_type)
resolve_work_type_by_key = resources(WorkOperations.resolve_work_type_by_key)
change_work_item_type = resources(WorkOperations.change_work_item_type)
classify_work_item = resources(WorkOperations.classify_work_item)
list_activity = resources(WorkOperations.list_activity)
