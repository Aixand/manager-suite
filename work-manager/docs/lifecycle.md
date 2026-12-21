# Manage the work lifecycle

Start a task, complete it and reopen it with a reason. Each transition uses the version
returned by the previous write.

New workspaces provide To Do, In Progress, Paused, Done, and Cancelled. Custom statuses
belong to one of four categories `pending`, `active`, `completed`, or `cancelled`.
Paused is an active status. Status definitions have stable IDs and keys, and their
display names can change.

```python
from work_manager import open_work_manager

with open_work_manager(":memory:") as manager:
    workspace_id = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Review search performance"})
    active = manager.start_work_item(workspace_id, item.id, item.version)
    done = manager.complete_work_item(workspace_id, active.id, active.version)
    reopened = manager.reopen_work_item(
        workspace_id, done.id, done.version, reason="The slow query returned"
    )
    print(manager.get_lifecycle_context(workspace_id, reopened.id))
```

## Configure transitions

- Use `get_workspace_lifecycle` to read the current configuration and its workspace
  version. Use `set_workspace_lifecycle_defaults` to change the initial, start, pause,
  resume, completion, cancellation, or reopening mapping. Flexible mode is the default
  and honors any configured reason requirement. Restricted mode also requires an enabled
  rule for every status change. Create rules with `create_status_transition` and inspect
  available destinations with `list_allowed_transitions`. An entry with
  `reopening_required` requires the dedicated reopen operation and a reason.
- `transition_work_item` and the start, pause, resume, complete, cancel, and reopen
  methods use the same transition rules and optimistic version checks. Completion and
  cancellation preserve disposition and maturity for historical reads. Reopening
  defaults to backlog. To reopen into deferred disposition, supply `deferral` with a
  reason and an optional `review_at` timestamp.

## Read status history

- Lifecycle changes preserve the definition revision and leave related work items
  independent. Inspect initial start, latest status change, current completion, and
  current cancellation through work-item reads. Query the append-only snapshots with
  `list_lifecycle_history`. The event `work_item.lifecycle_resumed` records resuming a
  paused status. The existing `work_item.resumed` event records a change out of deferred
  disposition.
- Work-item lists filter by status ID or key, category, terminal state, and lifecycle
  timestamp ranges. `list_paused_work` uses the configured pause status, and
  `list_active_work` includes it. Workspace, collection, direct-child, and descendant
  summaries count matching persisted work. Their ratios describe the included status
  distribution and are `None` when the result set contains no work items.

## Retire a status

- Replace any affected default mappings before retiring a status. Retired statuses
  retain their IDs and existing references. `migrate_status_references` moves an
  explicit batch to an active status in the same category, preserving first-started and
  terminal timestamps. Bulk transition, completion, cancellation, and reopening use the
  shared batch limit and roll back together if any command fails.
- Use `export_status_definition`, `export_status_transition`, and
  `export_lifecycle_configuration` from `work_manager.application` for validated
  JSON-compatible documents.
