from collections.abc import Callable
from typing import TypeVar

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.bulk.models import (
    BulkOperationContext,
    BulkOperationResult,
    BulkPreview,
)
from work_manager.application.discovery.saved_views import SavedView, SavedViewContext
from work_manager.application.discovery.validation import query_document
from work_manager.application.history.outputs import export_revision
from work_manager.application.outputs import export_activity
from work_manager.application.queries import Page
from work_manager.application.recurrences.models import (
    DueRecurrences,
    RecurrenceContext,
    RecurrenceDefinition,
    RecurrenceOccurrence,
)
from work_manager.application.templates.models import (
    TemplateContext,
    TemplateInstantiation,
    TemplatePlan,
    WorkTemplate,
)
from work_manager.application.validation import validate
from work_manager.core.history import field_change_document
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import JsonObject, JsonValue

_TEMPLATE = TypeAdapter(schema.WorkTemplate)
_PLAN = TypeAdapter(schema.TemplatePlan)
_INSTANTIATION = TypeAdapter(schema.TemplateInstantiation)
_RECURRENCE = TypeAdapter(schema.RecurrenceDefinition)
_OCCURRENCE = TypeAdapter(schema.RecurrenceOccurrence)
_DUE = TypeAdapter(schema.DueRecurrences)
_VIEW = TypeAdapter(schema.SavedView)
_PREVIEW = TypeAdapter(schema.BulkPreview)
_BULK = TypeAdapter(schema.BulkOperationResult)
_TEMPLATE_CONTEXT = TypeAdapter(schema.TemplateContext)
_RECURRENCE_CONTEXT = TypeAdapter(schema.RecurrenceContext)
_VIEW_CONTEXT = TypeAdapter(schema.SavedViewContext)
_BULK_CONTEXT = TypeAdapter(schema.BulkOperationContext)
T = TypeVar("T")


def export_work_template(value: WorkTemplate) -> schema.WorkTemplate:
    return validate(_TEMPLATE, structured_document(value))


def export_template_plan(value: TemplatePlan) -> schema.TemplatePlan:
    return validate(_PLAN, structured_document(value))


def export_template_instantiation(
    value: TemplateInstantiation,
) -> schema.TemplateInstantiation:
    return validate(_INSTANTIATION, structured_document(value))


def export_recurrence(value: RecurrenceDefinition) -> schema.RecurrenceDefinition:
    return validate(_RECURRENCE, structured_document(value))


def export_recurrence_occurrence(
    value: RecurrenceOccurrence,
) -> schema.RecurrenceOccurrence:
    return validate(_OCCURRENCE, structured_document(value))


def export_due_recurrences(value: DueRecurrences) -> schema.DueRecurrences:
    return validate(_DUE, structured_document(value))


def export_saved_view(value: SavedView) -> schema.SavedView:
    return validate(_VIEW, structured_document(value))


def bulk_document(value: BulkPreview | BulkOperationResult) -> JsonObject:
    document = structured_document(value)
    results: list[JsonValue] = []
    for result in value.results:
        row = structured_document(result)
        row["changes"] = [field_change_document(change) for change in result.changes]
        results.append(row)
    document["results"] = results
    return document


def export_bulk_preview(value: BulkPreview) -> schema.BulkPreview:
    return validate(_PREVIEW, bulk_document(value))


def export_bulk_operation(value: BulkOperationResult) -> schema.BulkOperationResult:
    return validate(_BULK, bulk_document(value))


def _page_document(page: Page[T], exporter: Callable[[T], object]) -> JsonObject:
    return {
        "items": [structured_document(exporter(value)) for value in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
        "has_more": page.has_more,
    }


def export_template_context(value: TemplateContext) -> schema.TemplateContext:
    result = structured_document(value)
    result["recent_instantiations"] = _page_document(
        value.recent_instantiations, export_template_instantiation
    )
    result["revisions"] = _page_document(value.revisions, export_revision)
    result["truncated"] = value.truncated
    return validate(_TEMPLATE_CONTEXT, result)


def export_recurrence_context(value: RecurrenceContext) -> schema.RecurrenceContext:
    result = structured_document(value)
    result["recent_occurrences"] = _page_document(
        value.recent_occurrences, export_recurrence_occurrence
    )
    return validate(_RECURRENCE_CONTEXT, result)


def export_saved_view_context(value: SavedViewContext) -> schema.SavedViewContext:
    return validate(
        _VIEW_CONTEXT,
        {
            "view": structured_document(value.view),
            "query": query_document(value.query) if value.query is not None else None,
            "revisions": _page_document(value.revisions, export_revision),
            "diagnostics": list(value.diagnostics),
        },
    )


def export_bulk_operation_context(
    value: BulkOperationContext,
) -> schema.BulkOperationContext:
    return validate(
        _BULK_CONTEXT,
        {
            "operation": bulk_document(value.operation),
            "activity": _page_document(value.activity, export_activity),
        },
    )
