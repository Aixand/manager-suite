# Organize work

Create a project for the work tree and use a collection to group items across projects.
A task can belong to a release without moving out of its project.

Projects use the workspace’s `project` work type. Any work type can have children. Each
item has at most one parent and can belong to several collections.

```python
from work_manager import open_work_manager

with open_work_manager(":memory:") as manager:
    workspace_id = manager.initialize_storage().defaults.workspace_id
    project_type = manager.resolve_work_type_by_key(workspace_id, "project")
    project = manager.create_work_item(
        {"title": "Improve search", "type_id": project_type.id}
    )
    task = manager.create_child_work_item(
        workspace_id, project.id, {"title": "Profile queries"}
    )
    release = manager.create_collection({"name": "0.2 release", "kind": "release"})
    membership = manager.add_collection_member(workspace_id, release.id, task.id)
    print(manager.get_work_subtree(workspace_id, project.id))
    print(manager.list_collection_members(workspace_id, release.id).items)
```

## Move items and manage membership

- `move_work_item` and `move_collection` accept `None` to move to the root. Both require
  the current resource version. `reorder_work_item` uses sibling work-item IDs as
  anchors. `reorder_collection_member` uses membership IDs from the same collection.
  Supply `before_id` or `after_id` as appropriate. Supplying neither moves to the end.
  Reordering one representation preserves the other.
- Collection creation supports an `idempotency_key`. Repeated membership addition
  returns the canonical membership. Use `remove_collection_member` with the membership
  ID and version. Adding the same pair again restores the original membership and
  position. Direct collection reads return current work-item data.

## Read a tree

- `list_root_work_items` and `list_children` follow structural position. Ancestors are
  ordered from root to immediate parent. Descendants use depth-first order and accept
  `max_depth`, `limit`, and `offset`. A capped work-item path returns the suffix ending
  at the selected item and reports omitted ancestors via its `offset`.
- Tree depth starts at zero for the selected node or workspace roots. Trees default to a
  depth of 20 and up to 200 nodes. Nodes expose `has_more_children` and workspace trees
  expose `truncated`. Collection trees order siblings by name and ID.

## Archive, delete and restore

- An archived item, ancestor, or workspace makes work effectively archived. Historical
  reads can include archived or deleted records. Counts use the supplied visibility
  filters. Structural leaves disregard deleted direct children and count archived direct
  children. Visible leaves consider the current query visibility.
- Parent deletion requires bottom-up deletion or explicit reparenting. Restoring a child
  requires an available parent and workspace. Collection lifecycle operations retain
  member work items. Work-item lifecycle operations retain memberships for historical
  retrieval.
- Work-item lists support `parent_id`, `root_only`, `leaf_only`, `leaf_kind`,
  `ancestor_id`, `collection_id`, and `type_key`. Collection lists support `kind`,
  `parent_collection_id`, and `root_only`. The effective archive and deletion filters
  compose with pagination. `get_organization_context` returns the workspace, parent, and
  pages of ancestors, direct children, and memberships.

Use `export_collection` and `export_membership` from `work_manager.application` for
validated JSON-compatible documents. Organization activity uses the same append-only
event history as the core resources.
