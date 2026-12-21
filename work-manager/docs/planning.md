# Plan and prioritize work

Give a task a deadline and an estimate, record progress and find work due in the next seven days.

```python
from datetime import UTC, datetime, timedelta

from work_manager import open_work_manager

with open_work_manager(":memory:") as manager:
    workspace_id = manager.initialize_storage().defaults.workspace_id
    now = datetime.now(UTC)
    item = manager.create_work_item({"title": "Review the integration"})
    planned = manager.update_work_planning(
        workspace_id,
        item.id,
        {
            "priority": "high",
            "due_at": now + timedelta(days=3),
            "estimated_minutes": 90,
        },
        item.version,
    )
    manager.report_work_progress(workspace_id, planned.id, 25, planned.version)
    print(manager.list_due_soon_work(workspace_id, as_of=now).items)
```

## Sort work and interpret dates

- Planning is optional. Priority order is critical, high, normal, low, then none. Equal
  priorities sort by oldest creation time and ID. A secondary sort can use due date
  ascending with missing dates last, or modification time descending.
  `get_dependency_order(..., priority_tiebreak=True)` chooses the highest-priority work
  item whose included prerequisites have been ordered. Its dependency layers still
  describe graph structure.
- Planned start, planned end, and due date are independent of lifecycle timestamps.
  Planning uses timezone-aware timestamps. The planning-window and deadline setters also
  accept dates with an explicit IANA time zone, as do range queries. Date-only setters
  use the beginning of the specified local date. Date bounds use local midnight,
  selecting the earliest valid instant at an ambiguous or skipped boundary. Today, the
  Monday-based current week, and the current month use local calendar boundaries.
  Rolling horizons use elapsed UTC time. All planning date ranges include the start and
  exclude the end.
- Overdue means an outstanding item's deadline is earlier than `as_of`. Due soon covers
  deadlines from `as_of` up to the end of the supplied window, seven elapsed days by
  default. A completion event records its applicable deadline. After reopening,
  `last_completion` supplies that historical comparison even if the current deadline
  changes.

## Read effort and progress

- Estimates and actual effort are in integer minutes. `None` means unknown and zero is
  an explicit value. Give a reason when reducing or clearing actual effort or reported
  progress. Use `correct_actual_effort` or `correct_work_progress` for terminal work.
  Additive effort accepts an idempotency key and uses the current resource on replay.
  The effort and progress histories retain the original changes.
- Project aggregates default to structural leaf descendants. Collection planning
  summaries cover direct members. Archived, deleted, and cancelled items are excluded
  from progress and effort aggregates by default. Ordinary progress averages known
  reports. Weighted progress uses positive estimates with a known percentage, and effort
  variance and consumption use only comparable estimate and actual pairs. Coverage
  indicates missing data.

## Check schedules and conflicts

- Milestones are ordinary work items with the built-in milestone type. The upcoming view
  defaults to 30 elapsed days and uses the deadline, planned end, or planned start in
  that order. Calendar entries include individual planning dates, milestone dates, and
  deferral reviews. Request actual lifecycle events through `events={"include_actual":
  True}` or a list of event kinds. Timelines group matched dates by the supplied
  timezone and retain planned and actual timestamps separately.
- Planning conflicts include a planned end after a deadline, a deferral review after a
  deadline, and a direct prerequisite planned to finish after the dependent's planned
  start or deadline. `get_prioritized_actionable_work` supports
  `require_planned_start=True` to include work with a reached or unspecified planned
  start. Both planning and actionable queries reflect the current persisted snapshot.
- Bulk planning mutations require each target's expected version. The batch rolls back
  if any command fails. `get_planning_context` returns readiness, conflict details, and
  bounded descendant metrics.
