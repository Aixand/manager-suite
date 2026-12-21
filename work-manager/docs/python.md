# Embedded Python API

Use `open_work_manager` for local access to SQLite. The
[getting started guide](getting-started.md) shows how to initialize a database and reopen it.

## Common operations

| Resources | Operations |
| --- | --- |
| Workspaces | `create_workspace`, `get_workspace`, `list_workspaces`, `update_workspace`, `archive_workspace`, `unarchive_workspace` |
| Work items | `create_work_item`, `get_work_item`, `list_work_items`, `update_work_item`, `archive_work_item`, `unarchive_work_item`, `delete_work_item`, `restore_work_item` |
| Defaults and lookup | `get_workspace_defaults`, `list_work_types`, `get_work_type`, `resolve_work_type_by_key`, `list_status_definitions` |
| Activity | `list_activity` |

A work item starts as a pending task. Set `workspace_id` on the creation command or in
the caller context to use another workspace. Context can also specify a workspace-scoped
`actor_id`, `reason`, and `correlation_id`. The workspace system actor supplies
attribution when the caller omits an actor.

## Update a resource safely

Use the latest `version` as `expected_version` when mutating an existing resource. Read
the resource again if a mutation raises `WorkManagerError` with code `VERSION_CONFLICT`.
Creation accepts an optional `idempotency_key`. Repeating equivalent input with the same
key and scope returns the original resource identity.

Updates keep omitted fields, replace supplied metadata, and use an empty metadata object
to clear it. Pass `None` to clear a work item's `intent` or `expected_outcome`.
Workspace and work-item descriptions use an empty string to clear them.

## Find hidden items and page through lists

Lists have an offset, a limit from 1 to 200, a filtered total, and a `has_more` flag.
They default to newest creation timestamp first and use the ID for ties. Work-item
queries can filter by type, status, exact title, and inclusive creation or modification
timestamp ranges. `archive_state` and `deletion_state` accept `active`, `any`, or
`only`. To retrieve a hidden item directly, use `include_archived=True`,
`include_deleted=True`, or both, according to its states.

Use `export_workspace`, `export_work_item`, and `export_activity` from
`work_manager.application` for validated JSON-compatible documents. See the
[logical schema](../work-manager.schema.json) for resource shapes.
