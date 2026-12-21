from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import TypeAdapter

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.planning.validation import Horizon, PlanningDate
from work_manager.application.queries import (
    PlanningFilter,
    SortField,
    TemporalEvaluation,
    WorkItemQuery,
)
from work_manager.application.validation import (
    Name,
    Timestamp,
    WorkItemQueryInput,
    validate,
)
from work_manager.core.planning import DEFAULT_DUE_SOON, Priority
from work_manager.core.shared import utc_now

_TIME = TypeAdapter(Timestamp)
_DURATION = TypeAdapter(timedelta)
_ZONE = TypeAdapter(Name)
_DATE = TypeAdapter(PlanningDate)


def evaluate_at(
    as_of: datetime | None = None,
    due_soon_window: timedelta | None = None,
) -> TemporalEvaluation:
    at = utc_now() if as_of is None else validate(_TIME, as_of)
    duration = (
        DEFAULT_DUE_SOON
        if due_soon_window is None
        else validate(_DURATION, due_soon_window)
    )
    if duration < timedelta(0):
        raise WorkManagerError(
            ErrorCode.INVALID_TIME_WINDOW, "The due-soon window must be nonnegative"
        )
    try:
        end = at + duration
    except OverflowError as error:
        raise invalid_range() from error
    return TemporalEvaluation(at, end)


def with_evaluation(
    query: WorkItemQuery,
    as_of: datetime | None,
    due_soon_window: timedelta | None,
) -> tuple[WorkItemQuery, TemporalEvaluation]:
    previous = query.planning.evaluation
    if previous is not None:
        as_of = previous.as_of if as_of is None else as_of
        if due_soon_window is None:
            due_soon_window = previous.due_soon_until - previous.as_of
    value = evaluate_at(as_of, due_soon_window)
    return replace(query, planning=replace(query.planning, evaluation=value)), value


def planning_filter(query: WorkItemQueryInput) -> PlanningFilter:
    if "priority" in query and "priorities" in query:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "Provide one priority filter"
        )
    if "secondary_sort" in query and query.get("sort") != "priority":
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "Secondary sorting requires priority sorting"
        )
    priorities = (
        (Priority(query["priority"]),)
        if "priority" in query
        else tuple(
            dict.fromkeys(Priority(value) for value in query.get("priorities", []))
        )
    )
    for start, end in (
        (query.get("planned_start_from"), query.get("planned_start_to")),
        (query.get("planned_end_from"), query.get("planned_end_to")),
        (query.get("due_from"), query.get("due_to")),
    ):
        if start is not None and end is not None and start > end:
            raise invalid_range()
    for start, end in (
        (query.get("estimated_minutes_from"), query.get("estimated_minutes_to")),
        (query.get("actual_minutes_from"), query.get("actual_minutes_to")),
        (query.get("progress_from"), query.get("progress_to")),
    ):
        if start is not None and end is not None and start > end:
            raise invalid_range()
    return PlanningFilter(
        priorities=priorities,
        secondary_sort=SortField(query.get("secondary_sort", "created_at")),
        planned_start_from=query.get("planned_start_from"),
        planned_start_to=query.get("planned_start_to"),
        planned_end_from=query.get("planned_end_from"),
        planned_end_to=query.get("planned_end_to"),
        due_from=query.get("due_from"),
        due_to=query.get("due_to"),
        overdue=query.get("overdue"),
        due_soon=query.get("due_soon"),
        evaluation=evaluate_at(query.get("as_of"), query.get("due_soon_window"))
        if any(
            key in query
            for key in (
                "as_of",
                "due_soon_window",
                "overdue",
                "due_soon",
                "planned_start_eligible",
            )
        )
        else None,
        planned_start_eligible=query.get("planned_start_eligible"),
        estimated_minutes_from=query.get("estimated_minutes_from"),
        estimated_minutes_to=query.get("estimated_minutes_to"),
        actual_minutes_from=query.get("actual_minutes_from"),
        actual_minutes_to=query.get("actual_minutes_to"),
        progress_from=query.get("progress_from"),
        progress_to=query.get("progress_to"),
        missing_estimate=query.get("missing_estimate"),
        missing_actual_effort=query.get("missing_actual_effort"),
        missing_progress=query.get("missing_progress"),
        missing_due_date=query.get("missing_due_date"),
        missing_planning_window=query.get("missing_planning_window"),
        planning_conflict=query.get("planning_conflict"),
    )


def invalid_range() -> WorkManagerError:
    return WorkManagerError(ErrorCode.INVALID_TIME_WINDOW, "Invalid planning range")


def timezone_for(name: str) -> ZoneInfo:
    validated = validate(_ZONE, name)
    try:
        return ZoneInfo(validated)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise WorkManagerError(
            ErrorCode.INVALID_TIMEZONE,
            "Use a valid IANA time zone",
            {"timezone": validated},
        ) from error


def _midnight(value: date, zone: ZoneInfo) -> datetime:
    local = datetime.combine(value, time())
    candidates = tuple(
        sorted(local.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1))
    )
    for candidate in candidates:
        if candidate.astimezone(zone).replace(tzinfo=None) == local:
            return candidate
    # Some time zones move their clocks forward at a calendar boundary.
    before, after = candidates
    quantum = timedelta(microseconds=1)
    while after - before > quantum:
        middle = before + (after - before) // 2
        if middle.astimezone(zone).replace(tzinfo=None) < local:
            before = middle
        else:
            after = middle
    return after


def planning_instant(value: PlanningDate, zone: ZoneInfo | None) -> datetime:
    parsed = validate(_DATE, value)
    if isinstance(parsed, datetime):
        return parsed
    if zone is None:
        raise WorkManagerError(
            ErrorCode.INVALID_TIMEZONE, "Date-only values require an IANA time zone"
        )
    try:
        return _midnight(parsed, zone)
    except (ValueError, OverflowError) as error:
        raise invalid_range() from error


def date_bounds(
    start: PlanningDate,
    end: PlanningDate,
    zone: ZoneInfo | None,
) -> tuple[datetime, datetime]:
    lower, upper = planning_instant(start, zone), planning_instant(end, zone)
    if lower >= upper:
        raise invalid_range()
    return lower, upper


def horizon_bounds(
    horizon: Horizon,
    zone: ZoneInfo,
    at: datetime,
    start: PlanningDate | None,
    end: PlanningDate | None,
) -> tuple[datetime, datetime]:
    if horizon == "custom_range":
        if start is None or end is None:
            raise WorkManagerError(
                ErrorCode.INVALID_PLANNING_HORIZON,
                "A custom horizon requires both range boundaries",
            )
        return date_bounds(start, end, zone)
    if start is not None or end is not None:
        raise WorkManagerError(
            ErrorCode.INVALID_PLANNING_HORIZON,
            "Explicit boundaries require a custom horizon",
        )
    try:
        if horizon in {"next_7_days", "next_30_days"}:
            return at, at + timedelta(days=7 if horizon == "next_7_days" else 30)
        today = at.astimezone(zone).date()
        if horizon == "today":
            return date_bounds(today, today + timedelta(days=1), zone)
        if horizon == "current_week":
            monday = today - timedelta(days=today.weekday())
            return date_bounds(monday, monday + timedelta(days=7), zone)
        first = today.replace(day=1)
        following = (first + timedelta(days=32)).replace(day=1)
        return date_bounds(first, following, zone)
    except (ValueError, OverflowError) as error:
        raise invalid_range() from error
