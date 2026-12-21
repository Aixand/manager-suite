# Assign responsibility and review workload

Keep a project lead responsible for the work while delegating its execution to a build
agent. Inspect the workload before ending the assignment.

```python
from work_manager import open_work_manager

with open_work_manager(":memory:") as manager:
    scope = manager.initialize_storage().defaults.workspace_id
    lead = manager.create_actor(
        {"key": "lead", "name": "Project Lead", "kind": "human"}
    )
    agent = manager.create_actor(
        {"key": "build", "name": "Build Agent", "kind": "agent"}
    )
    item = manager.create_work_item({"title": "Build the integration"})
    owner = manager.set_work_owner(scope, item.id, lead.id)
    delegated = manager.delegate_work(
        scope,
        item.id,
        lead.id,
        agent.id,
        "assignee",
        owner.version,
        {"actor_id": lead.id},
        source_assignment_id=owner.id,
    )
    print(manager.get_actor_workload(scope, agent.id))
    print(
        manager.get_work_accountability_context(scope, item.id).accountability.assignees
    )
    manager.end_assignment(scope, delegated.id, delegated.version, reason="Handed back")
```

## Identify the caller

- Actor keys and kinds are immutable. Keys and external identity pairs are unique within
  a workspace. Actor names, descriptions, and metadata can change independently of
  assignments. The human, agent, system, and group classifications describe
  participants. External identity pairs correlate records across tools.
- `CallerContext.actor_id` identifies the actor performing the mutation. The default is
  the workspace's active system actor. Use `set_workspace_system_actor` with the
  workspace version before retiring the current default. Retiring an actor keeps their
  identity, activity, mappings, and assignments available. `get_actor_retirement_impact`
  lists open responsibilities and affected projects and collections.

## Transfer or delegate work

- Work can have one owner, multiple assignees, and distinct contributor, reviewer,
  approver, and watcher responsibilities. When changing an existing owner, pass the
  current owner assignment ID and version. A null expected owner ID means the work is
  expected to be unowned. Ownership and assignments have their own versions and leave
  the work item's version and definition revision intact.
- Ending a period stores its actor, timestamp, and optional reason. Reassignment and
  ownership transfer atomically end the previous period and create a new one. Delegation
  keeps the source period and records its ID on the new assignment. Work lifecycle,
  hierarchy, and collection changes preserve responsibility periods. Use
  `list_assignment_history` to retrieve active and ended periods.

## Interpret workload counts

- Actor work queries default to active responsibility periods and available nonterminal
  work. Use `assignment_state="ended"` or `"any"` for history and
  `include_terminal=True` for terminal items. `list_actor_work_details` returns a page
  of matching assignment periods for each work item. Unowned and unassigned filters
  check for active owner and assignee periods respectively, including periods held by
  inactive actors.
- Workload counts use one evaluation timestamp and the existing due-date and dependency
  rules. Ownership and the other roles have separate counts. Pending, active, paused,
  ready, blocked, disposition, deadline, and effort counters describe assignee work. The
  full associated estimated effort is counted per assignee and once per work item in
  scope totals. Missing estimates have a separate count. Project summaries include the
  project and its descendants. Collection summaries include direct members.
- Accountability diagnostics identify missing ownership and assignees and track inactive
  participants by role. Missing reviewers and approvers appear when explicitly
  requested. Context reads have nested page limits, truncation indicators, and a bounded
  ancestor view. Use the `export_*` helpers in `work_manager.application` for validated
  JSON-compatible resources and contexts.
- Bulk assignment operations are atomic. Creation batches accept an idempotency key. A
  failed command returns its zero-based index and structured cause.
