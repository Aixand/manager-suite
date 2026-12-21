# Coordinate dependencies and blockers

A dependency connects a task to work that must finish first. Use an explicit blocker
when the condition is external, such as waiting for a vendor response.

```python
from work_manager import open_work_manager

with open_work_manager(":memory:") as manager:
    workspace_id = manager.initialize_storage().defaults.workspace_id
    prerequisite = manager.create_work_item({"title": "Publish API contract"})
    dependent = manager.create_work_item({"title": "Build integration"})
    manager.add_dependency(workspace_id, dependent.id, prerequisite.id)
    print(manager.get_dependency_readiness(workspace_id, dependent.id).blockers)
    manager.complete_work_item(workspace_id, prerequisite.id, prerequisite.version)
    print(manager.list_actionable_work(workspace_id).items)
```

## Read relationship directions

| Relationship | Direction and meaning |
| --- | --- |
| `relates_to` | Symmetric association, stored once in ID order. |
| `depends_on` | Dependent to required prerequisite. The graph is acyclic. |
| `duplicates` | Duplicate to canonical work. A duplicate has one active canonical target. The graph is acyclic. |
| `supersedes` | Replacement to previous work. Previous work has one active replacement. The graph is acyclic. |
| `contributes_to` | Contributor to receiving work. Contributions can form cycles. |

## Maintain links

- All five kinds connect work items within one workspace. Use `create_relationship`,
  `update_relationship`, `remove_relationship`, and `restore_relationship` with the
  relationship version where required. Recreation of an equivalent removed link restores
  its identity. Historical queries use `include_removed=True` for a direct read or
  `removal_state="any"` for a list. Endpoint archival or soft deletion preserves the
  relationship.
- A dependency is satisfied when its prerequisite is completed and eligible. Archived
  completed work can satisfy prerequisites. Deleted, incomplete, cancelled, duplicate,
  and superseded work produce blocker reasons. Use `replace_dependency` to change an
  obsolete prerequisite explicitly.
- Use `create_work_blocker` for an external condition. Resolving one blocker leaves
  other blockers active. `get_dependency_readiness` and `list_blockers` report the
  current state, with full counts and paginated details. `get_coordination_context` also
  flags completed prerequisites that have blockers of their own.

## Find actionable work

- `get_dependency_graph` and `get_dependency_paths` accept depth, node, and edge limits.
  Graph directions are `outgoing` for prerequisites, `incoming` for dependents, and
  `both` for both. Transitive list methods omit the root from the node collection.
  `get_dependency_order` reports external prerequisites and can include them in its
  deterministic topological order. `preview_dependency_change` reports hypothetical
  changes to direct readiness and identifies potential downstream impact.
- `list_ready_work` tests dependency readiness. `list_actionable_work` also checks
  resource availability and excludes terminal, duplicate, superseded, paused, and
  deferred work. Use `profile="external_consumer"` to require pending, selected, and
  prepared work. Query results are read snapshots and can become stale before work is
  changed.
- Use `bulk_create_relationships`, `bulk_add_dependencies`, and the corresponding bulk
  removal methods for atomic batches. Creation accepts an optional idempotency key. Each
  dependency is validated against the graph as it exists at its point in the batch.
- Use `export_relationship` and `export_work_blocker` for validated JSON-compatible resource documents.
