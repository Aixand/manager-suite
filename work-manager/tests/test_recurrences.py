from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from sqlite3 import IntegrityError, connect
from threading import Barrier
from typing import cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application.recurrences.models import (
    RecurrenceScheduleInput,
    RecurrenceWindow,
)
from work_manager.core.recurrence import Frequency, RecurrenceRule, periods
from work_manager.core.work import Origin


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


@pytest.mark.parametrize(
    ("schedule", "start", "end", "expected"),
    [
        (
            {
                "frequency": "daily",
                "interval": 2,
                "timezone": "Asia/Manila",
                "local_time": "09:00",
            },
            "2028-01-01T00:00:00+00:00",
            "2028-01-05T02:00:00+00:00",
            [
                "2028-01-01T01:00:00+00:00",
                "2028-01-03T01:00:00+00:00",
                "2028-01-05T01:00:00+00:00",
            ],
        ),
        (
            {
                "frequency": "weekly",
                "timezone": "UTC",
                "local_time": "09:00",
                "weekdays": ["friday", "monday"],
            },
            "2028-01-02T00:00:00+00:00",
            "2028-01-11T00:00:00+00:00",
            [
                "2028-01-03T09:00:00+00:00",
                "2028-01-07T09:00:00+00:00",
                "2028-01-10T09:00:00+00:00",
            ],
        ),
        (
            {
                "frequency": "monthly",
                "timezone": "UTC",
                "local_time": "09:00",
                "day_of_month": 31,
            },
            "2028-01-01T00:00:00+00:00",
            "2028-05-31T10:00:00+00:00",
            [
                "2028-01-31T09:00:00+00:00",
                "2028-03-31T09:00:00+00:00",
                "2028-05-31T09:00:00+00:00",
            ],
        ),
        (
            {
                "frequency": "yearly",
                "timezone": "UTC",
                "local_time": "09:00",
                "month": 2,
                "day_of_month": 29,
            },
            "2028-01-01T00:00:00+00:00",
            "2028-12-31T00:00:00+00:00",
            ["2028-02-29T09:00:00+00:00"],
        ),
        (
            {
                "frequency": "daily",
                "timezone": "America/New_York",
                "local_time": "02:30",
            },
            "2026-03-07T00:00:00+00:00",
            "2026-03-09T12:00:00+00:00",
            ["2026-03-07T07:30:00+00:00", "2026-03-09T06:30:00+00:00"],
        ),
        (
            {
                "frequency": "daily",
                "timezone": "America/New_York",
                "local_time": "01:30",
            },
            "2026-11-01T00:00:00+00:00",
            "2026-11-01T12:00:00+00:00",
            ["2026-11-01T05:30:00+00:00"],
        ),
    ],
)
def test_calendar_rules_and_dst(
    manager: WorkManager,
    schedule: RecurrenceScheduleInput,
    start: str,
    end: str,
    expected: list[str],
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    template = manager.create_work_template(
        scope, {"name": "Recurring review", "definition": {"title": "Review"}}
    )
    rule = manager.create_recurrence(
        scope,
        {
            "name": "Review",
            "template_id": template.id,
            "schedule": schedule,
            "starts_at": at(start),
        },
    )
    options: RecurrenceWindow = {
        "window_start": at(start),
        "window_end": at(end),
        "as_of": at(end),
    }
    first = manager.preview_recurrence_occurrences(scope, rule.id, options)
    second = manager.preview_recurrence_occurrences(scope, rule.id, options)
    assert first == second
    assert [value.scheduled_for.isoformat() for value in first.items] == expected
    assert manager.list_work_items(scope).total == 0
    assert manager.list_recurrence_occurrences(scope, rule.id).total == 0


@pytest.mark.parametrize(
    ("schedule", "code"),
    [
        (
            {"frequency": "weekly", "timezone": "UTC", "local_time": "09:00"},
            ErrorCode.INVALID_RECURRENCE_RULE,
        ),
        (
            {"frequency": "daily", "timezone": "Mars/Olympus", "local_time": "09:00"},
            ErrorCode.INVALID_RECURRENCE_TIMEZONE,
        ),
        (
            {
                "frequency": "yearly",
                "timezone": "UTC",
                "local_time": "09:00",
                "month": 4,
                "day_of_month": 31,
            },
            ErrorCode.INVALID_RECURRENCE_RULE,
        ),
        (
            {
                "frequency": "monthly",
                "timezone": "UTC",
                "local_time": "09:00",
                "day_of_month": 1,
                "interval": 0,
            },
            ErrorCode.INVALID_RECURRENCE_RULE,
        ),
        (
            {"frequency": "daily", "timezone": "UTC", "local_time": "25:00"},
            ErrorCode.INVALID_RECURRENCE_RULE,
        ),
    ],
)
def test_invalid_recurrences(
    manager: WorkManager, schedule: dict[str, object], code: ErrorCode
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    template = manager.create_work_template(
        scope, {"name": "Review", "definition": {"title": "Review"}}
    )
    with pytest.raises(WorkManagerError) as failure:
        manager.create_recurrence(
            scope,
            {
                "name": "Bad",
                "template_id": template.id,
                "starts_at": at("2028-03-01T00:00:00+00:00"),
                "schedule": cast(RecurrenceScheduleInput, schedule),
            },
        )
    assert failure.value.code is code


def test_recurrence_lifecycle_skip_and_revision_boundary(
    manager: WorkManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first = at("2029-05-01T08:00:00+00:00")
    boundary = at("2029-05-04T00:00:00+00:00")
    monkeypatch.setattr(
        "work_manager.application.recurrences.operations.utc_now", lambda: first
    )
    template = manager.create_work_template(
        scope, {"name": "Report", "definition": {"title": "Initial report"}}
    )
    recurrence = manager.create_recurrence(
        scope,
        {
            "name": "Report",
            "template_id": template.id,
            "starts_at": first,
            "maximum_occurrences": 5,
            "schedule": {
                "frequency": "daily",
                "local_time": "08:00",
                "timezone": "UTC",
            },
        },
    )
    revised = manager.update_work_template(
        scope,
        template.id,
        {"definition": {"title": "Revised report"}},
        template.version,
    )
    initial = manager.materialize_recurrence_occurrence(
        scope, recurrence.id, first, as_of=first
    )
    work = manager.get_work_item(scope, initial.created_work_item_ids[0])
    assert (
        work.title.value == "Initial report"
        and work.provenance.origin is Origin.RECURRING
    )
    assert work.provenance.recurrence_occurrence_id == initial.id
    paused = manager.pause_recurrence(scope, recurrence.id, recurrence.version)
    second = at("2029-05-02T08:00:00+00:00")
    with pytest.raises(WorkManagerError) as failure:
        manager.materialize_recurrence_occurrence(
            scope, recurrence.id, second, as_of=second
        )
    assert failure.value.code is ErrorCode.RECURRENCE_INACTIVE
    assert not manager.list_due_recurrences(scope, as_of=second).items
    skipped = manager.skip_recurrence_occurrence(
        scope, recurrence.id, second, "Holiday"
    )
    assert skipped.state == "skipped" and skipped.reason == "Holiday"
    assert (
        manager.skip_recurrence_occurrence(scope, recurrence.id, second, "Holiday")
        == skipped
    )
    resumed = manager.resume_recurrence(scope, recurrence.id, paused.version)
    assert manager.list_work_items(scope).total == 1
    schedule = manager.update_recurrence(
        scope,
        recurrence.id,
        {
            "effective_at": boundary,
            "template_content_revision": revised.content_revision,
            "schedule": {
                "frequency": "daily",
                "local_time": "10:00",
                "timezone": "UTC",
            },
        },
        resumed.version,
    )
    assert len(schedule.epochs) == 2
    evaluated = at("2029-05-07T11:00:00+00:00")
    due = manager.list_due_recurrences(scope, as_of=evaluated, limit=2)
    assert due.has_more and [
        value.template_content_revision for value in due.items
    ] == [1, 2]
    assert due.items[0].scheduled_for == at("2029-05-03T08:00:00+00:00")
    assert due.items[1].scheduled_for == at("2029-05-04T10:00:00+00:00")
    all_due = manager.materialize_due_occurrences(scope, as_of=evaluated, limit=2)
    assert all_due.has_more and len(all_due.attempts) == 2
    assert all(value.error_code is None for value in all_due.attempts)
    assert (
        manager.get_work_item(
            scope, all_due.attempts[1].occurrence.created_work_item_ids[0]
        ).title.value
        == "Revised report"
    )
    context = manager.get_recurrence_context(scope, recurrence.id, as_of=evaluated)
    assert context.pinned_template_revision == 2 and context.due_occurrence_count == 1
    retired = manager.retire_recurrence(scope, recurrence.id, schedule.version)
    assert retired.state == "retired"
    assert (
        manager.materialize_recurrence_occurrence(
            scope, recurrence.id, first, as_of=first
        )
        == initial
    )
    assert manager.list_recurrence_occurrences(scope, recurrence.id).total == 4
    assert manager.check_history_integrity(scope).valid


def test_concurrent_materialization_and_restart(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    template = manager.create_work_template(
        scope, {"name": "Review", "definition": {"title": "Review"}}
    )
    when = at("2028-03-01T09:00:00+00:00")
    recurrence = manager.create_recurrence(
        scope,
        {
            "name": "Daily",
            "template_id": template.id,
            "starts_at": when,
            "schedule": {
                "frequency": "daily",
                "local_time": "09:00",
                "timezone": "UTC",
            },
        },
    )
    barrier = Barrier(2)

    def materialize(_: int) -> object:
        with open_work_manager(database) as caller:
            barrier.wait(timeout=10)
            return caller.materialize_recurrence_occurrence(
                scope, recurrence.id, when, as_of=when
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(materialize, (0, 1))
    assert first == second
    assert manager.list_work_items(scope).total == 1
    with open_work_manager(database) as reopened:
        assert reopened.list_recurrence_occurrences(scope, recurrence.id).items == [
            first
        ]
        assert not reopened.list_due_recurrences(scope, as_of=when).items


def test_recurrence_database_pins_and_receipts(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    template = manager.create_work_template(
        scope, {"name": "Pinned", "definition": {"title": "Review"}}
    )
    when = at("2028-03-01T09:00:00+00:00")
    recurrence = manager.create_recurrence(
        scope,
        {
            "name": "Immutable history",
            "template_id": template.id,
            "starts_at": when,
            "schedule": {
                "frequency": "daily",
                "local_time": "09:00",
                "timezone": "UTC",
            },
        },
    )
    event = manager.materialize_recurrence_occurrence(
        scope, recurrence.id, when, as_of=when
    )
    with connect(database) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            connection.execute(
                "UPDATE productivity_resources SET parent_revision = ? WHERE id = ?",
                (999, recurrence.id.hex),
            )
        with pytest.raises(IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE productivity_resources SET state = 'skipped' WHERE id = ?",
                (event.id.hex,),
            )
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert manager.get_recurrence(scope, recurrence.id).template_content_revision == 1


@given(st.integers(min_value=1, max_value=367), st.integers(min_value=1, max_value=120))
def test_daily_periods_follow_calendar_intervals(count: int, interval: int) -> None:
    from datetime import date, time
    from itertools import islice

    start = date(2026, 1, 1)
    dates = list(
        islice(
            periods(RecurrenceRule(Frequency.DAILY, interval, time(9), "UTC"), start),
            count,
        )
    )
    assert len(dates) == count
    assert all(
        (day - start).days == index * interval and options == (day,)
        for index, (day, options) in enumerate(dates)
    )
