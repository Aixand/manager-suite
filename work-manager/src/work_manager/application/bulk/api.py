"""Typed bindings for bulk operations on WorkManager."""

from work_manager.application.bulk.operations import BulkOperations
from work_manager.application.context import ServiceContext
from work_manager.delegation import Methods


def _operations(ctx: ServiceContext) -> BulkOperations:
    return BulkOperations(ctx.storage, ctx.max_batch_size)


operations = Methods(_operations)
resolve_bulk_targets = operations(BulkOperations.resolve_bulk_targets)
preview_bulk_operation = operations(BulkOperations.preview_bulk_operation)
preview_bulk_work_mutation = operations(BulkOperations.preview_bulk_work_mutation)
execute_bulk_operation = operations(BulkOperations.execute_bulk_operation)
bulk_mutate_work_items = operations(BulkOperations.bulk_mutate_work_items)
get_bulk_operation_context = operations(BulkOperations.get_bulk_operation_context)
bulk_select_work = operations(BulkOperations.bulk_select_work)
bulk_defer_work = operations(BulkOperations.bulk_defer_work)
bulk_move_work = operations(BulkOperations.bulk_move_work)
bulk_add_collection_memberships = operations(
    BulkOperations.bulk_add_collection_memberships
)
bulk_remove_collection_memberships = operations(
    BulkOperations.bulk_remove_collection_memberships
)
