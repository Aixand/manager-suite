from datetime import date
from typing import Annotated, Literal, NotRequired

from pydantic import BeforeValidator, ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager.application.validation import (
    Duration,
    EffortMinutes,
    Identifier,
    Metadata,
    Name,
    Pagination,
    PriorityInput,
    ProgressPercent,
    ProvenanceInput,
    Text,
    Timestamp,
    Version,
    WorkItemQueryInput,
)
from work_manager.core.planning import MAX_MINUTES

STRICT = ConfigDict(extra="forbid", strict=True)
PositiveMinutes = Annotated[int, Field(gt=0, le=MAX_MINUTES)]


def _normalize_date_literal(value: object) -> object:
    if isinstance(value, str) and len(value) == 10:
        return date.fromisoformat(value)
    return value


PlanningDate = Annotated[Timestamp | date, BeforeValidator(_normalize_date_literal)]
HierarchyAggregation = Literal["direct_children", "descendants", "leaf_descendants"]
DateField = Literal["planned_start", "planned_end", "due", "window"]
Horizon = Literal[
    "today",
    "current_week",
    "current_month",
    "next_7_days",
    "next_30_days",
    "custom_range",
]
CalendarKind = Literal[
    "planned_start",
    "planned_end",
    "due",
    "milestone",
    "deferral_review",
    "started",
    "completed",
    "cancelled",
    "status_changed",
]


@with_config(STRICT)
class PlanningPatch(TypedDict, total=False):
    priority: PriorityInput
    planned_start_at: Timestamp | None
    planned_end_at: Timestamp | None
    due_at: Timestamp | None
    estimated_minutes: EffortMinutes | None


@with_config(STRICT)
class CreateMilestone(TypedDict):
    title: Name
    description: NotRequired[Text]
    workspace_id: NotRequired[Identifier]
    parent_id: NotRequired[Identifier | None]
    planning: NotRequired[PlanningPatch]
    provenance: NotRequired[ProvenanceInput]
    metadata: NotRequired[Metadata]


@with_config(STRICT)
class PlanningEntry(TypedDict):
    work_item_id: Identifier
    expected_version: Version
    reason: NotRequired[Text]


@with_config(STRICT)
class PlanningPatchEntry(PlanningEntry):
    patch: PlanningPatch


@with_config(STRICT)
class SetPriorityEntry(PlanningEntry):
    priority: PriorityInput


@with_config(STRICT)
class SetDueEntry(PlanningEntry):
    due_at: Timestamp | None


@with_config(STRICT)
class SetEstimateEntry(PlanningEntry):
    estimated_minutes: EffortMinutes | None


@with_config(STRICT)
class ReportProgressEntry(PlanningEntry):
    percent: ProgressPercent
    note: NotRequired[Text | None]


@with_config(STRICT)
class PlanningHistoryQuery(Pagination, total=False):
    latest_first: bool


@with_config(STRICT)
class CalendarQuery(Pagination, total=False):
    event_kinds: Annotated[list[CalendarKind], Field(min_length=1, max_length=9)]
    include_actual: bool


@with_config(STRICT)
class PlanningEvaluation(TypedDict, total=False):
    as_of: Timestamp
    due_soon_window: Duration


@with_config(STRICT)
class PlanningContextQuery(Pagination, total=False):
    include_archived: bool
    include_deleted: bool
    aggregation_scope: HierarchyAggregation
    max_depth: Annotated[int, Field(ge=1, le=200)]
    include_cancelled: bool


@with_config(STRICT)
class PlanningHorizonQuery(TypedDict):
    horizon: Horizon
    timezone: Name
    as_of: NotRequired[Timestamp]
    start: NotRequired[PlanningDate]
    end: NotRequired[PlanningDate]
    date_field: NotRequired[DateField]
    query: NotRequired[WorkItemQueryInput]


@with_config(STRICT)
class CalendarCommand(CalendarQuery):
    start: NotRequired[PlanningDate]
    end: NotRequired[PlanningDate]
    timezone: NotRequired[Name]
    query: NotRequired[WorkItemQueryInput]
