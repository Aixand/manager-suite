from dataclasses import dataclass
from datetime import datetime, time
from typing import Annotated, Literal, NotRequired
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.discovery.validation import STRICT
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.queries import Page
from work_manager.application.templates.models import (
    MAX_TEMPLATE_PARAMETERS,
    LocalKey,
    ParameterInput,
)
from work_manager.application.validation import (
    Identifier,
    Name,
    Pagination,
    Timestamp,
    Version,
)
from work_manager.core.recurrence import Frequency, RecurrenceRule

MAX_RECURRENCE_EPOCHS = 64
MAX_RECURRENCE_PERIODS = 20_000
MAX_RECURRENCE_WINDOW_DAYS = 366
MAX_RECURRENCE_LOOKAHEAD_DAYS = 366 * 12
MAX_RECURRENCE_PAGE = 100
MAX_RECURRENCE_CATCH_UP = 50
MAX_ACTIVE_RECURRENCES = 1000

Weekday = Literal[
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
]
WEEKDAYS: tuple[Weekday, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
ClockText = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
MaxCount = Annotated[int, Field(ge=1, le=20_000)]
Parameters = Annotated[
    dict[LocalKey, ParameterInput], Field(max_length=MAX_TEMPLATE_PARAMETERS)
]
RecurrenceState = Literal["active", "paused", "retired"]
OccurrenceState = Literal["upcoming", "due", "missed", "materialized", "skipped"]


@with_config(STRICT)
class RecurrenceScheduleInput(TypedDict):
    frequency: Literal["daily", "weekly", "monthly", "yearly"]
    interval: NotRequired[Annotated[int, Field(ge=1, le=366)]]
    timezone: Annotated[str, Field(min_length=1, max_length=200)]
    local_time: ClockText
    weekdays: NotRequired[Annotated[list[Weekday], Field(min_length=1, max_length=7)]]
    day_of_month: NotRequired[Annotated[int, Field(ge=1, le=31)]]
    month: NotRequired[Annotated[int, Field(ge=1, le=12)]]


@with_config(STRICT)
class CreateRecurrence(TypedDict):
    name: Name
    template_id: Identifier
    template_content_revision: NotRequired[Version]
    starts_at: Timestamp
    schedule: RecurrenceScheduleInput
    ends_at: NotRequired[Timestamp | None]
    maximum_occurrences: NotRequired[MaxCount | None]
    parameters: NotRequired[Parameters]


@with_config(STRICT)
class RecurrencePatch(TypedDict, total=False):
    name: Name
    schedule: RecurrenceScheduleInput
    template_id: Identifier
    template_content_revision: Version
    effective_at: Timestamp
    ends_at: Timestamp | None
    maximum_occurrences: MaxCount | None
    parameters: Parameters


@with_config(STRICT)
class RecurrenceQuery(Pagination, total=False):
    state: RecurrenceState
    include_inactive: bool


@with_config(STRICT)
class RecurrenceWindow(TypedDict, total=False):
    window_start: Timestamp
    window_end: Timestamp
    as_of: Timestamp
    limit: Annotated[int, Field(ge=1, le=MAX_RECURRENCE_PAGE)]


@with_config(STRICT)
class RecurrenceEpoch(TypedDict):
    effective_at: Timestamp
    template_id: Identifier
    template_content_revision: Version
    ends_at: Timestamp | None
    maximum_occurrences: MaxCount | None
    schedule: RecurrenceScheduleInput
    parameters: Parameters


@dataclass(frozen=True, slots=True)
class RecurrenceDefinition:
    id: UUID
    workspace_id: UUID
    name: str
    state: RecurrenceState
    version: int
    starts_at: datetime
    schedule: RecurrenceScheduleInput
    template_id: UUID
    template_content_revision: int
    ends_at: datetime | None
    maximum_occurrences: int | None
    parameters: dict[str, ParameterInput]
    epochs: tuple[RecurrenceEpoch, ...]
    created_at: datetime
    updated_at: datetime
    created_by: UUID


@dataclass(frozen=True, slots=True)
class RecurrenceOccurrence:
    id: UUID
    workspace_id: UUID
    recurrence_id: UUID
    scheduled_for: datetime
    state: OccurrenceState
    template_id: UUID
    template_content_revision: int
    created_work_item_ids: tuple[UUID, ...] = ()
    instantiation_id: UUID | None = None
    materialized_at: datetime | None = None
    materialized_by: UUID | None = None
    skipped_at: datetime | None = None
    skipped_by: UUID | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class DueRecurrences:
    items: tuple[RecurrenceOccurrence, ...]
    evaluated_at: datetime
    has_more: bool


@dataclass(frozen=True, slots=True)
class RecurrenceAttempt:
    occurrence: RecurrenceOccurrence
    error_code: ErrorCode | None = None
    message: str | None = None


@dataclass(frozen=True, slots=True)
class RecurrenceBatchResult:
    attempts: tuple[RecurrenceAttempt, ...]
    evaluated_at: datetime
    has_more: bool


@dataclass(frozen=True, slots=True)
class RecurrenceContext:
    recurrence: RecurrenceDefinition
    pinned_template_revision: int
    next_occurrence: datetime | None
    due_occurrence_count: int | None
    recent_occurrences: Page[RecurrenceOccurrence]
    diagnostics: tuple[str, ...]
    truncated: bool


_SCHEDULE = TypeAdapter(RecurrenceScheduleInput)
CREATE_RECURRENCE = TypeAdapter(CreateRecurrence)
PATCH_RECURRENCE = TypeAdapter(RecurrencePatch)
LIST_RECURRENCES = TypeAdapter(RecurrenceQuery)
RECURRENCE_WINDOW = TypeAdapter(RecurrenceWindow)
EPOCHS = TypeAdapter(list[RecurrenceEpoch])


def recurrence_rule(schedule: RecurrenceScheduleInput) -> RecurrenceRule:
    try:
        zone = ZoneInfo(schedule["timezone"])
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_RECURRENCE_TIMEZONE, "Unknown IANA timezone"
        ) from exc
    frequency = Frequency(schedule["frequency"])
    weekdays = schedule.get("weekdays", [])
    if (
        bool(weekdays) != (frequency is Frequency.WEEKLY)
        or ("day_of_month" in schedule)
        != (frequency in {Frequency.MONTHLY, Frequency.YEARLY})
        or ("month" in schedule) != (frequency is Frequency.YEARLY)
        or len(set(weekdays)) != len(weekdays)
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_RECURRENCE_RULE,
            "Schedule fields do not match the recurrence frequency",
        )
    month, day = schedule.get("month"), schedule.get("day_of_month")
    if frequency is Frequency.YEARLY and month is not None and day is not None:
        from calendar import monthrange

        if day > monthrange(2000, month)[1]:
            raise WorkManagerError(
                ErrorCode.INVALID_RECURRENCE_RULE, "This yearly date never occurs"
            )
    return RecurrenceRule(
        frequency,
        schedule.get("interval", 1),
        time.fromisoformat(schedule["local_time"]),
        zone.key,
        tuple(sorted(WEEKDAYS.index(day) for day in weekdays)),
        schedule.get("day_of_month"),
        schedule.get("month"),
    )
