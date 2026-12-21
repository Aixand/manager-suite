from calendar import monthrange
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo


class Frequency(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"


@dataclass(frozen=True, slots=True)
class RecurrenceRule:
    frequency: Frequency
    interval: int
    local_time: time
    timezone: str
    weekdays: tuple[int, ...] = ()
    day_of_month: int | None = None
    month: int | None = None


def occurrence_id(recurrence_id: UUID, scheduled_for: datetime) -> UUID:
    return uuid5(recurrence_id, scheduled_for.astimezone(UTC).isoformat())


def periods(
    rule: RecurrenceRule, anchor: date
) -> Iterator[tuple[date, tuple[date, ...]]]:
    """Yield period boundaries and valid local dates in chronological order."""
    index = 0
    weekday_anchor = anchor - timedelta(days=anchor.weekday())
    while True:
        n = index * rule.interval
        try:
            if rule.frequency is Frequency.DAILY:
                start = anchor + timedelta(days=n)
                yield start, (start,)
            elif rule.frequency is Frequency.WEEKLY:
                start = weekday_anchor + timedelta(weeks=n)
                available = tuple(
                    start + timedelta(days=value)
                    for value in rule.weekdays
                    if start.toordinal() + value <= date.max.toordinal()
                )
                yield start, available
            else:
                if rule.frequency is Frequency.MONTHLY:
                    years, month = divmod(anchor.month - 1 + n, 12)
                    year, month = anchor.year + years, month + 1
                else:
                    year, month = anchor.year + n, rule.month or anchor.month
                if year > date.max.year:
                    return
                start = date(year, month, 1)
                day = rule.day_of_month or anchor.day
                yield (
                    start,
                    (date(year, month, day),)
                    if day <= monthrange(year, month)[1]
                    else (),
                )
        except OverflowError:
            return
        index += 1


def local_instant(day: date, clock: time, zone: ZoneInfo) -> datetime | None:
    naive = datetime.combine(day, clock)
    try:
        scheduled = naive.replace(tzinfo=zone, fold=0).astimezone(UTC)
        if scheduled.astimezone(zone).replace(tzinfo=None) != naive:
            return None
        return scheduled
    except (OverflowError, ValueError):
        return None
