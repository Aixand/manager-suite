from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.outputs import export_work_item, page_document
from work_manager.application.planning.validation import (
    HierarchyAggregation,
    PlanningContextQuery,
    PlanningDate,
    PlanningEvaluation,
    PlanningPatchEntry,
    PositiveMinutes,
    ReportProgressEntry,
    SetDueEntry,
    SetEstimateEntry,
    SetPriorityEntry,
)
from work_manager.application.queries import PlanningConflictPage, PlanningContext
from work_manager.application.relationships.validation import DependencyGraphQueryInput
from work_manager.application.validation import (
    Duration,
    EffortMinutes,
    Pagination,
    PriorityInput,
    ProgressPercent,
    Text,
    Timestamp,
    WorkItemQueryInput,
)
from work_manager.core.outcome_documents import structured_document
from work_manager.interfaces.discovery import HISTORY, READ
from work_manager.interfaces.requests import BatchCommands, VersionInput

_STRICT = ConfigDict(extra="forbid", strict=True)
_CONTEXT = TypeAdapter(schema.PlanningContext)


class PlanningChange(VersionInput):
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class ChangePriority(PlanningChange):
    priority: PriorityInput


class ChangePlanningWindow(PlanningChange):
    planned_start_at: PlanningDate | None = None
    planned_end_at: PlanningDate | None = None
    timezone: str | None = None


class ChangeDueDate(PlanningChange):
    due_at: PlanningDate | None
    timezone: str | None = None


class ChangeEstimate(PlanningChange):
    estimated_minutes: EffortMinutes | None


class ActualEffortInput(VersionInput):
    minutes: EffortMinutes | None
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class AddEffortInput(VersionInput):
    minutes: PositiveMinutes
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class ReportProgressInput(VersionInput):
    percent: ProgressPercent
    note: Text | None = None
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class CorrectProgressInput(VersionInput):
    percent: ProgressPercent | None
    note: Text | None = None
    reason: Annotated[Text, Field(max_length=4000)] | None = None


@with_config(_STRICT)
class PlanningPatchBatch(TypedDict):
    action: Literal["update"]
    commands: BatchCommands[PlanningPatchEntry]


@with_config(_STRICT)
class PlanningPriorityBatch(TypedDict):
    action: Literal["set_priority"]
    commands: BatchCommands[SetPriorityEntry]


@with_config(_STRICT)
class PlanningDueDateBatch(TypedDict):
    action: Literal["set_due_date"]
    commands: BatchCommands[SetDueEntry]


@with_config(_STRICT)
class PlanningEstimateBatch(TypedDict):
    action: Literal["set_effort_estimate"]
    commands: BatchCommands[SetEstimateEntry]


@with_config(_STRICT)
class PlanningProgressBatch(TypedDict):
    action: Literal["report_progress"]
    commands: BatchCommands[ReportProgressEntry]


PlanningBatch = (
    PlanningPatchBatch
    | PlanningPriorityBatch
    | PlanningDueDateBatch
    | PlanningEstimateBatch
    | PlanningProgressBatch
)


@with_config(_STRICT)
class PlanningContextInput(PlanningContextQuery, PlanningEvaluation):
    pass


@with_config(_STRICT)
class PlanningSummaryInput(PlanningEvaluation):
    query: NotRequired[WorkItemQueryInput]
    include_cancelled: NotRequired[bool]


@with_config(_STRICT)
class ProjectPlanningSummaryInput(PlanningSummaryInput):
    aggregation_scope: NotRequired[HierarchyAggregation]


@with_config(_STRICT)
class PlanningDatesInput(PlanningEvaluation):
    query: NotRequired[WorkItemQueryInput]


@with_config(_STRICT)
class OverduePlanningInput(TypedDict, total=False):
    query: WorkItemQueryInput
    as_of: Timestamp


@with_config(_STRICT)
class UpcomingMilestonesInput(OverduePlanningInput):
    window: NotRequired[Duration]


@with_config(_STRICT)
class PlanningDateRangeInput(TypedDict):
    start: PlanningDate
    end: PlanningDate
    timezone: NotRequired[str]
    query: NotRequired[WorkItemQueryInput]


@with_config(_STRICT)
class PlanningConflictInput(TypedDict, total=False):
    query: Pagination
    transitive: bool
    graph: DependencyGraphQueryInput


def work_query_access(query: WorkItemQueryInput) -> frozenset[Capability]:
    if (
        query.get("archive_state", "active") != "active"
        or query.get("deletion_state", "active") != "active"
        or query.get("assignment_state", "active") != "active"
    ):
        return HISTORY
    return READ


def export_planning_context(value: PlanningContext) -> schema.PlanningContext:
    conflict_page = value.planning_conflicts
    return _CONTEXT.validate_python(
        {
            **structured_document(value),
            "work_item": export_work_item(value.work_item),
            "planning_conflicts": {
                **page_document(conflict_page, structured_document),
                "truncated": conflict_page.truncated
                if isinstance(conflict_page, PlanningConflictPage)
                else False,
            },
        }
    )
