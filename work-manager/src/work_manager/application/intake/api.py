"""Typed bindings for intake operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.intake.creation import IntakeCaptureOperations
from work_manager.application.intake.mutations import IntakeMutationOperations
from work_manager.application.intake.queries import IntakeQueries
from work_manager.application.intake.relationships import IntakeOperations
from work_manager.delegation import Methods


def _relationships(ctx: ServiceContext) -> IntakeOperations:
    return IntakeOperations(ctx.storage)


relationships = Methods(_relationships)
mark_duplicate = relationships(IntakeOperations.mark_duplicate)
supersede_work_item = relationships(IntakeOperations.supersede_work_item)
unmark_duplicate = relationships(IntakeOperations.unmark_duplicate)
remove_supersession = relationships(IntakeOperations.remove_supersession)


def _mutations(ctx: ServiceContext) -> IntakeMutationOperations:
    return IntakeMutationOperations(ctx.storage, ctx.max_batch_size)


mutations = Methods(_mutations)
refine_work_item = mutations(IntakeMutationOperations.refine_work_item)
triage_work_item = mutations(IntakeMutationOperations.triage_work_item)
set_work_maturity = mutations(IntakeMutationOperations.set_work_maturity)
set_work_disposition = mutations(IntakeMutationOperations.set_work_disposition)
return_to_inbox = mutations(IntakeMutationOperations.return_to_inbox)
move_to_backlog = mutations(IntakeMutationOperations.move_to_backlog)
defer_work_item = mutations(IntakeMutationOperations.defer_work_item)
resume_deferred_work = mutations(IntakeMutationOperations.resume_deferred_work)
select_work_item = mutations(IntakeMutationOperations.select_work_item)
unselect_work_item = mutations(IntakeMutationOperations.unselect_work_item)
bulk_triage = mutations(IntakeMutationOperations.bulk_triage)
bulk_set_disposition = mutations(IntakeMutationOperations.bulk_set_disposition)


def _creation(ctx: ServiceContext) -> IntakeCaptureOperations:
    return IntakeCaptureOperations(ctx.storage, ctx.max_batch_size)


creation = Methods(_creation)
quick_capture = creation(IntakeCaptureOperations.quick_capture)
capture_discovered_work = creation(IntakeCaptureOperations.capture_discovered_work)
create_follow_up_work = creation(IntakeCaptureOperations.create_follow_up_work)
bulk_capture = creation(IntakeCaptureOperations.bulk_capture)
decompose_work_item = creation(IntakeCaptureOperations.decompose_work_item)


def _queries(ctx: ServiceContext) -> IntakeQueries:
    return IntakeQueries(ctx.storage)


queries = Methods(_queries)
list_inbox = queries(IntakeQueries.list_inbox)
count_inbox = queries(IntakeQueries.count_inbox)
list_backlog = queries(IntakeQueries.list_backlog)
count_backlog = queries(IntakeQueries.count_backlog)
list_deferred_work = queries(IntakeQueries.list_deferred_work)
list_selected_work = queries(IntakeQueries.list_selected_work)
list_discovered_work = queries(IntakeQueries.list_discovered_work)
list_follow_up_work = queries(IntakeQueries.list_follow_up_work)
list_deferred_work_due_for_review = queries(
    IntakeQueries.list_deferred_work_due_for_review
)
get_intake_summary = queries(IntakeQueries.get_intake_summary)
get_intake_context = queries(IntakeQueries.get_intake_context)
get_duplicate_target = queries(IntakeQueries.get_duplicate_target)
list_duplicates = queries(IntakeQueries.list_duplicates)
list_duplicate_history = queries(IntakeQueries.list_duplicate_history)
