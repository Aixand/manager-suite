"""Typed bindings for recurrences operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.recurrences.operations import RecurrenceOperations
from work_manager.delegation import Methods


def _operations(ctx: ServiceContext) -> RecurrenceOperations:
    return RecurrenceOperations(ctx.storage)


operations = Methods(_operations)
create_recurrence = operations(RecurrenceOperations.create_recurrence)
get_recurrence = operations(RecurrenceOperations.get_recurrence)
list_recurrences = operations(RecurrenceOperations.list_recurrences)
update_recurrence = operations(RecurrenceOperations.update_recurrence)
pause_recurrence = operations(RecurrenceOperations.pause_recurrence)
resume_recurrence = operations(RecurrenceOperations.resume_recurrence)
retire_recurrence = operations(RecurrenceOperations.retire_recurrence)
preview_recurrence_occurrences = operations(
    RecurrenceOperations.preview_recurrence_occurrences
)
list_due_recurrences = operations(RecurrenceOperations.list_due_recurrences)
materialize_recurrence_occurrence = operations(
    RecurrenceOperations.materialize_recurrence_occurrence
)
skip_recurrence_occurrence = operations(RecurrenceOperations.skip_recurrence_occurrence)
materialize_due_occurrences = operations(
    RecurrenceOperations.materialize_due_occurrences
)
list_recurrence_occurrences = operations(
    RecurrenceOperations.list_recurrence_occurrences
)
get_recurrence_context = operations(RecurrenceOperations.get_recurrence_context)
