from dataclasses import fields, is_dataclass
from datetime import datetime
from enum import StrEnum
from typing import cast
from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.history.context import (
    CorrelationContext,
    HistoricalContext,
    HistoryTimeline,
    HistoryTrace,
    ProvenanceTrace,
)
from work_manager.application.history.impact import ChangeImpact
from work_manager.application.history.restoration import RestorationPreview
from work_manager.application.history.summary import HistoryStorageSummary
from work_manager.application.outputs import activity_document
from work_manager.application.queries import Page
from work_manager.application.validation import validate
from work_manager.core.documents import timestamp
from work_manager.core.history import (
    FieldChange,
    HistoricalResourceState,
    HistoryCoverage,
    HistoryIntegrity,
    HistorySummary,
    Revision,
    RevisionComparison,
    field_change_document,
)
from work_manager.core.shared import ActivityEvent, JsonValue

_REVISION = TypeAdapter(schema.Revision)
_COMPARISON = TypeAdapter(schema.RevisionComparison)
_COVERAGE = TypeAdapter(schema.HistoryCoverage)
_STATE = TypeAdapter(schema.HistoricalResourceState)
_CONTEXT = TypeAdapter(schema.HistoricalContext)
_TIMELINE = TypeAdapter(schema.HistoryTimeline)
_TRACE = TypeAdapter(schema.HistoryTrace)
_PROVENANCE = TypeAdapter(schema.ProvenanceTrace)
_CORRELATION = TypeAdapter(schema.CorrelationContext)
_INTEGRITY = TypeAdapter(schema.HistoryIntegrity)
_SUMMARY = TypeAdapter(schema.HistorySummary)
_STORAGE = TypeAdapter(schema.HistoryStorageSummary)
_RESTORATION = TypeAdapter(schema.RestorationPreview)
_IMPACT = TypeAdapter(schema.ChangeImpact)


def _document(value: object) -> JsonValue:
    if isinstance(value, FieldChange):
        return field_change_document(value)
    if isinstance(value, ActivityEvent):
        return activity_document(value)
    if isinstance(value, datetime):
        return timestamp(value)
    if isinstance(value, (StrEnum, UUID)):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [
            _document(entry) for entry in cast(list[object] | tuple[object, ...], value)
        ]
    if isinstance(value, dict):
        return {
            key: _document(entry)
            for key, entry in cast(dict[str, object], value).items()
        }
    if is_dataclass(value) and not isinstance(value, type):
        data = {
            field.name: _document(getattr(value, field.name)) for field in fields(value)
        }
        if isinstance(value, Page):
            data["has_more"] = value.has_more
        if isinstance(value, RevisionComparison):
            data["changed_field_count"] = value.changed_field_count
        if isinstance(value, HistoryIntegrity):
            data["valid"] = value.valid
        return data
    raise TypeError(f"Unsupported history value {type(value).__name__}")


def export_revision(value: Revision) -> schema.Revision:
    return validate(_REVISION, _document(value))


def export_revision_comparison(value: RevisionComparison) -> schema.RevisionComparison:
    return validate(_COMPARISON, _document(value))


def export_history_coverage(value: HistoryCoverage) -> schema.HistoryCoverage:
    return validate(_COVERAGE, _document(value))


def export_historical_resource_state(
    value: HistoricalResourceState,
) -> schema.HistoricalResourceState:
    return validate(_STATE, _document(value))


def export_historical_context(value: HistoricalContext) -> schema.HistoricalContext:
    return validate(_CONTEXT, _document(value))


def export_history_timeline(value: HistoryTimeline) -> schema.HistoryTimeline:
    return validate(_TIMELINE, _document(value))


def export_history_trace(value: HistoryTrace) -> schema.HistoryTrace:
    return validate(_TRACE, _document(value))


def export_provenance_trace(value: ProvenanceTrace) -> schema.ProvenanceTrace:
    return validate(_PROVENANCE, _document(value))


def export_change_correlation_context(
    value: CorrelationContext,
) -> schema.CorrelationContext:
    return validate(_CORRELATION, _document(value))


def export_history_integrity(value: HistoryIntegrity) -> schema.HistoryIntegrity:
    return validate(_INTEGRITY, _document(value))


def export_history_summary(value: HistorySummary) -> schema.HistorySummary:
    return validate(_SUMMARY, _document(value))


def export_history_storage_summary(
    value: HistoryStorageSummary,
) -> schema.HistoryStorageSummary:
    return validate(_STORAGE, _document(value))


def export_restoration_preview(value: RestorationPreview) -> schema.RestorationPreview:
    return validate(_RESTORATION, _document(value))


def export_change_impact(value: ChangeImpact) -> schema.ChangeImpact:
    return validate(_IMPACT, _document(value))
