# Capture and refine work

Capture a note in the inbox, then classify it as an investigation in the backlog. The
original note remains available after triage.

```python
from work_manager import open_work_manager

with open_work_manager(":memory:") as manager:
    workspace_id = manager.initialize_storage().defaults.workspace_id
    captured = manager.quick_capture(
        {"content": "Investigate search latency\nNotes from profiling go here."},
        idempotency_key="profiling-42",
    )
    triaged = manager.triage_work_item(
        workspace_id,
        captured.id,
        {"type_key": "investigation", "maturity": "defined", "disposition": "backlog"},
        expected_version=captured.version,
    )
    print(manager.list_backlog(workspace_id, {"maturity": "defined"}).items)
    print(manager.get_intake_context(workspace_id, triaged.id).original_content)
```

## Keep the original request

- `quick_capture` derives a title from the first nonempty line, capped at 120 Unicode
  code points. The original content stays verbatim in provenance. The current
  description and references can evolve independently. `capture_discovered_work` and
  `create_follow_up_work` use an existing source item in the resolved workspace. Supply
  caller workspace context for sources outside the default workspace.
- `triage_work_item` applies field changes and collection additions or removals
  together. `refine_work_item` replaces the current references when supplied, while
  triage appends distinct references. Classification uses the same operation as
  `change_work_item_type`. Material definition changes increment the definition
  revision. Completed and cancelled work can be extended through follow-up or
  superseding work.

## Choose a queue

- Use `set_work_maturity` and `set_work_disposition` independently. The inbox, backlog,
  deferred, and selected views query disposition. Deferral stores actor, reason, and
  optional `review_at`. `list_deferred_work_due_for_review` uses the current time or an
  explicit `as_of` cutoff. Leaving deferred disposition clears the current deferral
  details. Selection records intent for further work.
- `mark_duplicate` points to the direct canonical item. `supersede_work_item` points
  from the replacement to the previous item. `list_duplicate_history`, intake context,
  and activity retain historical information. Intake views exclude active duplicates,
  superseded records, and terminal work by default. Override with `duplicate_state`,
  `supersession_state`, and `include_terminal`. Ordinary work-item queries and
  historical visibility flags provide direct access to retained records.

## Process a batch

- `bulk_capture`, `bulk_triage`, and `bulk_set_disposition` are atomic. Use
  `open_work_manager(..., max_batch_size=100)` to configure the limit, which also
  applies to `decompose_work_item`. Errors identify failed entries by zero-based index.
  Bulk capture accepts ordinary quick-capture commands and tagged `quick_capture`,
  `discovered`, or `follow_up` commands in one workspace. Pass `idempotency_key` to
  creation or decomposition for replay with the original resource IDs.
- `get_intake_summary` groups the full filtered result by disposition, maturity, origin,
  and work-type key. `get_intake_context` includes organizational context, original
  content, source work, direct duplicate and supersession links, current deferral, and
  paginated activity.
