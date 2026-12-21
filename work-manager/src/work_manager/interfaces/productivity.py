from typing import Annotated, NotRequired

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.discovery.saved_views import ViewPresentation
from work_manager.application.discovery.validation import MetricInput, QuerySpecInput
from work_manager.application.outputs import (
    export_assignment,
    export_membership,
    export_relationship,
)
from work_manager.application.productivity_outputs import export_template_plan
from work_manager.application.recurrences.models import MAX_RECURRENCE_CATCH_UP
from work_manager.application.templates.cloning import ClonePreview
from work_manager.application.validation import Name, Text, Timestamp

_STRICT = ConfigDict(extra="forbid", strict=True)


@with_config(_STRICT)
class CloneReferenceDocument(TypedDict):
    internal_edges: list[schema.Relationship]
    external_dependencies: list[schema.Relationship]
    memberships: list[schema.Membership]
    assignments: list[schema.Assignment]
    criterion_sources: dict[str, list[schema.UUIDText]] | None
    metadata_keys: list[str]


@with_config(_STRICT)
class ClonePreviewDocument(TypedDict):
    plan: schema.TemplatePlan
    source_mapping: dict[str, schema.UUIDText]
    references: CloneReferenceDocument


@with_config(_STRICT)
class SettleOccurrence(TypedDict):
    scheduled_for: Timestamp
    as_of: NotRequired[Timestamp]


@with_config(_STRICT)
class SkipOccurrence(TypedDict):
    scheduled_for: Timestamp
    reason: Annotated[Text, Field(min_length=1, max_length=4000)]


@with_config(_STRICT)
class OccurrenceCatchUp(TypedDict, total=False):
    as_of: Timestamp
    limit: Annotated[int, Field(ge=1, le=MAX_RECURRENCE_CATCH_UP)]


@with_config(_STRICT)
class SavedViewAggregation(TypedDict, total=False):
    as_of: Timestamp
    group_by: Annotated[list[Name], Field(max_length=3)]
    metrics: Annotated[list[MetricInput], Field(min_length=1, max_length=12)]


@with_config(_STRICT)
class SavedViewValidation(TypedDict):
    filter: QuerySpecInput
    presentation: NotRequired[ViewPresentation]


@with_config(_STRICT)
class DuplicateSavedView(TypedDict, total=False):
    name: Name


def export_clone_preview(preview: ClonePreview) -> ClonePreviewDocument:
    refs = preview.references
    return {
        "plan": export_template_plan(preview.plan),
        "source_mapping": {
            key: str(value) for key, value in preview.source_mapping.items()
        },
        "references": {
            "internal_edges": [
                export_relationship(item) for item in refs.internal_edges
            ],
            "external_dependencies": [
                export_relationship(item) for item in refs.external_dependencies
            ],
            "memberships": [export_membership(item) for item in refs.memberships],
            "assignments": [export_assignment(item) for item in refs.assignments],
            "criterion_sources": {
                key: [str(part) for part in ids]
                for key, ids in refs.criterion_sources.items()
            }
            if refs.criterion_sources is not None
            else None,
            "metadata_keys": sorted(refs.metadata_keys),
        },
    }
