from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta, timezone
from typing import cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    AggregationScope,
    CalendarEventKind,
    Horizon,
    PlanningConflictCode,
    PlanningPatch,
    Priority,
    SetEstimateEntry,
    WorkItemPatch,
    export_work_item,
)
from work_manager.application.validation import PriorityInput, WorkItemQueryInput
from work_manager.core.planning_metrics import PlanningSample, summarize_planning
from work_manager.core.shared import ActivityType
from work_manager.core.work import Disposition, StatusCategory

AT = datetime(2027, 3, 14, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


@contextmanager
def rejects(
    code: ErrorCode,
) -> Generator[pytest.ExceptionInfo[WorkManagerError], None, None]:
    with pytest.raises(WorkManagerError) as captured:
        yield captured
    assert captured.value.code is code


def test_optional_planning_partial_mutations_and_independent_work_dimensions(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    root = manager.create_work_item({"title": "Parent"})
    initial = manager.create_child_work_item(scope, root.id, {"title": "Child"})
    release = manager.create_collection({"name": "Release"})
    membership = manager.add_collection_member(scope, release.id, initial.id)
    assert initial.planning is initial.progress is None
    assert manager.get_work_planning(scope, initial.id) is None
    assert "planning" not in export_work_item(initial)
    local = AT.astimezone(timezone(timedelta(hours=8)))
    first = manager.update_work_planning(
        scope,
        initial.id,
        {
            "priority": "high",
            "planned_start_at": local,
            "estimated_minutes": 0,
        },
        initial.version,
        reason="Accepted plan",
    )
    assert first.planning is not None and first.planning.planned_start_at is not None
    assert (
        first.planning.planned_start_at == AT
        and first.planning.planned_start_at.tzinfo is UTC
    )
    assert (
        first.planning.planned_end_at is None and first.planning.estimated_minutes == 0
    )
    assert (
        first.version == 2 and first.definition_revision == initial.definition_revision
    )
    assert first.status_id == initial.status_id and first.parent_id == root.id
    assert (
        first.disposition == initial.disposition and first.maturity == initial.maturity
    )
    assert first.position == initial.position and first.provenance == initial.provenance
    second = manager.update_work_planning(
        scope,
        first.id,
        {
            "planned_end_at": AT + DAY,
            "due_at": AT - DAY,
        },
        first.version,
    )
    assert second.planning is not None and second.planning.planned_end_at == AT + DAY
    assert second.planning.priority is Priority.HIGH
    assert manager.get_work_temporal_state(scope, second.id, AT).planned_end_after_due
    with rejects(ErrorCode.INVALID_PLANNING_WINDOW):
        manager.update_work_planning(
            scope, second.id, {"planned_end_at": AT - HOUR}, second.version
        )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.set_work_due_date(
            scope, second.id, datetime(2027, 1, 1), second.version
        )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.update_work_planning(
            scope, second.id, cast(PlanningPatch, {"rank": "9"}), second.version
        )
    with rejects(ErrorCode.IMMUTABLE_FIELD):
        manager.update_work_item(
            scope, second.id, cast(WorkItemPatch, {"planning": {}}), second.version
        )
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.clear_work_planning(scope, second.id, first.version)
    assert (
        manager.update_work_planning(
            scope, second.id, {"due_at": AT - DAY}, second.version
        )
        == second
    )
    end_only = manager.update_work_planning(
        scope, second.id, {"planned_start_at": None}, second.version
    )
    assert end_only.planning is not None and end_only.planning.planned_start_at is None
    assert end_only.planning.planned_end_at == AT + DAY
    started = manager.start_work_item(scope, end_only.id, end_only.version)
    assert started.planning == end_only.planning and started.started_at is not None
    cleared = manager.clear_work_planning_window(scope, started.id, started.version)
    assert cleared.planning is not None and cleared.planning.planned_end_at is None
    assert (
        cleared.planning.due_at is not None and cleared.started_at == started.started_at
    )
    assert (
        manager.list_collection_members(scope, release.id).items[0].membership
        == membership
    )
    assert manager.get_work_item(scope, root.id) == root
    other = manager.create_workspace({"name": "Other"})
    with rejects(ErrorCode.RESOURCE_NOT_FOUND):
        manager.update_work_planning(
            other.id, first.id, {"priority": "normal"}, first.version
        )


def test_priority_sorts_filtering_and_dependency_layers(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    items = [
        manager.create_work_item({"title": title})
        for title in ("None", "Low", "Normal", "High", "Critical", "Older high")
    ]
    priorities: tuple[PriorityInput, ...] = (
        "none",
        "low",
        "normal",
        "high",
        "critical",
        "high",
    )
    updated = [
        manager.set_work_priority(scope, item.id, priority, item.version)
        for item, priority in zip(items, priorities, strict=True)
    ]
    none, low, normal, high, critical, other_high = updated
    assert none == items[0]
    assert [item.id for item in manager.list_work_by_priority(scope).items] == [
        critical.id,
        high.id,
        other_high.id,
        normal.id,
        low.id,
        none.id,
    ]
    assert [
        item.id
        for item in manager.list_work_by_priority(scope, {"direction": "asc"}).items
    ] == [
        none.id,
        low.id,
        normal.id,
        high.id,
        other_high.id,
        critical.id,
    ]
    assert (
        manager.list_work_by_priority(scope, {"priorities": ["high", "critical"]}).total
        == 3
    )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.set_work_priority(
            scope, none.id, cast(PriorityInput, "medium"), none.version
        )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.list_work_by_priority(
            scope, {"priority": "high", "priorities": ["high"]}
        )
    other_high = manager.set_work_due_date(scope, other_high.id, AT, other_high.version)
    assert [
        i.id
        for i in manager.list_work_by_priority(
            scope, {"priority": "high", "secondary_sort": "due_at"}
        ).items
    ] == [other_high.id, high.id]
    high = manager.update_work_item(
        scope, high.id, {"metadata": {"modified": True}}, high.version
    )
    assert [
        i.id
        for i in manager.list_work_by_priority(
            scope, {"priority": "high", "secondary_sort": "updated_at"}
        ).items
    ] == [high.id, other_high.id]
    priority_edge = manager.add_dependency(scope, critical.id, normal.id)
    frontier = manager.get_dependency_order(
        scope,
        [critical.id, low.id, normal.id],
        priority_tiebreak=True,
    )
    assert frontier.ordered_work_item_ids == (normal.id, critical.id, low.id)
    manager.remove_dependency(scope, priority_edge.id, priority_edge.version)
    assert (
        manager.clear_work_priority(scope, normal.id, normal.version).planning is None
    )
    relation = manager.add_dependency(scope, critical.id, low.id)
    order = manager.get_dependency_order(
        scope, [critical.id, low.id, high.id], priority_tiebreak=True
    )
    assert order.ordered_work_item_ids == (high.id, low.id, critical.id)
    assert order.dependency_layers == ((high.id, low.id), (critical.id,))
    assert manager.get_dependency(scope, relation.id) == relation
    assert all(
        manager.get_work_item(scope, item.id).position == item.position
        for item in items
    )


def test_effort_and_progress_corrections_are_auditable(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Measure effort"})
    assert manager.get_initial_effort_estimate(scope, item.id) is None
    assert manager.get_actual_effort(scope, item.id) is None
    estimated = manager.set_work_effort_estimate(
        scope, item.id, 0, item.version, reason="Initial"
    )
    estimated = manager.set_work_effort_estimate(
        scope, item.id, 90, estimated.version, reason="Broader scope"
    )
    assert (
        manager.set_work_effort_estimate(scope, item.id, 90, estimated.version)
        == estimated
    )
    assert manager.get_initial_effort_estimate(scope, item.id) == 0
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.set_work_effort_estimate(scope, item.id, -1, estimated.version)
    zero = manager.set_actual_effort(scope, item.id, 0, estimated.version)
    assert manager.get_actual_effort(scope, item.id) == 0 and zero.progress is None
    added = manager.add_actual_effort(
        scope, item.id, 50, zero.version, idempotency_key="record-one"
    )
    assert (
        manager.add_actual_effort(
            scope, item.id, 50, zero.version, idempotency_key="record-one"
        )
        == added
    )
    with rejects(ErrorCode.IDEMPOTENCY_CONFLICT):
        manager.add_actual_effort(
            scope, item.id, 51, zero.version, idempotency_key="record-one"
        )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.add_actual_effort(scope, item.id, 0, added.version)
    with rejects(ErrorCode.CORRECTION_REASON_REQUIRED):
        manager.set_actual_effort(scope, item.id, 10, added.version, reason="   ")
    actual = manager.set_actual_effort(
        scope,
        item.id,
        10,
        added.version,
        reason="Original estimate was entered as actual",
    )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.report_work_progress(scope, item.id, 101, actual.version)
    reported = manager.report_work_progress(
        scope, item.id, 0, actual.version, note="Measured"
    )
    assert reported.progress is not None and reported.progress.percent == 0
    assert (
        reported.progress.reported_by == item.created_by
        and reported.progress.reported_at.tzinfo is UTC
    )
    assert (
        manager.report_work_progress(
            scope, item.id, 0, reported.version, note="Measured"
        )
        == reported
    )
    complete_report = manager.report_work_progress(
        scope, item.id, 100, reported.version
    )
    assert complete_report.status_id == item.status_id
    assert complete_report.definition_revision == item.definition_revision
    with rejects(ErrorCode.CORRECTION_REASON_REQUIRED):
        manager.report_work_progress(scope, item.id, 20, complete_report.version)
    with rejects(ErrorCode.CORRECTION_REASON_REQUIRED):
        manager.clear_work_progress(scope, item.id, complete_report.version)
    cleared_plan = manager.clear_work_planning(scope, item.id, complete_report.version)
    assert (
        cleared_plan.planning is not None and cleared_plan.planning.actual_minutes == 10
    )
    assert cleared_plan.planning.estimated_minutes is None
    assert cleared_plan.progress == complete_report.progress
    done = manager.complete_work_item(scope, item.id, cleared_plan.version)
    assert (
        done.progress == complete_report.progress
        and done.planning == cleared_plan.planning
    )
    with rejects(ErrorCode.TERMINAL_PLANNING_MUTATION):
        manager.set_work_effort_estimate(scope, item.id, 25, done.version)
    with rejects(ErrorCode.TERMINAL_PLANNING_MUTATION):
        manager.set_actual_effort(scope, item.id, 40, done.version)
    with rejects(ErrorCode.TERMINAL_PLANNING_MUTATION):
        manager.report_work_progress(scope, item.id, 40, done.version)
    with rejects(ErrorCode.CORRECTION_REASON_REQUIRED):
        manager.correct_actual_effort(scope, item.id, None, done.version)
    corrected = manager.correct_actual_effort(
        scope, item.id, None, done.version, reason="Remove erroneous record"
    )
    assert corrected.planning is None and corrected.completed_at == done.completed_at
    history = manager.correct_work_progress(
        scope, item.id, 40, corrected.version, reason="Measured completion"
    )
    assert (
        history.completed_at == done.completed_at
        and history.definition_revision == item.definition_revision
    )
    reopened = manager.reopen_work_item(
        scope, item.id, history.version, reason="Another iteration"
    )
    assert reopened.progress == history.progress
    cleared = manager.clear_work_progress(
        scope, item.id, reopened.version, reason="New baseline"
    )
    assert cleared.progress is None
    archived = manager.archive_work_item(scope, item.id, cleared.version)
    manager.delete_work_item(scope, item.id, archived.version)
    estimates = manager.list_effort_estimate_history(scope, item.id)
    assert [(change.before, change.after) for change in estimates.items] == [
        (None, 0),
        (0, 90),
        (90, None),
    ]
    assert (
        estimates.items[0].reason == "Initial"
        and estimates.items[0].actor_id == item.created_by
    )
    effort = manager.list_actual_effort_history(
        scope, item.id, {"limit": 2, "latest_first": True}
    )
    assert effort.total == 4 and effort.items[0].after is None
    assert effort.items[0].reason == "Remove erroneous record"
    progress = manager.list_work_progress_history(scope, item.id)
    assert progress.total == 4 and progress.items[-1].after is None
    events = manager.list_activity(
        scope, {"target_kind": "work_item", "target_id": item.id}
    ).items
    assert (
        sum(
            event.event_type is ActivityType.WORK_ITEM_ACTUAL_EFFORT_RECORDED
            for event in events
        )
        == 2
    )


def test_temporal_boundaries_and_historical_deadline(
    manager: WorkManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    target = manager.create_work_item({"title": "Deadline"})
    target = manager.update_work_planning(
        scope,
        target.id,
        {
            "planned_start_at": AT - HOUR,
            "planned_end_at": AT + HOUR,
            "due_at": AT,
        },
        target.version,
    )
    early = manager.get_work_temporal_state(scope, target.id, AT - HOUR, HOUR)
    assert early.planned_start_reached and not early.planned_start_missed
    assert not early.due_soon  # The upper deadline is exclusive.
    state = manager.get_work_temporal_state(scope, target.id, AT, HOUR)
    assert state.due_soon and not state.overdue and state.planned_start_missed
    assert state.planned_end_after_due and not state.planned_end_missed
    assert (
        manager.list_due_soon_work(scope, as_of=AT, due_soon_window=timedelta(0)).total
        == 0
    )
    assert manager.list_due_soon_work(scope, as_of=AT).items == [target]
    assert manager.list_overdue_work(scope, as_of=AT).total == 0
    assert manager.get_work_temporal_state(
        scope, target.id, AT + 2 * HOUR
    ).planned_end_missed
    assert manager.list_overdue_work(scope, as_of=AT + HOUR).items == [target]
    monkeypatch.setattr(
        "work_manager.application.lifecycle.operations.utc_now", lambda: AT + 2 * HOUR
    )
    completed = manager.complete_work_item(scope, target.id, target.version)
    assert completed.planning == target.planning and completed.started_at is None
    done = manager.get_work_temporal_state(scope, completed.id, AT + 3 * HOUR)
    assert done.completed_late and done.completed_late_against_current_due
    assert (
        done.last_completion is not None
        and done.last_completion.deadline_at_completion == AT
    )
    assert not done.overdue and not done.due_soon and not done.planned_end_missed
    assert manager.list_overdue_work(scope, as_of=AT + DAY).total == 0
    reopened = manager.reopen_work_item(
        scope, completed.id, completed.version, reason="More work"
    )
    later = manager.set_work_due_date(scope, reopened.id, AT + DAY, reopened.version)
    historic = manager.get_work_temporal_state(scope, later.id, AT + 3 * HOUR)
    assert (
        historic.completed_late is None
        and historic.completed_late_against_current_due is None
    )
    assert (
        historic.last_completion == done.last_completion
        and historic.last_completion is not None
    )
    assert historic.last_completion.late is True
    cancelled = manager.cancel_work_item(scope, later.id, later.version)
    assert not manager.get_work_temporal_state(
        scope, cancelled.id, AT + 2 * DAY
    ).overdue
    assert manager.list_overdue_work(scope, as_of=AT + 2 * DAY).total == 0
    count = manager.list_activity(scope).total
    manager.get_work_temporal_state(scope, later.id, AT + 3 * DAY)
    assert manager.get_work_item(scope, cancelled.id) == cancelled
    assert manager.list_activity(scope).total == count


def test_timezone_horizons_use_calendar_and_elapsed_boundaries(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id

    def due(name: str, at: datetime) -> str:
        work = manager.create_work_item({"title": name})
        return manager.set_work_due_date(scope, work.id, at, work.version).title.value

    lower = datetime(2027, 3, 14, 5, tzinfo=UTC)
    upper = datetime(2027, 3, 15, 4, tzinfo=UTC)
    due("Before", lower - HOUR)
    due("Local midnight", lower)
    due("Inside", upper - HOUR)
    due("Exclusive", upper)
    due("Next Monday", upper + HOUR)
    due("Rolling inside", AT + timedelta(days=7) - HOUR)
    due("Rolling exclusive", AT + timedelta(days=7))
    due("Month end", datetime(2027, 4, 1, 3, tzinfo=UTC))
    due("Month exclusive", datetime(2027, 4, 1, 4, tzinfo=UTC))

    def titles(horizon: Horizon) -> set[str]:
        return {
            w.title.value
            for w in manager.list_work_in_planning_horizon(
                scope,
                horizon,
                "America/New_York",
                AT,
            ).items
        }

    assert titles("today") == {"Local midnight", "Inside"}
    assert [
        work.title.value
        for work in manager.list_work_in_planning_horizon(
            scope,
            "today",
            "America/New_York",
            AT,
            {"due_soon": True},
        ).items
    ] == ["Inside"]
    assert {"Local midnight", "Inside", "Before"} == titles("current_week")
    assert titles("next_7_days") == {
        "Inside",
        "Exclusive",
        "Next Monday",
        "Rolling inside",
    }
    assert "Month end" in titles("current_month") and "Month exclusive" not in titles(
        "current_month"
    )
    assert {
        work.title.value
        for work in manager.list_work_in_planning_horizon(
            scope,
            "custom_range",
            "America/New_York",
            AT,
            start=date(2027, 3, 14),
            end=date(2027, 3, 15),
        ).items
    } == {"Local midnight", "Inside"}
    assert [
        work.title.value
        for work in manager.list_work_due_between(
            scope,
            date(2027, 3, 14),
            date(2027, 3, 15),
            timezone="America/New_York",
        ).items
    ] == ["Local midnight", "Inside"]
    with rejects(ErrorCode.INVALID_TIMEZONE):
        manager.list_work_due_between(scope, date(2027, 3, 14), date(2027, 3, 15))
    with rejects(ErrorCode.INVALID_TIMEZONE):
        manager.list_work_in_planning_horizon(scope, "today", "Not/A_Zone", AT)
    with rejects(ErrorCode.INVALID_PLANNING_HORIZON):
        manager.list_work_in_planning_horizon(scope, "custom_range", "UTC", AT)
    with rejects(ErrorCode.INVALID_TIME_WINDOW):
        manager.list_work_due_between(scope, AT + DAY, AT)


def test_date_only_planning_writes_require_timezone_and_use_local_midnight(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Date-only plan"})
    with rejects(ErrorCode.INVALID_TIMEZONE):
        manager.set_work_due_date(scope, item.id, date(2027, 3, 14), item.version)
    plan = manager.set_work_planning_window(
        scope,
        item.id,
        item.version,
        planned_start_at=date(2027, 3, 14),
        planned_end_at=date(2027, 3, 15),
        timezone="America/New_York",
    )
    assert plan.planning is not None
    assert plan.planning.planned_start_at == datetime(2027, 3, 14, 5, tzinfo=UTC)
    assert plan.planning.planned_end_at == datetime(2027, 3, 15, 4, tzinfo=UTC)
    dated = manager.set_work_due_date(
        scope,
        item.id,
        date(2027, 3, 15),
        plan.version,
        timezone="America/New_York",
    )
    assert (
        dated.planning is not None
        and dated.planning.due_at == plan.planning.planned_end_at
    )


def test_progress_aggregation_uses_leaves_and_reports_coverage(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project = manager.create_work_item({"title": "Project"})
    project = manager.report_work_progress(scope, project.id, 99, project.version)
    branch = manager.create_child_work_item(scope, project.id, {"title": "Branch"})
    branch = manager.set_work_effort_estimate(scope, branch.id, 1000, branch.version)
    branch = manager.report_work_progress(scope, branch.id, 25, branch.version)
    leaf, unknown_progress, zero, unknown_estimate, cancelled, archived = [
        manager.create_child_work_item(scope, branch.id, {"title": title})
        for title in (
            "First",
            "Unknown progress",
            "Zero",
            "Unknown estimate",
            "Cancelled",
            "Archived",
        )
    ]
    leaf = manager.set_work_effort_estimate(scope, leaf.id, 120, leaf.version)
    leaf = manager.set_actual_effort(scope, leaf.id, 150, leaf.version)
    leaf = manager.report_work_progress(scope, leaf.id, 50, leaf.version)
    unknown_progress = manager.set_work_effort_estimate(
        scope, unknown_progress.id, 180, unknown_progress.version
    )
    manager.complete_work_item(scope, unknown_progress.id, unknown_progress.version)
    zero = manager.set_work_effort_estimate(scope, zero.id, 0, zero.version)
    zero = manager.set_actual_effort(scope, zero.id, 1, zero.version)
    manager.report_work_progress(scope, zero.id, 0, zero.version)
    manager.report_work_progress(
        scope, unknown_estimate.id, 100, unknown_estimate.version
    )
    cancelled = manager.report_work_progress(
        scope, cancelled.id, 100, cancelled.version
    )
    manager.cancel_work_item(scope, cancelled.id, cancelled.version)
    archived = manager.report_work_progress(scope, archived.id, 100, archived.version)
    manager.archive_work_item(scope, archived.id, archived.version)
    baseline = manager.list_activity(scope).total

    children = manager.get_child_progress_summary(scope, project.id)
    assert (
        children.scope is AggregationScope.DIRECT_CHILDREN
        and children.average_reported_percent == 25
    )
    all_descendants = manager.get_descendant_progress_summary(scope, project.id)
    assert (
        all_descendants.included_count == 5
        and all_descendants.average_reported_percent == 43.75
    )
    leaves = manager.get_project_progress_summary(scope, project.id)
    assert leaves.scope is AggregationScope.LEAF_DESCENDANTS
    assert (
        leaves.included_count,
        leaves.excluded_count,
        leaves.reported_count,
        leaves.unknown_count,
    ) == (4, 2, 3, 1)
    assert leaves.average_reported_percent == 50 and leaves.coverage_ratio == 0.75
    weighted = manager.get_weighted_progress_summary(scope, project.id)
    assert weighted.weighted_percent == 50 and weighted.included_effort == 120
    assert (
        weighted.total_known_estimated_effort == 300
        and weighted.effort_coverage_ratio == 0.4
    )
    assert (
        weighted.unknown_progress_count,
        weighted.unknown_estimate_count,
        weighted.zero_effort_count,
    ) == (1, 1, 1)
    assert weighted.work_item_coverage_ratio == 0.25
    summary = manager.get_project_planning_summary(scope, project.id, as_of=AT)
    assert summary.total == 5 and summary.outstanding == 3
    assert summary.progress == leaves and summary.weighted_progress == weighted
    assert summary.effort.total_known_estimated_effort == 300
    assert summary.effort.total_known_actual_effort == 151
    assert summary.effort.effort_variance == 31
    assert summary.effort.effort_consumption_ratio == 151 / 120
    assert summary.effort.estimated_effort_coverage == 0.75
    assert summary.effort.actual_effort_coverage == 0.5
    historical = manager.get_project_progress_summary(
        scope, project.id, {"archive_state": "any"}, include_cancelled=True
    )
    assert historical.included_count == 6 and historical.excluded_count == 0
    empty = manager.get_project_planning_summary(scope, leaf.id, as_of=AT)
    assert (
        empty.progress.average_reported_percent is None
        and empty.progress.coverage_ratio is None
    )
    assert empty.weighted_progress.weighted_percent is None
    assert empty.effort.effort_consumption_ratio is None
    zero_only = manager.get_project_planning_summary(
        scope,
        project.id,
        {"estimated_minutes_to": 0},
        as_of=AT,
    )
    assert zero_only.weighted_progress.weighted_percent is None
    assert zero_only.weighted_progress.zero_effort_count == 1
    assert (
        zero_only.effort.comparable_count == 1 and zero_only.effort.effort_variance == 1
    )
    assert zero_only.effort.effort_consumption_ratio is None
    assert manager.get_work_item(scope, project.id) == project
    assert manager.list_activity(scope).total == baseline


def test_planning_coordination_retains_deferrals_and_readiness(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    prereq = manager.create_work_item({"title": "Prerequisite"})
    upstream = manager.create_work_item({"title": "Upstream"})
    target = manager.create_work_item({"title": "Dependent"})
    prereq = manager.update_work_planning(
        scope,
        prereq.id,
        {
            "planned_start_at": AT + HOUR,
            "planned_end_at": AT + 2 * DAY,
        },
        prereq.version,
    )
    upstream = manager.update_work_planning(
        scope,
        upstream.id,
        {
            "planned_end_at": AT + 3 * DAY,
        },
        upstream.version,
    )
    target = manager.update_work_planning(
        scope,
        target.id,
        {
            "priority": "critical",
            "planned_start_at": AT + HOUR,
            "planned_end_at": AT + 3 * HOUR,
            "due_at": AT + 2 * HOUR,
        },
        target.version,
    )
    manager.add_dependency(scope, target.id, prereq.id)
    manager.add_dependency(scope, prereq.id, upstream.id)
    deferred = manager.defer_work_item(
        scope, target.id, target.version, review_at=AT + DAY
    )
    assert deferred.planning == target.planning and deferred.deferral is not None
    assert deferred.disposition is Disposition.DEFERRED
    assert manager.list_deferred_overdue_work(scope, as_of=AT + DAY).items == [deferred]
    assert manager.list_deferred_work_due_soon(scope, as_of=AT).items == [deferred]
    assert manager.list_deferral_planning_conflicts(scope).items == [deferred]
    direct = manager.get_dependency_planning_conflicts(scope, target.id)
    assert {item.code for item in direct.items} == {
        PlanningConflictCode.PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_START,
        PlanningConflictCode.PREREQUISITE_PLANNED_END_AFTER_DEPENDENT_DUE,
    }
    assert (
        manager.get_dependency_planning_conflicts(
            scope, target.id, transitive=True
        ).total
        == 3
    )
    bounded = manager.get_dependency_planning_conflicts(
        scope, target.id, transitive=True, graph={"max_depth": 1}
    )
    assert bounded.truncated and bounded.total == 2
    assert {
        item.id for item in manager.list_work_with_planning_conflicts(scope).items
    } == {target.id, prereq.id}
    assert manager.list_work_items(scope, {"planning_conflict": False}).items == [
        upstream
    ]
    assert (
        manager.get_planning_context(
            scope, target.id, as_of=AT
        ).planning_conflicts.total
        == 4
    )
    resumed = manager.resume_deferred_work(scope, target.id, deferred.version)
    assert resumed.planning == target.planning
    assert not manager.get_dependency_readiness(scope, resumed.id).ready
    assert (
        manager.get_prioritized_actionable_work(
            scope, {"priority": "critical"}, as_of=AT
        ).total
        == 0
    )
    manager.complete_work_item(scope, prereq.id, prereq.version)
    assert manager.get_dependency_readiness(scope, resumed.id).ready
    assert manager.get_prioritized_actionable_work(
        scope, {"priority": "critical"}, as_of=AT
    ).items == [resumed]
    assert (
        manager.get_prioritized_actionable_work(
            scope,
            {"priority": "critical"},
            as_of=AT,
            require_planned_start=True,
        ).total
        == 0
    )
    assert manager.get_prioritized_actionable_work(
        scope,
        {"priority": "critical"},
        as_of=AT + HOUR,
        require_planned_start=True,
    ).items == [resumed]
    assert manager.get_prioritized_actionable_work(
        scope,
        {"priority": "critical"},
        as_of=AT,
        require_planned_start=False,
    ).items == [resumed]
    assert manager.get_work_item(scope, upstream.id) == upstream
    assert manager.get_work_item(scope, resumed.id) == resumed


def test_milestone_calendar_and_timeline_views(
    manager: WorkManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    parent = manager.create_work_item({"title": "Project"})
    milestone = manager.create_milestone(
        {
            "title": "Launch",
            "parent_id": parent.id,
            "planning": {
                "planned_start_at": AT - DAY,
                "planned_end_at": AT + DAY,
                "due_at": AT + 2 * DAY,
                "estimated_minutes": 0,
            },
        },
        idempotency_key="launch",
    )
    assert milestone.type_id == manager.resolve_work_type_by_key(scope, "milestone").id
    assert (
        milestone.parent_id == parent.id
        and manager.get_initial_effort_estimate(scope, milestone.id) == 0
    )
    assert manager.list_milestones(scope).items == [milestone]
    assert manager.list_upcoming_milestones(scope, as_of=AT).items == [milestone]
    assert manager.list_milestones(
        scope, {"overdue": True, "as_of": AT + 3 * DAY}
    ).items == [milestone]
    incomplete = manager.create_child_work_item(
        scope, parent.id, {"title": "Only start planned"}
    )
    incomplete = manager.update_work_planning(
        scope, incomplete.id, {"planned_start_at": AT}, incomplete.version
    )
    collection = manager.create_collection({"name": "Release", "kind": "release"})
    manager.add_collection_member(scope, collection.id, milestone.id)
    manager.add_collection_member(scope, collection.id, incomplete.id)
    manager.add_dependency(scope, milestone.id, incomplete.id)
    monkeypatch.setattr(
        "work_manager.application.lifecycle.operations.utc_now", lambda: AT + HOUR
    )
    completed = manager.complete_work_item(scope, incomplete.id, incomplete.version)
    assert manager.get_work_item(scope, milestone.id) == milestone
    assert manager.get_milestone_context(
        scope, milestone.id, as_of=AT
    ).dependency_readiness.ready
    with rejects(ErrorCode.RESOURCE_NOT_FOUND):
        manager.get_milestone_context(scope, completed.id)
    as_work: WorkItemQueryInput = {"collection_id": collection.id}
    calendar = manager.get_work_calendar(
        scope, AT - DAY, AT + 3 * DAY, as_work, timezone="Asia/Manila"
    )
    assert calendar.total == 5
    assert [entry.event_kind for entry in calendar.items] == [
        CalendarEventKind.PLANNED_START,
        CalendarEventKind.PLANNED_START,
        CalendarEventKind.PLANNED_END,
        CalendarEventKind.DUE,
        CalendarEventKind.MILESTONE,
    ]
    assert all(event.occurs_at.tzinfo is UTC for event in calendar.items)
    actual = manager.get_work_calendar(
        scope,
        AT,
        AT + DAY,
        events={"event_kinds": ["completed"], "limit": 1},
    )
    assert actual.items[0].occurs_at == completed.completed_at and actual.total == 1
    timeline = manager.get_work_timeline(scope, AT, AT + HOUR, as_work)
    assert timeline.total == 2
    entry = next(item for item in timeline.items if item.work_item_id == completed.id)
    assert entry.planned_end_at is None and entry.planned_start_at == AT
    assert entry.completed_at == completed.completed_at
    overlapping = manager.list_work_in_planning_horizon(
        scope,
        "custom_range",
        "UTC",
        AT,
        start=AT + HOUR,
        end=AT + 2 * HOUR,
        date_field="window",
    )
    assert overlapping.items == [milestone]
    summary = manager.get_collection_planning_summary(scope, collection.id, as_of=AT)
    assert summary.scope is AggregationScope.COLLECTION_MEMBERS
    assert summary.total == 2 and summary.upcoming_milestones == 1
    assert manager.list_unplanned_work(scope).items == [parent]
    assert manager.list_work_items(
        scope, {"estimated_minutes_from": 0, "estimated_minutes_to": 0}
    ).items == [milestone]
    assert manager.list_work_items(scope, {"missing_due_date": False}).items == [
        milestone
    ]


def test_bulk_planning_rolls_back_commands_and_versions() -> None:
    with open_work_manager(":memory:", max_batch_size=2) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        a, b, c = [
            manager.create_work_item({"title": name}) for name in ("A", "B", "C")
        ]
        before = manager.list_activity(scope).total
        invalid: list[SetEstimateEntry] = [
            {
                "work_item_id": a.id,
                "expected_version": a.version,
                "estimated_minutes": 45,
            },
            {
                "work_item_id": b.id,
                "expected_version": b.version,
                "estimated_minutes": -1,
            },
        ]
        with rejects(ErrorCode.BATCH_OPERATION_FAILED) as error:
            manager.bulk_set_effort_estimates(scope, invalid)
        assert error.value.details is not None and error.value.details["index"] == 1
        assert (
            manager.get_work_item(scope, a.id) == a
            and manager.list_activity(scope).total == before
        )
        with rejects(ErrorCode.BATCH_LIMIT_EXCEEDED):
            manager.bulk_set_effort_estimates(scope, [*invalid, invalid[0]])
        with rejects(ErrorCode.BATCH_OPERATION_FAILED):
            manager.bulk_set_work_priority(
                scope,
                [
                    {
                        "work_item_id": a.id,
                        "expected_version": a.version,
                        "priority": "high",
                    },
                    {
                        "work_item_id": a.id,
                        "expected_version": a.version + 1,
                        "priority": "low",
                    },
                ],
            )
        with rejects(ErrorCode.BATCH_OPERATION_FAILED):
            manager.bulk_set_due_dates(
                scope,
                [
                    {"work_item_id": a.id, "expected_version": a.version, "due_at": AT},
                    {
                        "work_item_id": b.id,
                        "expected_version": b.version + 1,
                        "due_at": AT,
                    },
                ],
            )
        a, b = manager.bulk_update_work_planning(
            scope,
            [
                {
                    "work_item_id": a.id,
                    "expected_version": a.version,
                    "patch": {"estimated_minutes": 45},
                },
                {
                    "work_item_id": b.id,
                    "expected_version": b.version,
                    "patch": {"estimated_minutes": 50},
                },
            ],
        ).items
        a, b = manager.bulk_set_work_priority(
            scope,
            [
                {
                    "work_item_id": a.id,
                    "expected_version": a.version,
                    "priority": "critical",
                },
                {
                    "work_item_id": b.id,
                    "expected_version": b.version,
                    "priority": "normal",
                },
            ],
        ).items
        a, b = manager.bulk_set_due_dates(
            scope,
            [
                {"work_item_id": a.id, "expected_version": a.version, "due_at": AT},
                {
                    "work_item_id": b.id,
                    "expected_version": b.version,
                    "due_at": AT + DAY,
                },
            ],
        ).items
        a, b = manager.bulk_report_progress(
            scope,
            [
                {
                    "work_item_id": a.id,
                    "expected_version": a.version,
                    "percent": 10,
                    "reason": "Update A",
                },
                {"work_item_id": b.id, "expected_version": b.version, "percent": 0},
            ],
        ).items
        assert a.version == b.version == 5
        assert a.definition_revision == b.definition_revision == 1
        assert (
            manager.list_work_progress_history(scope, a.id).items[0].reason
            == "Update A"
        )
        assert manager.get_work_item(scope, c.id) == c


@given(
    st.lists(
        st.tuples(
            st.one_of(st.none(), st.integers(0, 1000)),
            st.one_of(st.none(), st.integers(0, 1000)),
            st.one_of(st.none(), st.integers(0, 100)),
        ),
        max_size=35,
    )
)
@settings(max_examples=60, deadline=None)
def test_metrics_preserve_zero_unknown_and_comparable_sets(
    values: list[tuple[int | None, int | None, int | None]],
) -> None:
    rows = (
        PlanningSample(
            Priority.NONE,
            StatusCategory.PENDING,
            None,
            None,
            None,
            estimate,
            actual,
            percent,
            False,
            False,
        )
        for estimate, actual, percent in values
    )
    result = summarize_planning(
        rows,
        AggregationScope.LEAF_DESCENDANTS,
        candidate_count=len(values),
        include_cancelled=False,
        as_of=AT,
        due_soon_until=AT + DAY,
        milestones_until=AT + DAY,
    )
    weighted = [
        (estimate, percent)
        for estimate, _, percent in values
        if estimate and percent is not None
    ]
    denominator = sum(estimate for estimate, _ in weighted)
    assert result.weighted_progress.weighted_percent == (
        sum(estimate * percent for estimate, percent in weighted) / denominator
        if denominator
        else None
    )
    comparable = [
        (estimate, actual)
        for estimate, actual, _ in values
        if estimate is not None and actual is not None
    ]
    assert result.effort.effort_variance == (
        sum(actual - estimate for estimate, actual in comparable)
        if comparable
        else None
    )
    progress = [percent for _, _, percent in values if percent is not None]
    assert result.progress.average_reported_percent == (
        sum(progress) / len(progress) if progress else None
    )
    assert result.progress.unknown_count == len(values) - len(progress)
