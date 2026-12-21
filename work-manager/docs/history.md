# Inspect and restore recorded history

Compare two versions of a task description and preview a restoration. Applying the
preview records a new change and preserves the earlier revisions.

```python
from work_manager import open_work_manager
from work_manager.application import export_revision_comparison

with open_work_manager(":memory:") as manager:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Review release notes"})
    target = {"kind": "work_item", "id": item.id}
    original = manager.get_resource_revision(scope, target, 1, "work_definition")
    updated = manager.update_work_item(
        scope,
        item.id,
        {"description": "Include the migration instructions."},
        item.version,
    )
    comparison = manager.compare_work_definition_revisions(
        scope, item.id, original.revision_number, updated.definition_revision
    )
    print(export_revision_comparison(comparison)["changes"])
    preview = manager.preview_revision_restoration(scope, original.id)
    if preview.changes and not preview.validation_errors:
        manager.restore_work_definition_revision(
            scope,
            item.id,
            {
                "source_revision_id": original.id,
                "expected_version": updated.version,
                "reason": "Move the migration instructions to a separate task.",
            },
        )
```

## Compare recorded versions

- Resource-state revision numbers follow each resource's optimistic version. Work
  definitions and knowledge content keep their own counters. The history API indexes
  existing immutable work baselines and decision content. Assignments, memberships,
  relationships, criteria, blockers, and status definitions retain their own histories.
- Compare snapshots with JSON Pointer paths such as `/metadata/release`. An addition
  includes its new value, a removal includes its previous value, and a replacement
  includes both. A present null is an explicit value. Set `include_system=True` to
  compare version and timestamp fields. Use `get_resource_as_of` or
  `get_resource_at_version` to retrieve recorded state and coverage.

## Follow related changes

- Activity preserves its target, actor, original payload, structured field changes, and
  affected versions. An operation ID groups events committed in one transaction.
  Caller-supplied correlation IDs can also connect separate transactions.
  `get_project_timeline` labels descendant activity and related knowledge. Supply
  `as_of` to select recorded relationships at a historical point. Without it,
  related-resource scopes come from the latest recorded relationships.

## Understand restoration limits

- Work restoration applies the historical definition and reconciles its complete
  criterion set. It increments the current version and, when applicable, the definition
  revision. Knowledge restoration applies eligible content and keeps protected decisions
  subject to decision replacement rules. Workspace restoration covers name, description,
  and metadata. Restoring identical eligible content leaves the version intact.
- Historical context reports related records known at its anchor, later records, and
  unavailable coverage. Evidence keeps both its observation and registration times. The
  repository retains immutable snapshots and original assertions indefinitely. Use
  `check_history_integrity` to review inconsistencies and coverage gaps, and
  `get_history_storage_summary` to inspect counts and stored snapshot and change-set
  sizes.
