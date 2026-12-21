# Reuse work definitions and apply bulk changes

Create a task from a parameterized template, save a query for it and preview a priority
change before applying it.

```python
from work_manager import open_work_manager
from work_manager.application import BulkWorkMutationInput, QuerySpecInput

with open_work_manager(":memory:") as manager:
    workspace = manager.initialize_storage().defaults.workspace_id
    template = manager.create_work_template(
        workspace,
        {
            "name": "Release review",
            "definition": {"title": "Review {{release}}"},
            "parameters": [{"key": "release", "type": "string", "required": True}],
        },
    )
    instance = manager.instantiate_work_template(
        workspace,
        template.id,
        {"parameters": {"release": "2027.1"}},
        idempotency_key="release-2027.1",
    )
    query: QuerySpecInput = {
        "grammar_version": 1,
        "family": "work_item",
        "where": {"field": "id", "op": "eq", "value": str(instance.root_id)},
    }
    saved = manager.create_saved_view(
        workspace, {"name": "Release review", "filter": query}
    )
    request: BulkWorkMutationInput = {
        "selection": {"query": query},
        "command_type": "set_work_priority",
        "payload": {"priority": "high"},
    }
    preview = manager.preview_bulk_work_mutation(workspace, request)
    if preview.valid and preview.selection is not None:
        manager.bulk_mutate_work_items(
            workspace,
            {**request, "selection_token": preview.selection.selection_token},
        )
    page = manager.execute_saved_view(workspace, saved.id)
    print(page.total)
```

## Reuse definitions

- Use `preview_template_instantiation` to resolve parameters and validate placement
  before creating work. A template can hold an ordered hierarchy and internal
  dependencies. Each instantiation creates an independent work definition at version
  one, including any acceptance criteria. The work retains the exact source template
  content revision.
- Use `duplicate_work_item`, `clone_work_subtree`, or `create_template_from_work` to
  reuse existing definitions. Specify `metadata_keys` to copy selected metadata. Copies
  start with new identities and default lifecycle and intake state. Clone options
  control which internal associations, external prerequisites, memberships, assignments,
  and dates are copied.

## Schedule recurring work

- Recurrences pin a template revision and accept daily, weekly, monthly, and yearly
  calendar schedules in an IANA timezone. Preview future occurrences with
  `preview_recurrence_occurrences`. Call `materialize_recurrence_occurrence` for a due
  occurrence or `materialize_due_occurrences` for bounded catch-up. Missing local times
  and invalid calendar dates are skipped. Ambiguous local times use the first
  occurrence.

## Save a view and update a selection

- Saved views store the discovery query and optional presentation preferences. Execution
  uses the current caller and read cut. Bulk query previews pin the matched identities,
  versions, and evaluation time. Use the preview token to execute the reviewed
  selection, or set `fresh_selection=True` to resolve the query again at execution. A
  stale token returns `BULK_SELECTION_STALE`.
- Heterogeneous bulk commands execute in input order within one SQLite transaction.
  Canonical validation determines the result of each command. A failed command rolls
  back the batch, and the response distinguishes rolled-back commands, the failed
  command, and commands that were never attempted.
