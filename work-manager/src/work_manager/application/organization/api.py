"""Typed bindings for organization operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.organization.navigation import HierarchyNavigation
from work_manager.application.organization.operations import OrganizationOperations
from work_manager.delegation import Methods


def _operations(ctx: ServiceContext) -> OrganizationOperations:
    return OrganizationOperations(ctx.storage)


operations = Methods(_operations)
create_collection = operations(OrganizationOperations.create_collection)
get_collection = operations(OrganizationOperations.get_collection)
list_collections = operations(OrganizationOperations.list_collections)
update_collection = operations(OrganizationOperations.update_collection)
move_collection = operations(OrganizationOperations.move_collection)
archive_collection = operations(OrganizationOperations.archive_collection)
unarchive_collection = operations(OrganizationOperations.unarchive_collection)
delete_collection = operations(OrganizationOperations.delete_collection)
restore_collection = operations(OrganizationOperations.restore_collection)
add_collection_member = operations(OrganizationOperations.add_collection_member)
remove_collection_member = operations(OrganizationOperations.remove_collection_member)
get_membership = operations(OrganizationOperations.get_membership)
list_collection_members = operations(OrganizationOperations.list_collection_members)
list_work_item_memberships = operations(
    OrganizationOperations.list_work_item_memberships
)
list_work_items_in_collection = operations(
    OrganizationOperations.list_work_items_in_collection
)
list_collections_for_work_item = operations(
    OrganizationOperations.list_collections_for_work_item
)
reorder_collection_member = operations(OrganizationOperations.reorder_collection_member)


def _navigation(ctx: ServiceContext) -> HierarchyNavigation:
    return HierarchyNavigation(ctx.storage)


navigation = Methods(_navigation)
get_parent = navigation(HierarchyNavigation.get_parent)
list_children = navigation(HierarchyNavigation.list_children)
list_root_work_items = navigation(HierarchyNavigation.list_root_work_items)
list_ancestors = navigation(HierarchyNavigation.list_ancestors)
list_descendants = navigation(HierarchyNavigation.list_descendants)
get_work_item_path = navigation(HierarchyNavigation.get_work_item_path)
get_work_tree = navigation(HierarchyNavigation.get_work_tree)
get_work_subtree = navigation(HierarchyNavigation.get_work_subtree)
count_children = navigation(HierarchyNavigation.count_children)
count_descendants = navigation(HierarchyNavigation.count_descendants)
get_parent_collection = navigation(HierarchyNavigation.get_parent_collection)
list_child_collections = navigation(HierarchyNavigation.list_child_collections)
list_collection_ancestors = navigation(HierarchyNavigation.list_collection_ancestors)
list_collection_descendants = navigation(
    HierarchyNavigation.list_collection_descendants
)
get_collection_tree = navigation(HierarchyNavigation.get_collection_tree)
get_organization_context = navigation(HierarchyNavigation.get_organization_context)
