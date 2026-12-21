from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from pydantic import TypeAdapter

from work_manager import ErrorCode, WorkManager, WorkManagerError, schema
from work_manager.application import (
    ActorPatch,
    AssignmentPatch,
    CreateActor,
    CreateAssignment,
    ExternalIdentityInput,
    export_actor,
    export_actor_context,
    export_actor_retirement_impact,
    export_assignment,
    export_assignment_context,
    export_external_identity,
    export_work_accountability_context,
    export_workload_summary,
)
from work_manager.core.accountability import AccountabilityIssueKind, AssignmentRole
from work_manager.core.shared import ActivityType, ActorKind

AT = datetime(2027, 3, 14, 12, tzinfo=UTC)


@contextmanager
def fails(code: ErrorCode) -> Generator[None, None, None]:
    with pytest.raises(WorkManagerError) as failure:
        yield
    assert failure.value.code is code


def test_actor_identity_defaults_and_workspace_scope(manager: WorkManager) -> None:
    defaults = manager.initialize_storage().defaults
    scope = defaults.workspace_id
    system = manager.get_actor(scope, defaults.system_actor_id)
    assert system.key == "system" and system.kind is ActorKind.SYSTEM
    assert system.active
    assert manager.get_actor_retirement_impact(
        scope, system.id
    ).required_default_references == ("system_actor_id",)
    with fails(ErrorCode.ACTOR_REQUIRED_BY_DEFAULT):
        manager.deactivate_actor(scope, system.id, system.version)

    command: CreateActor = {"key": "build-agent", "name": "Build", "kind": "agent"}
    agent = manager.create_actor(command, idempotency_key="agent")
    assert manager.create_actor(command, idempotency_key="agent") == agent
    with fails(ErrorCode.IDEMPOTENCY_CONFLICT):
        manager.create_actor({**command, "name": "Changed"}, idempotency_key="agent")
    with fails(ErrorCode.ACTOR_KEY_CONFLICT):
        manager.create_actor(command)
    with fails(ErrorCode.VALIDATION_ERROR):
        manager.create_actor(cast(CreateActor, {**command, "kind": "robot"}))

    human = manager.create_actor({"key": "person", "name": "Person", "kind": "human"})
    group = manager.create_actor({"key": "team", "name": "Team", "kind": "group"})
    assert {actor.kind for actor in manager.list_actors(scope).items} == set(ActorKind)
    assert manager.list_actors(scope, {"kind": "group"}).items == [group]
    with fails(ErrorCode.IMMUTABLE_FIELD):
        manager.update_actor(
            scope, agent.id, cast(ActorPatch, {"key": "changed"}), agent.version
        )
    with fails(ErrorCode.IMMUTABLE_FIELD):
        manager.update_actor(
            scope, agent.id, cast(ActorPatch, {"kind": "human"}), agent.version
        )
    updated = manager.update_actor(
        scope,
        agent.id,
        {"description": "Build checks", "name": "Builder"},
        agent.version,
    )
    assert updated.id == agent.id and updated.key == agent.key
    assert updated.version == agent.version + 1
    assert manager.get_actor(scope, agent.id) == updated
    assert manager.update_actor(scope, agent.id, {}, updated.version) == updated
    with fails(ErrorCode.VERSION_CONFLICT):
        manager.update_actor(scope, agent.id, {"name": "Stale"}, agent.version)

    workspace = manager.get_workspace(scope)
    with fails(ErrorCode.INVALID_REFERENCE):
        manager.set_workspace_system_actor(scope, human.id, workspace.version)
    replacement = manager.create_actor(
        {"key": "new-default", "name": "Default", "kind": "system"}
    )
    assert (
        manager.set_workspace_system_actor(
            scope, replacement.id, workspace.version
        ).system_actor_id
        == replacement.id
    )
    assert not manager.deactivate_actor(scope, system.id, system.version).active
    fallback = manager.create_work_item({"title": "Fallback attribution"})
    assert fallback.created_by == replacement.id
    assert manager.initialize_storage().defaults.system_actor_id == replacement.id

    other = manager.create_workspace({"name": "Other"})
    foreign = manager.create_actor({**command, "workspace_id": other.id})
    assert foreign.id != agent.id and foreign.key == agent.key
    with fails(ErrorCode.ACTOR_NOT_FOUND):
        manager.get_actor(scope, foreign.id)
    with fails(ErrorCode.INVALID_REFERENCE):
        manager.update_actor(
            scope,
            updated.id,
            {"name": "Invalid"},
            updated.version,
            {"actor_id": foreign.id},
        )


def test_external_identity_and_attribution_survive_retirement(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    mapping: ExternalIdentityInput = {"namespace": "carrier", "external_id": "agent-1"}
    operator = manager.create_actor(
        {
            "key": "operator",
            "name": "Operator",
            "kind": "agent",
            "external_identities": [mapping],
        }
    )
    assigned = manager.create_actor(
        {"key": "participant", "name": "Participant", "kind": "group"}
    )
    assert (
        manager.resolve_actor_by_external_identity(scope, "carrier", "agent-1")
        == operator
    )
    with fails(ErrorCode.EXTERNAL_IDENTITY_CONFLICT):
        manager.add_actor_external_identity(
            scope, assigned.id, mapping, assigned.version
        )
    with fails(ErrorCode.EXTERNAL_IDENTITY_CONFLICT):
        manager.create_actor(
            {
                "key": "conflict",
                "name": "Conflict",
                "kind": "agent",
                "external_identities": [mapping],
            }
        )
    assert not manager.list_actors(scope, {"key": "conflict"}).items
    same = manager.add_actor_external_identity(
        scope, operator.id, mapping, operator.version
    )
    assert same == operator
    extra: ExternalIdentityInput = {"namespace": "automation", "external_id": "runner"}
    attached = manager.add_actor_external_identity(
        scope, operator.id, extra, operator.version
    )
    assert manager.list_actor_external_identities(scope, operator.id).total == 2
    removed = manager.remove_actor_external_identity(
        scope, operator.id, extra, attached.version
    )
    with fails(ErrorCode.EXTERNAL_IDENTITY_NOT_FOUND):
        manager.resolve_actor_by_external_identity(scope, "automation", "runner")

    item = manager.create_work_item(
        {
            "title": "Attributed work",
            "provenance": {"origin": "imported", "source_actor_id": assigned.id},
        },
        {"actor_id": operator.id},
    )
    period = manager.assign_work_item(
        scope,
        item.id,
        assigned.id,
        {"actor_id": operator.id, "correlation_id": "request"},
    )
    authored = manager.get_actor_activity(scope, operator.id)
    event = next(event for event in authored.items if event.target.id == period.id)
    assert event.actor_id == period.created_by == item.created_by == operator.id
    assert (
        period.actor_id == assigned.id
        and item.provenance.source_actor_id == assigned.id
    )
    assert event.correlation_id == "request"
    assert manager.get_actor_activity(scope, assigned.id).total == 0
    assert (
        manager.get_actor_activity(scope, assigned.id, {"include_targeted": True}).total
        == 1
    )
    renamed = manager.update_actor(
        scope, assigned.id, {"name": "Renamed"}, assigned.version
    )
    assert renamed.name.value == "Renamed"
    assert manager.get_work_item(scope, item.id) == item
    assert manager.get_assignment(scope, period.id) == period

    retired = manager.deactivate_actor(scope, operator.id, removed.version)
    assert not retired.active and retired.id == operator.id
    assert (
        manager.resolve_actor_by_external_identity(scope, "carrier", "agent-1")
        == retired
    )
    assert manager.get_actor_activity(scope, operator.id).items == authored.items
    with fails(ErrorCode.INVALID_REFERENCE):
        manager.create_work_item(
            {"title": "Inactive operator"}, {"actor_id": operator.id}
        )
    with fails(ErrorCode.ACTOR_INACTIVE):
        manager.assign_work_item(scope, item.id, operator.id)
    restored = manager.reactivate_actor(scope, operator.id, retired.version)
    assert restored.active and restored.key == operator.key
    assert manager.get_assignment(scope, period.id) == period
    assert export_actor(restored)["key"] == operator.key
    [identity] = manager.list_actor_external_identities(scope, operator.id).items
    assert export_external_identity(identity)["actor_id"] == str(operator.id)
    assert export_assignment(period)["role"] == "assignee"


def test_ownership_reassignment_delegation_and_history(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    a = manager.create_actor({"key": "a", "name": "A", "kind": "human"})
    b = manager.create_actor({"key": "b", "name": "B", "kind": "agent"})
    c = manager.create_actor({"key": "c", "name": "C", "kind": "group"})
    item = manager.create_work_item({"title": "Work"})
    assert manager.get_work_owner(scope, item.id) is None
    owner = manager.set_work_owner(scope, item.id, a.id)
    assert not manager.is_actor_assigned(scope, item.id, a.id)
    with fails(ErrorCode.OWNER_ALREADY_EXISTS):
        manager.create_assignment(
            {"work_item_id": item.id, "actor_id": b.id, "role": "owner"}
        )
    with fails(ErrorCode.VALIDATION_ERROR):
        manager.create_assignment(
            cast(
                CreateAssignment,
                {"work_item_id": item.id, "actor_id": b.id, "role": "lead"},
            )
        )
    delegated = manager.delegate_work(
        scope, item.id, a.id, b.id, "assignee", owner.version, reason="Implement"
    )
    assignee = manager.assign_work_item(
        scope, item.id, a.id, metadata={"note": "initial"}, idempotency_key="assign-a"
    )
    assert (
        manager.assign_work_item(
            scope,
            item.id,
            a.id,
            metadata={"note": "initial"},
            idempotency_key="assign-a",
        )
        == assignee
    )
    with fails(ErrorCode.ASSIGNMENT_ALREADY_EXISTS):
        manager.assign_work_item(scope, item.id, a.id)
    assert manager.list_work_assignees(scope, item.id).total == 2
    contribution = manager.delegate_work(
        scope,
        item.id,
        b.id,
        c.id,
        "contributor",
        delegated.version,
        source_assignment_id=delegated.id,
    )
    with fails(ErrorCode.INVALID_DELEGATION):
        manager.delegate_work(scope, item.id, a.id, a.id, "assignee", owner.version)
    with fails(ErrorCode.DELEGATION_SOURCE_REQUIRED):
        manager.delegate_work(
            scope, item.id, c.id, a.id, "contributor", contribution.version
        )
    assert manager.get_work_owner(scope, item.id) == owner
    assert manager.get_assignment_context(scope, delegated.id).delegated_from == owner

    edited = manager.update_assignment(
        scope, assignee.id, {"metadata": {"note": "carry"}}, assignee.version
    )
    with fails(ErrorCode.IMMUTABLE_FIELD):
        manager.update_assignment(
            scope, edited.id, cast(AssignmentPatch, {"role": "owner"}), edited.version
        )
    with fails(ErrorCode.VERSION_CONFLICT):
        manager.end_assignment(scope, edited.id, assignee.version)
    with fails(ErrorCode.ASSIGNMENT_ALREADY_EXISTS):
        manager.reassign_work_responsibility(scope, edited.id, b.id, edited.version)
    assert (
        manager.reassign_work_responsibility(
            scope, edited.id, a.id, edited.version
        ).new_assignment
        == edited
    )
    replaced = manager.reassign_work_responsibility(
        scope,
        edited.id,
        c.id,
        edited.version,
        copy_metadata=True,
        reason="Hand off",
        idempotency_key="supervisor-handoff",
    )
    assert (
        manager.get_reassignment_receipt(
            scope,
            edited.id,
            c.id,
            edited.version,
            copy_metadata=True,
            reason="Hand off",
            idempotency_key="supervisor-handoff",
        )
        == replaced
    )
    assert (
        manager.reassign_work_responsibility(
            scope,
            edited.id,
            c.id,
            edited.version,
            copy_metadata=True,
            reason="Hand off",
            idempotency_key="supervisor-handoff",
        )
        == replaced
    )
    with fails(ErrorCode.IDEMPOTENCY_CONFLICT):
        manager.reassign_work_responsibility(
            scope,
            edited.id,
            c.id,
            edited.version,
            reason="Different intent",
            idempotency_key="supervisor-handoff",
        )
    assert replaced.previous_assignment.id == edited.id
    assert replaced.previous_assignment.ended_at == replaced.new_assignment.created_at
    assert replaced.previous_assignment.end_reason == "Hand off"
    assert replaced.new_assignment.id != edited.id
    assert replaced.new_assignment.metadata == edited.metadata
    assert replaced.new_assignment.role is AssignmentRole.ASSIGNEE
    with fails(ErrorCode.ASSIGNMENT_ALREADY_ENDED):
        manager.update_assignment(
            scope, edited.id, {"metadata": {}}, replaced.previous_assignment.version
        )
    assert manager.get_work_owner(scope, item.id) == owner

    transfer = manager.transfer_work_ownership(
        scope, item.id, c.id, owner.id, owner.version, reason="New owner"
    )
    transferred = transfer.new_assignment
    with fails(ErrorCode.OWNERSHIP_CONFLICT):
        manager.transfer_work_ownership(scope, item.id, b.id, owner.id, owner.version)
    assert manager.get_work_owner(scope, item.id) == transferred
    assert (
        manager.get_assignment_context(scope, delegated.id).delegated_from
        == transfer.previous_assignment
    )
    assert manager.get_assignment(scope, delegated.id).active
    events = manager.list_activity(
        scope, {"target_kind": "assignment", "target_id": owner.id}
    )
    assert {event.event_type for event in events.items} == {
        ActivityType.WORK_ITEM_OWNER_CHANGED
    }
    assert events.total == 2
    cleared = manager.clear_work_owner(
        scope, item.id, transferred.id, transferred.version
    )
    assert cleared is not None and not cleared.active
    assert manager.clear_work_owner(scope, item.id, None, None) is None
    assert manager.get_work_owner(scope, item.id) is None
    assert manager.get_work_item(scope, item.id) == item
    assert manager.list_assignment_history(scope, item.id).total == 6


def test_terminal_archive_deletion_and_independent_periods(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    person = manager.create_actor({"key": "a", "name": "A", "kind": "human"})
    root = manager.create_work_item({"title": "Parent"})
    owner = manager.set_work_owner(scope, root.id, person.id)
    item = manager.create_child_work_item(scope, root.id, {"title": "Child"})
    other = manager.create_work_item({"title": "Other"})
    direct = manager.get_work_accountability_context(scope, item.id)
    assert direct.accountability.owner is None
    assert direct.ancestor_responsibilities.items[0].participant.assignment == owner
    period = manager.assign_work_item(scope, item.id, person.id)
    watcher = manager.create_assignment(
        {"work_item_id": item.id, "actor_id": person.id, "role": "watcher"}
    )
    collection = manager.create_collection({"name": "Collection"})
    membership = manager.add_collection_member(scope, collection.id, item.id)
    moved = manager.move_work_item(scope, item.id, other.id, item.version)
    manager.remove_collection_member(scope, membership.id, membership.version)
    assert (
        manager.get_work_accountability_context(
            scope, moved.id
        ).ancestor_responsibilities.total
        == 0
    )
    assert manager.list_active_assignments(scope, {"work_item_id": item.id}).total == 2

    started = manager.start_work_item(scope, moved.id, moved.version)
    completed = manager.complete_work_item(scope, started.id, started.version)
    assert manager.list_actor_assigned_work(scope, person.id).total == 0
    assert manager.list_actor_assigned_work(
        scope, person.id, {"include_terminal": True}
    ).items == [completed]
    assert (
        manager.list_actor_assigned_work(
            scope, person.id, {"lifecycle_category": "completed"}
        ).total
        == 1
    )
    with fails(ErrorCode.TERMINAL_ASSIGNMENT_MUTATION):
        manager.create_assignment(
            {"work_item_id": item.id, "actor_id": person.id, "role": "reviewer"}
        )
    ended = manager.unassign_work_item(scope, period.id, period.version, reason="Done")
    assert not ended.active and ended.end_reason == "Done"
    assert manager.end_assignment(scope, ended.id, ended.version) == ended
    assert manager.get_assignment_context(scope, ended.id).recent_activity.total == 2
    reopened = manager.reopen_work_item(
        scope, completed.id, completed.version, reason="Follow-up work"
    )
    assert manager.get_assignment(scope, watcher.id).active
    assert manager.list_ended_assignments(scope, {"work_item_id": item.id}).items == [
        ended
    ]
    new = manager.assign_work_item(scope, item.id, person.id)
    assert ended.ended_at is not None
    assert new.id != ended.id and new.created_at >= ended.ended_at
    archived = manager.archive_work_item(scope, other.id, other.version)
    assert manager.list_actor_assigned_work(scope, person.id).total == 0
    assert (
        manager.list_actor_assigned_work(
            scope, person.id, {"archive_state": "any"}
        ).total
        == 1
    )
    with fails(ErrorCode.RESOURCE_ARCHIVED):
        manager.create_assignment(
            {"work_item_id": item.id, "actor_id": person.id, "role": "reviewer"}
        )
    manager.unarchive_work_item(scope, archived.id, archived.version)
    deleted = manager.delete_work_item(scope, reopened.id, reopened.version)
    assert deleted.deleted_at is not None
    assert manager.list_actor_assigned_work(scope, person.id).total == 0
    with fails(ErrorCode.RESOURCE_DELETED):
        manager.create_assignment(
            {"work_item_id": item.id, "actor_id": person.id, "role": "reviewer"}
        )
    assert not manager.end_assignment(scope, new.id, new.version).active
    assert manager.get_assignment_context(scope, new.id).work_item == deleted
    assert (
        manager.get_work_accountability_context(
            scope, item.id, {"include_deleted": True, "include_ended": True}
        ).assignments.total
        == 3
    )


def test_workload_diagnostics_and_bounded_context(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    a = manager.create_actor({"key": "a", "name": "A", "kind": "human"})
    b = manager.create_actor(
        {
            "key": "b",
            "name": "B",
            "kind": "agent",
            "external_identities": [
                {"namespace": "carrier", "external_id": "agent"},
                {"namespace": "import", "external_id": "agent"},
            ],
        }
    )
    project_type = manager.resolve_work_type_by_key(scope, "project")
    project = manager.create_work_item({"title": "Project", "type_id": project_type.id})
    job = manager.create_child_work_item(scope, project.id, {"title": "Blocked"})
    soon = manager.create_child_work_item(scope, project.id, {"title": "Due soon"})
    loose = manager.create_child_work_item(scope, project.id, {"title": "Unassigned"})
    coll = manager.create_collection({"name": "Iteration"})
    for item in (job, soon):
        manager.add_collection_member(scope, coll.id, item.id)
    job = manager.set_work_priority(scope, job.id, "high", job.version)
    job = manager.set_work_effort_estimate(scope, job.id, 90, job.version)
    job = manager.set_work_due_date(scope, job.id, AT - timedelta(days=1), job.version)
    soon = manager.set_work_due_date(
        scope, soon.id, AT + timedelta(days=1), soon.version
    )
    manager.add_dependency(scope, job.id, loose.id)
    soon = manager.start_work_item(scope, soon.id, soon.version)
    soon = manager.pause_work_item(scope, soon.id, soon.version)
    manager.set_work_owner(scope, job.id, a.id)
    manager.assign_work_item(scope, job.id, a.id)
    current = manager.assign_work_item(scope, job.id, b.id)
    manager.create_assignment(
        {"work_item_id": job.id, "actor_id": a.id, "role": "reviewer"}
    )
    manager.create_assignment(
        {"work_item_id": job.id, "actor_id": b.id, "role": "approver"}
    )
    manager.assign_work_item(scope, soon.id, b.id)
    watched = manager.create_assignment(
        {"work_item_id": loose.id, "actor_id": b.id, "role": "watcher"}
    )
    manager.set_work_owner(scope, loose.id, a.id)
    assert manager.list_actor_review_work(scope, a.id).total == 1
    assert manager.list_actor_approval_work(scope, b.id).total == 1
    assert manager.list_actor_watched_work(scope, b.id).total == 1
    assert manager.list_actor_work(scope, b.id).total == 3
    assert manager.list_actor_owned_work(scope, a.id).total == 2
    page = manager.list_actor_work_details(
        scope,
        b.id,
        {
            "collection_id": coll.id,
            "dependency_blocked": True,
            "priority": "high",
            "actor_kind": "agent",
            "due_to": AT,
        },
    )
    assert [match.work_item.id for match in page.items] == [job.id]
    assert page.items[0].matching_assignments.total == 2
    assert {item.id for item in manager.list_unassigned_work(scope).items} == {
        project.id,
        loose.id,
    }
    assert {item.id for item in manager.list_unowned_work(scope).items} == {
        project.id,
        soon.id,
    }

    a_load = manager.get_actor_workload(scope, a.id, as_of=AT)
    b_load = manager.get_actor_workload(scope, b.id, as_of=AT)
    assert (
        a_load.unique_associated_work_count,
        a_load.owned_count,
        a_load.assigned_count,
    ) == (2, 2, 1)
    assert a_load.by_role[AssignmentRole.REVIEWER] == 1
    assert (b_load.unique_associated_work_count, b_load.outstanding_assigned_count) == (
        3,
        2,
    )
    assert (
        b_load.blocked_count,
        b_load.ready_count,
        b_load.overdue_count,
        b_load.due_soon_count,
    ) == (1, 1, 1, 1)
    assert b_load.paused_count == 1 and b_load.unknown_estimate_count == 1
    assert (
        a_load.associated_estimated_effort_minutes
        == b_load.associated_estimated_effort_minutes
        == 90
    )
    overall = manager.get_workspace_workload_summary(scope, {"limit": 1}, as_of=AT)
    assert overall.actors.total == 2 and overall.actors.has_more
    assert overall.actors.items[0].as_of == overall.as_of == AT
    assert overall.totals.associated_estimated_effort_minutes == 90
    assert (
        overall.totals.unique_work_count == 4
        and overall.totals.unique_assigned_work_count == 2
    )
    assert (
        manager.get_project_workload_summary(scope, project.id, as_of=AT).totals
        == overall.totals
    )
    assert (
        manager.get_collection_workload_summary(
            scope, coll.id, as_of=AT
        ).totals.unique_work_count
        == 2
    )

    retired = manager.deactivate_actor(scope, b.id, b.version)
    impact = manager.get_actor_retirement_impact(scope, b.id)
    assert impact.actor == retired and impact.outstanding_assigned_work.total == 2
    assert impact.other_active_responsibilities.total == 2
    assert impact.affected_collections.items == [
        coll.id
    ] and impact.affected_projects.items == [project.id]
    diagnostic = manager.list_accountability_issues(
        scope,
        {
            "actor_id": b.id,
            "ancestor_id": project.id,
            "collection_id": coll.id,
            "type_key": "task",
        },
        issues={"kinds": ["INACTIVE_ASSIGNEE", "INACTIVE_APPROVER"]},
    )
    assert diagnostic.total == 3
    assert {entry.kind for entry in diagnostic.items} == {
        AccountabilityIssueKind.INACTIVE_ASSIGNEE,
        AccountabilityIssueKind.INACTIVE_APPROVER,
    }
    assert (
        manager.list_accountability_issues(
            scope, issues={"kinds": ["NO_REVIEWER"]}
        ).total
        == 3
    )
    context = manager.get_actor_context(scope, b.id, {"limit": 1}, as_of=AT)
    assert (
        context.truncated
        and context.external_identities.has_more
        and context.active_assignments.has_more
    )
    assert context.workload == b_load and context.actor == retired
    assert export_actor_context(context)["truncated"]
    assert export_actor_retirement_impact(impact)["affected_projects"]["items"] == [
        str(project.id)
    ]
    assert (
        export_workload_summary(overall)["totals"][
            "associated_estimated_effort_minutes"
        ]
        == 90
    )
    direct = manager.get_work_accountability_context(scope, job.id, {"limit": 1})
    assert direct.truncated and direct.accountability.owner is not None
    assert direct.accountability.owner.actor == a
    owner_export = export_work_accountability_context(direct)["accountability"]["owner"]
    assert owner_export is not None and owner_export["actor"]["id"] == str(a.id)
    assert set(
        actor.id for actor in manager.get_work_accountability(scope, job.id).assignees
    ) == {retired.id, a.id}
    assignment_context = manager.get_assignment_context(scope, current.id)
    assert assignment_context.actor == retired
    assert export_assignment_context(assignment_context)["actor"]["id"] == str(
        retired.id
    )
    assert manager.get_assignment(scope, watched.id).active
    assert manager.get_work_item(scope, soon.id) == soon


def test_assignment_and_actor_command_schemas_match_public_resources(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    actor = manager.create_actor({"key": "human", "name": "Person", "kind": "human"})
    item = manager.create_work_item({"title": "Schema"})
    value = manager.create_assignment(
        TypeAdapter(schema.CreateAssignment).validate_python(
            {"work_item_id": str(item.id), "actor_id": str(actor.id), "role": "owner"}
        )
    )
    assert value.actor_id == actor.id
    assert TypeAdapter(schema.TransferOwnershipCommand).json_schema()["required"] == [
        "work_item_id",
        "new_actor_id",
        "expected_owner_assignment_id",
        "expected_owner_assignment_version",
    ]
    assert schema.work_manager_export_adapter.validate_python(
        {
            "schema_version": "0.1.0",
            "workspaces": [],
            "work_items": [],
            "actors": [export_actor(actor)],
            "assignments": [export_assignment(value)],
        }
    ).get("assignments") == [export_assignment(value)]
    with fails(ErrorCode.ASSIGNMENT_NOT_FOUND):
        manager.get_assignment(scope, uuid4())


def test_workspace_visibility_and_ancestor_depth(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    other = manager.create_workspace({"name": "Other"})
    mapping: ExternalIdentityInput = {"namespace": "github", "external_id": "123"}
    command: CreateActor = {
        "key": "a",
        "name": "A",
        "kind": "human",
        "external_identities": [mapping],
    }
    a = manager.create_actor(command)
    b = manager.create_actor({**command, "workspace_id": other.id})
    assert manager.resolve_actor_by_external_identity(scope, "github", "123") == a
    assert manager.resolve_actor_by_external_identity(other.id, "github", "123") == b
    root = manager.create_work_item({"title": "Root"})
    middle = manager.create_child_work_item(scope, root.id, {"title": "Middle"})
    child = manager.create_child_work_item(scope, middle.id, {"title": "Child"})
    manager.set_work_owner(scope, root.id, a.id)
    period = manager.assign_work_item(scope, child.id, a.id)
    summary = manager.get_work_accountability_context(scope, child.id, {"max_depth": 1})
    assert summary.ancestor_depth_truncated and summary.truncated
    assert (
        summary.accountability.owner is None
        and summary.ancestor_responsibilities.total == 0
    )
    [ancestor] = manager.get_work_accountability_context(
        scope, child.id
    ).ancestor_responsibilities.items
    assert ancestor.ancestor_id == root.id and ancestor.depth == 2
    with fails(ErrorCode.ASSIGNMENT_NOT_FOUND):
        manager.get_assignment_context(other.id, period.id)
    with fails(ErrorCode.ACTOR_NOT_FOUND):
        manager.get_actor_context(other.id, a.id)
    with fails(ErrorCode.ACTOR_NOT_FOUND):
        manager.assign_work_item(scope, child.id, b.id)
    assert manager.list_accountability_issues(other.id).total == 0
    assert (
        manager.get_workspace_workload_summary(other.id).totals.unique_work_count == 0
    )
    workspace = manager.get_workspace(scope)
    manager.archive_workspace(scope, workspace.version)
    with fails(ErrorCode.WORKSPACE_ARCHIVED):
        manager.end_assignment(scope, period.id, period.version)
    assert manager.get_assignment(scope, period.id).active
