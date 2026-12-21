from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

import pytest

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    CreateStatusDefinition,
    LifecycleEntry,
    ReopenEntry,
    StatusCategory,
    StatusDefinitionPatch,
    StatusTransitionPatch,
    WorkItemPatch,
    export_activity,
    export_lifecycle_configuration,
    export_status_definition,
    export_status_transition,
    export_work_item,
)
from work_manager.core.shared import ActivityType
from work_manager.core.work import Disposition, Maturity


@contextmanager
def rejects(
    code: ErrorCode,
) -> Generator[pytest.ExceptionInfo[WorkManagerError], None, None]:
    with pytest.raises(WorkManagerError) as error:
        yield error
    assert error.value.code is code


def test_builtin_workspace_defaults_and_custom_statuses(manager: WorkManager) -> None:
    initialization = manager.initialize_storage()
    scope = initialization.defaults.workspace_id
    other = manager.create_workspace({"name": "Other"})
    for workspace in (scope, other.id):
        statuses = manager.list_status_definitions(workspace)
        assert [(s.key, s.name, s.category.value) for s in statuses] == [
            ("pending", "To Do", "pending"),
            ("in_progress", "In Progress", "active"),
            ("paused", "Paused", "active"),
            ("completed", "Done", "completed"),
            ("cancelled", "Cancelled", "cancelled"),
        ]
        assert all(s.version == 1 and s.created_at is not None for s in statuses)
        assert (
            export_lifecycle_configuration(manager.get_workspace_lifecycle(workspace))[
                "transition_mode"
            ]
            == "flexible"
        )
    assert not manager.initialize_storage().created

    config = manager.get_workspace_lifecycle(scope)
    created_before = manager.create_work_item({"title": "First"})
    waiting = manager.create_status_definition(
        scope,
        {
            "key": "waiting",
            "name": "Waiting",
            "category": "pending",
            "position": 5,
            "description": "Waiting to be planned",
            "color": "#333",
            "metadata": {"reference": True},
        },
    )
    assert export_status_definition(waiting)["category"] == "pending"
    assert manager.list_status_definitions(scope)[0] == waiting
    assert manager.list_status_transitions(scope).total == 0
    assert manager.get_work_item(scope, created_before.id) == created_before
    assert (
        manager.create_status_definition(
            other.id,
            {
                "key": "waiting",
                "name": "Waiting",
                "category": "active",
            },
        ).id
        != waiting.id
    )
    with rejects(ErrorCode.STATUS_KEY_CONFLICT):
        manager.create_status_definition(
            scope, {"key": "waiting", "name": "Duplicate", "category": "pending"}
        )
    for value in ("paused", "review"):
        with rejects(ErrorCode.VALIDATION_ERROR):
            manager.create_status_definition(
                scope,
                cast(
                    CreateStatusDefinition,
                    {
                        "key": value,
                        "name": value,
                        "category": value,
                    },
                ),
            )
    with rejects(ErrorCode.STATUS_NOT_FOUND):
        manager.get_status_definition(other.id, waiting.id)
    with rejects(ErrorCode.INVALID_LIFECYCLE_DEFAULT):
        manager.set_workspace_lifecycle_defaults(
            scope, {"start_status_id": waiting.id}, config.version
        )
    with rejects(ErrorCode.STATUS_REQUIRED_BY_DEFAULT):
        manager.deactivate_status_definition(
            scope, config.defaults.initial_status_id, 1
        )
    updated = manager.set_workspace_lifecycle_defaults(
        scope,
        {"initial_status_id": waiting.id, "reopen_status_id": waiting.id},
        config.version,
    )
    assert updated.version == config.version + 1
    assert manager.get_workspace(scope).version == updated.version
    assert manager.get_workspace_defaults(scope).status_id == waiting.id
    assert manager.create_work_item({"title": "Second"}).status_id == waiting.id
    assert (
        manager.set_workspace_lifecycle_defaults(
            scope, {"initial_status_id": waiting.id}, updated.version
        )
        == updated
    )
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.set_workspace_transition_mode(scope, "restricted", config.version)
    with rejects(ErrorCode.IMMUTABLE_FIELD):
        manager.update_status_definition(
            scope,
            waiting.id,
            cast(StatusDefinitionPatch, {"category": "active", "key": "queued"}),
            waiting.version,
        )
    renamed = manager.update_status_definition(
        scope, waiting.id, {"name": "Queued", "color": None}, waiting.version
    )
    assert (
        renamed.id == waiting.id
        and renamed.category is StatusCategory.PENDING
        and renamed.color is None
    )
    assert renamed.version == waiting.version + 1
    assert manager.get_status_definition(scope, waiting.id) == renamed
    assert (
        manager.update_status_definition(
            scope, waiting.id, {"name": "Queued"}, renamed.version
        )
        == renamed
    )
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.update_status_definition(
            scope, waiting.id, {"description": "stale"}, waiting.version
        )
    events = manager.list_activity(
        scope, {"target_kind": "status_definition", "target_id": waiting.id}
    )
    assert [event.event_type for event in events.items] == [
        ActivityType.STATUS_UPDATED,
        ActivityType.STATUS_CREATED,
    ]
    assert export_activity(events.items[0])["target"]["kind"] == "status_definition"


def test_restricted_transition_rules_and_terminal_reopening(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    other = manager.create_workspace({"name": "Other"})
    item = manager.create_work_item({"title": "Define rules"})
    config = manager.get_workspace_lifecycle(scope)
    statuses = config.defaults
    rule = manager.create_status_transition(
        scope,
        {
            "from_status_id": statuses.initial_status_id,
            "to_status_id": statuses.start_status_id,
            "name": "Start with reason",
            "reason_required": True,
        },
    )
    assert export_status_transition(rule).get("reason_required") is True
    assert manager.get_status_transition(scope, rule.id) == rule
    with rejects(ErrorCode.RESOURCE_NOT_FOUND):
        manager.get_status_transition(other.id, rule.id)
    with rejects(ErrorCode.STATUS_NOT_FOUND):
        manager.create_status_transition(
            scope,
            {
                "from_status_id": statuses.initial_status_id,
                "to_status_id": manager.get_workspace_defaults(other.id).status_id,
            },
        )
    with rejects(ErrorCode.INVALID_STATUS_TRANSITION):
        manager.create_status_transition(
            scope,
            {
                "from_status_id": statuses.initial_status_id,
                "to_status_id": statuses.initial_status_id,
            },
        )
    with rejects(ErrorCode.TRANSITION_ALREADY_EXISTS):
        manager.create_status_transition(
            scope,
            {
                "from_status_id": statuses.initial_status_id,
                "to_status_id": statuses.start_status_id,
            },
        )
    disabled = manager.create_status_transition(
        scope,
        {
            "from_status_id": statuses.initial_status_id,
            "to_status_id": statuses.start_status_id,
            "active": False,
        },
    )
    with rejects(ErrorCode.TRANSITION_ALREADY_EXISTS):
        manager.update_status_transition(
            scope, disabled.id, {"active": True}, disabled.version
        )
    with rejects(ErrorCode.IMMUTABLE_FIELD):
        manager.update_status_transition(
            scope,
            rule.id,
            cast(StatusTransitionPatch, {"to_status_id": statuses.pause_status_id}),
            rule.version,
        )
    with rejects(ErrorCode.TRANSITION_REASON_REQUIRED):
        manager.start_work_item(scope, item.id, item.version, reason="  ")
    assert len(manager.list_allowed_transitions(scope, item.id)) == 4
    mode = manager.set_workspace_transition_mode(scope, "restricted", config.version)
    assert (
        manager.set_workspace_transition_mode(scope, "restricted", mode.version) == mode
    )
    (allowed,) = manager.list_allowed_transitions(scope, item.id)
    assert (
        allowed.rule_id == rule.id
        and allowed.reason_required
        and not allowed.reopening_required
    )
    with rejects(ErrorCode.TRANSITION_NOT_ALLOWED):
        manager.complete_work_item(scope, item.id, item.version)
    assert manager.get_work_item(scope, item.id) == item
    active = manager.start_work_item(scope, item.id, item.version, reason="Approved")
    reverse = manager.create_status_transition(
        scope,
        {
            "from_status_id": statuses.start_status_id,
            "to_status_id": statuses.initial_status_id,
        },
    )
    returned = manager.transition_work_item(
        scope, active.id, statuses.initial_status_id, active.version
    )
    assert returned.started_at == active.started_at
    assert manager.list_status_transitions(
        scope, {"to_status_id": statuses.initial_status_id}
    ).items == [reverse]
    removed = manager.remove_status_transition(scope, rule.id, rule.version)
    assert (
        manager.remove_status_transition(scope, removed.id, removed.version) == removed
    )
    assert manager.list_status_transitions(
        scope, {"from_status_id": statuses.initial_status_id}
    ).items == [disabled]
    assert manager.list_status_transitions(scope, {"include_removed": True}).total == 3
    assert manager.list_allowed_transitions(scope, item.id) == ()
    with rejects(ErrorCode.TRANSITION_NOT_ALLOWED):
        manager.start_work_item(scope, item.id, returned.version)
    enabled = manager.update_status_transition(
        scope,
        disabled.id,
        {"active": True, "description": "Resume eligibility"},
        disabled.version,
    )
    assert manager.get_status_transition(scope, enabled.id) == enabled
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.remove_status_transition(scope, enabled.id, disabled.version)

    for source, target in (
        (statuses.initial_status_id, statuses.completion_status_id),
        (statuses.completion_status_id, statuses.initial_status_id),
        (statuses.completion_status_id, statuses.cancellation_status_id),
    ):
        manager.create_status_transition(
            scope, {"from_status_id": source, "to_status_id": target}
        )
    done = manager.transition_work_item(
        scope, item.id, statuses.completion_status_id, returned.version
    )
    (allowed,) = manager.list_allowed_transitions(scope, done.id)
    assert allowed.reopening_required and allowed.reason_required
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.transition_work_item(
            scope, done.id, statuses.initial_status_id, done.version
        )
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.cancel_work_item(scope, done.id, done.version)
    with rejects(ErrorCode.REOPEN_REASON_REQUIRED):
        manager.reopen_work_item(scope, done.id, done.version, reason="  ")
    reopened = manager.reopen_work_item(
        scope, done.id, done.version, reason="Review follow-up"
    )
    assert reopened.id == item.id and reopened.disposition is Disposition.BACKLOG
    assert reopened.started_at == active.started_at and reopened.completed_at is None


def test_start_pause_resume_timestamps_and_history_snapshots(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    config = manager.get_workspace_lifecycle(scope)
    start = manager.get_status_definition(scope, config.defaults.start_status_id)
    hold = manager.create_status_definition(
        scope, {"name": "Hold", "key": "hold", "category": "active"}
    )
    review = manager.create_status_definition(
        scope, {"name": "Review", "key": "reviewing", "category": "active"}
    )
    manager.set_workspace_lifecycle_defaults(
        scope,
        {"pause_status_id": hold.id, "resume_status_id": review.id},
        config.version,
    )
    item = manager.quick_capture({"content": "Investigate timeline"})
    assert item.started_at is None and item.status_changed_at is None
    assert manager.get_last_lifecycle_transition(scope, item.id) is None
    with rejects(ErrorCode.INVALID_SOURCE_STATUS):
        manager.pause_work_item(scope, item.id, item.version)
    with rejects(ErrorCode.INVALID_DESTINATION_STATUS):
        manager.start_work_item(
            scope,
            item.id,
            item.version,
            target_status_id=config.defaults.initial_status_id,
        )
    active = manager.start_work_item(scope, item.id, item.version, reason="Begin")
    assert active.status_id == start.id and active.disposition is Disposition.INBOX
    assert active.maturity is Maturity.CAPTURED and active.provenance == item.provenance
    assert (
        active.started_at == active.status_changed_at and active.started_at is not None
    )
    assert active.started_at.tzinfo is UTC
    assert manager.start_work_item(scope, active.id, active.version) == active
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.start_work_item(scope, active.id, item.version)
    with rejects(ErrorCode.INVALID_SOURCE_STATUS):
        manager.resume_work_item(scope, active.id, active.version)
    deferred = manager.defer_work_item(
        scope, active.id, active.version, reason="Waiting for feedback"
    )
    assert (
        deferred.status_id == start.id
        and deferred.status_changed_at == active.status_changed_at
    )
    paused = manager.pause_work_item(
        scope, deferred.id, deferred.version, reason="Wait"
    )
    assert paused.status_id == hold.id and paused.deferral == deferred.deferral
    assert [i.id for i in manager.list_paused_work(scope).items] == [item.id]
    assert manager.list_active_work(scope).items == [paused]
    resumed = manager.resume_work_item(scope, paused.id, paused.version)
    assert resumed.status_id == review.id and resumed.started_at == active.started_at
    assert (
        resumed.status_changed_at is not None and paused.status_changed_at is not None
    )
    assert resumed.status_changed_at >= paused.status_changed_at >= active.started_at
    assert resumed.definition_revision == item.definition_revision
    manager.update_status_definition(
        scope, hold.id, {"name": "Paused Renamed"}, hold.version
    )
    history = manager.list_lifecycle_history(scope, item.id, {"limit": 2})
    assert history.total == 3 and history.has_more
    assert [h.event_type for h in history.items] == [
        ActivityType.WORK_ITEM_STARTED,
        ActivityType.WORK_ITEM_PAUSED,
    ]
    assert [h.reason for h in history.items] == ["Begin", "Wait"]
    assert history.items[-1].destination.name == "Hold"
    newest = manager.get_last_lifecycle_transition(scope, item.id)
    assert newest is not None and newest.previous.name == "Hold"
    assert (
        newest.destination.name == "Review"
        and newest.event_type is ActivityType.WORK_ITEM_RESUMED_LIFECYCLE
    )
    assert (
        newest.definition_revision == item.definition_revision
        and newest.version == resumed.version
    )
    assert newest.occurred_at == resumed.status_changed_at
    assert newest.actor_id == manager.get_workspace_defaults(scope).system_actor_id
    assert manager.list_lifecycle_history(scope, item.id, {"offset": 2}).items == [
        newest
    ]
    annot = manager.update_work_item(
        scope, item.id, {"metadata": {"category": "note"}}, resumed.version
    )
    assert annot.status_changed_at == resumed.status_changed_at
    assert manager.get_last_lifecycle_transition(scope, item.id) == newest
    assert "started_at" in export_work_item(annot)
    archived = manager.archive_work_item(scope, item.id, annot.version)
    with rejects(ErrorCode.RESOURCE_ARCHIVED):
        manager.cancel_work_item(scope, item.id, archived.version)
    deleted = manager.delete_work_item(scope, item.id, archived.version)
    assert (
        deleted.deleted_at is not None
        and manager.list_lifecycle_history(scope, item.id).total == 3
    )
    assert manager.list_allowed_transitions(scope, item.id) == ()


def test_lifecycle_history_orders_equal_timestamps_by_version(
    manager: WorkManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Equal timestamps"})
    now = datetime(2025, 6, 23, tzinfo=UTC)
    event_ids = iter((UUID(int=2), UUID(int=1)))
    monkeypatch.setattr(
        "work_manager.application.lifecycle.operations.utc_now",
        lambda: now,
    )
    monkeypatch.setattr(
        "work_manager.application.common.new_id", lambda: next(event_ids)
    )
    started = manager.start_work_item(scope, item.id, item.version)
    paused = manager.pause_work_item(scope, item.id, started.version)

    first, second = manager.list_lifecycle_history(scope, item.id).items
    assert first.occurred_at == second.occurred_at == now
    assert (first.version, second.version) == (started.version, paused.version)
    assert manager.get_last_lifecycle_transition(scope, item.id) == second


def test_terminal_semantics_and_explicit_deferred_reopening(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    config = manager.get_workspace_lifecycle(scope)
    initial = manager.create_work_item({"title": "Direct"})
    selected = manager.select_work_item(scope, initial.id, initial.version)
    done = manager.complete_work_item(scope, selected.id, selected.version)
    assert done.completed_at == done.status_changed_at and done.completed_at is not None
    assert done.started_at is None and done.cancelled_at is None
    assert (
        done.disposition is Disposition.SELECTED
        and manager.list_selected_work(scope).total == 0
    )
    assert manager.list_selected_work(scope, {"include_terminal": True}).items == [done]
    assert manager.complete_work_item(scope, done.id, done.version) == done
    other_terminal = manager.create_status_definition(
        scope,
        {
            "key": "verified_manually",
            "name": "Completed by hand",
            "category": "completed",
        },
    )
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.transition_work_item(scope, done.id, other_terminal.id, done.version)
    with rejects(ErrorCode.INVALID_DESTINATION_STATUS):
        manager.reopen_work_item(
            scope,
            done.id,
            done.version,
            target_status_id=other_terminal.id,
            reason="Cannot",
        )
    with rejects(ErrorCode.INVALID_DEFERRAL):
        manager.reopen_work_item(
            scope, done.id, done.version, disposition="deferred", reason="Need update"
        )
    with rejects(ErrorCode.IMMUTABLE_FIELD):
        manager.update_work_item(
            scope,
            done.id,
            cast(
                WorkItemPatch,
                {
                    "status_id": config.defaults.start_status_id,
                    "cancelled_at": datetime.now(UTC),
                },
            ),
            done.version,
        )
    when = datetime.now(UTC) + timedelta(days=1)
    reopened = manager.reopen_work_item(
        scope,
        done.id,
        done.version,
        disposition="deferred",
        reason="Plan changed",
        deferral={"reason": "Await reconsideration", "review_at": when},
        target_status_id=config.defaults.start_status_id,
    )
    assert (
        reopened.started_at == reopened.status_changed_at
        and reopened.started_at is not None
    )
    assert reopened.completed_at is reopened.cancelled_at is None
    assert reopened.deferral is not None and reopened.deferral.review_at == when
    assert reopened.definition_revision == done.definition_revision
    assert manager.list_deferred_work(scope).items == [reopened]
    previous, last = manager.list_lifecycle_history(scope, done.id).items
    assert previous.event_type is ActivityType.WORK_ITEM_COMPLETED
    assert (
        last.event_type is ActivityType.WORK_ITEM_REOPENED
        and last.reason == "Plan changed"
    )
    assert (
        isinstance(last.changes["completed_at"], dict)
        and last.changes["completed_at"]["after"] is None
    )

    cancelled = manager.cancel_work_item(
        scope, reopened.id, reopened.version, reason="Discontinued"
    )
    assert (
        cancelled.cancelled_at == cancelled.status_changed_at
        and cancelled.cancelled_at is not None
    )
    assert (
        cancelled.completed_at is cancelled.deleted_at is cancelled.archived_at is None
    )
    assert cancelled.deferral == reopened.deferral
    assert manager.list_deferred_work(scope).total == 0
    assert manager.list_cancelled_work(scope).items == [cancelled]
    for command in (
        lambda: manager.update_work_item(
            scope, cancelled.id, {"title": "Rewrite"}, cancelled.version
        ),
        lambda: manager.set_work_maturity(
            scope, cancelled.id, "defined", cancelled.version
        ),
        lambda: manager.triage_work_item(
            scope, done.id, {"maturity": "prepared"}, cancelled.version
        ),
        lambda: manager.move_to_backlog(scope, cancelled.id, cancelled.version),
        lambda: manager.transition_work_item(
            scope, cancelled.id, config.defaults.initial_status_id, cancelled.version
        ),
    ):
        with rejects(ErrorCode.TERMINAL_WORK_ITEM):
            command()
    backlog = manager.reopen_work_item(
        scope, cancelled.id, cancelled.version, reason="Resume backlog"
    )
    assert backlog.disposition is Disposition.BACKLOG and backlog.deferral is None
    assert backlog.started_at == reopened.started_at and backlog.cancelled_at is None
    assert manager.list_backlog(scope).items == [backlog]
    updated = manager.refine_work_item(
        scope, backlog.id, {"title": "Revised"}, backlog.version
    )
    assert (
        updated.definition_revision
        == updated.version - backlog.version + backlog.definition_revision
    )
    with rejects(ErrorCode.INVALID_SOURCE_STATUS):
        manager.reopen_work_item(
            scope, updated.id, updated.version, reason="Already open"
        )


def test_intake_duplicate_and_supersession_transition_restrictions(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    canonical = manager.create_work_item({"title": "Canonical"})
    original = manager.create_work_item({"title": "Original"})
    duplicate = manager.create_work_item({"title": "Duplicate"})
    previous = manager.supersede_work_item(
        scope, original.id, canonical.id, original.version
    )
    dup = manager.mark_duplicate(scope, duplicate.id, canonical.id, duplicate.version)
    for item in (previous, dup):
        (allowed,) = manager.list_allowed_transitions(scope, item.id)
        assert allowed.destination.category is StatusCategory.CANCELLED
        with rejects(ErrorCode.LIFECYCLE_OPERATION_NOT_ALLOWED):
            manager.start_work_item(scope, item.id, item.version)
        with rejects(ErrorCode.LIFECYCLE_OPERATION_NOT_ALLOWED):
            manager.complete_work_item(scope, item.id, item.version)
    cancelled = manager.cancel_work_item(scope, dup.id, dup.version)
    assert manager.get_duplicate_target(scope, dup.id) == canonical
    with rejects(ErrorCode.LIFECYCLE_OPERATION_NOT_ALLOWED):
        manager.reopen_work_item(scope, dup.id, cancelled.version, reason="Try")
    unmarked = manager.unmark_duplicate(scope, dup.id, cancelled.version)
    assert (
        manager.reopen_work_item(
            scope, dup.id, unmarked.version, reason="Independent"
        ).id
        == dup.id
    )
    removed = manager.remove_supersession(
        scope, previous.id, previous.version, reason="Independent"
    )
    assert manager.remove_supersession(scope, removed.id, removed.version) == removed
    assert manager.get_intake_context(scope, removed.id).superseded_by is None
    assert manager.start_work_item(scope, removed.id, removed.version).id == previous.id
    events = manager.list_activity(
        scope, {"target_kind": "work_item", "target_id": removed.id}
    )
    assert any(
        event.event_type is ActivityType.WORK_ITEM_SUPERSESSION_REMOVED
        for event in events.items
    )


def test_summary_query_composition_and_independent_hierarchy(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    config = manager.get_workspace_lifecycle(scope)
    parent = manager.create_work_item({"title": "Parent"})
    child = manager.create_child_work_item(scope, parent.id, {"title": "Child"})
    sibling = manager.create_child_work_item(scope, parent.id, {"title": "Sibling"})
    grandchild = manager.create_child_work_item(
        scope, child.id, {"title": "Grandchild"}
    )
    foreign = manager.create_workspace({"name": "Foreign"})
    coll = manager.create_collection({"name": "Release"})
    for item in (parent, child, grandchild):
        manager.add_collection_member(scope, coll.id, item.id)
    first = manager.start_work_item(scope, child.id, child.version)
    parent_done = manager.complete_work_item(scope, parent.id, parent.version)
    assert manager.get_work_item(scope, child.id) == first
    assert manager.get_work_item(scope, sibling.id) == sibling
    assert manager.get_work_item(scope, grandchild.id) == grandchild
    finished = manager.complete_work_item(scope, grandchild.id, grandchild.version)
    cancelled = manager.cancel_work_item(scope, sibling.id, sibling.version)
    assert manager.get_work_item(scope, parent.id) == parent_done
    child_summary = manager.get_child_lifecycle_summary(scope, parent.id)
    assert (
        child_summary.pending,
        child_summary.active,
        child_summary.completed,
        child_summary.cancelled,
    ) == (0, 1, 0, 1)
    recursive = manager.get_completion_summary(scope, parent.id)
    assert recursive == manager.get_descendant_lifecycle_summary(scope, parent.id)
    assert (
        recursive.total,
        recursive.outstanding,
        recursive.completion_ratio,
        recursive.terminal_ratio,
        recursive.has_outstanding,
    ) == (3, 1, 1 / 3, 2 / 3, True)
    assert manager.get_workspace_lifecycle_summary(scope, {"limit": 1}).total == 4
    assert manager.get_collection_lifecycle_summary(scope, coll.id).completed == 2
    assert (
        manager.get_descendant_lifecycle_summary(
            scope, parent.id, {"collection_id": coll.id}
        ).total
        == 2
    )
    assert (
        manager.get_child_lifecycle_summary(scope, grandchild.id).completion_ratio
        is None
    )
    assert manager.get_workspace_lifecycle_summary(foreign.id).terminal_ratio is None
    with rejects(ErrorCode.RESOURCE_NOT_FOUND):
        manager.get_descendant_lifecycle_summary(foreign.id, parent.id)
    with rejects(ErrorCode.RESOURCE_NOT_FOUND):
        manager.get_collection_lifecycle_summary(foreign.id, coll.id)
    assert first.started_at is not None
    assert finished.completed_at is not None
    assert (
        cancelled.cancelled_at is not None and cancelled.status_changed_at is not None
    )
    assert manager.list_active_work(
        scope,
        {
            "status_key": "in_progress",
            "started_from": first.started_at,
            "started_to": first.started_at,
            "parent_id": parent.id,
            "collection_id": coll.id,
            "type_key": "task",
            "maturity": "captured",
            "disposition": "inbox",
        },
    ).items == [first]
    assert manager.list_completed_work(
        scope,
        {
            "completed_from": finished.completed_at,
            "completed_to": finished.completed_at,
            "ancestor_id": parent.id,
        },
    ).items == [finished]
    assert manager.list_cancelled_work(
        scope,
        {
            "cancelled_from": cancelled.cancelled_at,
            "status_changed_to": cancelled.status_changed_at,
        },
    ).items == [cancelled]
    assert (
        manager.list_work_items(
            scope, {"terminal": True, "status_id": config.defaults.completion_status_id}
        ).total
        == 2
    )
    assert manager.list_work_items(scope, {"terminal": False}).items == [first]
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.list_work_items(
            scope,
            {
                "started_from": datetime.now(UTC),
                "started_to": datetime(2020, 1, 1, tzinfo=UTC),
            },
        )
    context = manager.get_lifecycle_context(scope, parent.id, history={"limit": 1})
    assert context.item == parent_done and context.category is StatusCategory.COMPLETED
    assert context.descendants == recursive and context.children == child_summary
    assert context.history.total == 1 and all(
        rule.reopening_required for rule in context.allowed_transitions
    )

    manager.archive_work_item(scope, child.id, first.version)
    manager.delete_work_item(scope, sibling.id, cancelled.version)
    assert manager.get_descendant_lifecycle_summary(scope, parent.id).total == 0
    assert (
        manager.get_descendant_lifecycle_summary(
            scope, parent.id, {"archive_state": "any"}
        ).total
        == 2
    )
    assert (
        manager.get_descendant_lifecycle_summary(
            scope, parent.id, {"archive_state": "any", "deletion_state": "any"}
        )
        == recursive
    )
    assert manager.get_work_item(scope, parent.id) == parent_done


def test_retirement_and_atomic_administrative_migration(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    config = manager.get_workspace_lifecycle(scope)
    initial = manager.create_work_item({"title": "Historic work"})
    second = manager.create_work_item({"title": "Other work"})
    old = manager.create_status_definition(
        scope, {"key": "done_old", "name": "Old Done", "category": "completed"}
    )
    new = manager.create_status_definition(
        scope, {"key": "done_new", "name": "New Done", "category": "completed"}
    )
    active = manager.start_work_item(scope, initial.id, initial.version)
    done = manager.complete_work_item(
        scope, active.id, active.version, target_status_id=old.id
    )
    other_done = manager.complete_work_item(
        scope, second.id, second.version, target_status_id=old.id
    )
    historical = manager.archive_work_item(scope, other_done.id, other_done.version)
    rule = manager.create_status_transition(
        scope,
        {
            "from_status_id": config.defaults.initial_status_id,
            "to_status_id": old.id,
        },
    )
    retired = manager.deactivate_status_definition(scope, old.id, old.version)
    assert (
        not retired.active and manager.get_status_definition(scope, old.id) == retired
    )
    assert retired not in manager.list_status_definitions(scope, include_inactive=False)
    pending = manager.create_work_item({"title": "Pending"})
    assert rule.id not in {
        r.rule_id for r in manager.list_allowed_transitions(scope, pending.id)
    }
    with rejects(ErrorCode.STATUS_INACTIVE):
        manager.transition_work_item(scope, pending.id, old.id, pending.version)
    with rejects(ErrorCode.STATUS_INACTIVE):
        manager.create_status_transition(
            scope, {"from_status_id": old.id, "to_status_id": new.id}
        )
    with rejects(ErrorCode.STATUS_CATEGORY_MISMATCH):
        manager.migrate_status_references(
            scope,
            old.id,
            config.defaults.start_status_id,
            [
                {"work_item_id": done.id, "expected_version": done.version},
            ],
        )
    manager.set_workspace_transition_mode(scope, "restricted", config.version)
    with rejects(ErrorCode.BATCH_OPERATION_FAILED) as exc:
        manager.migrate_status_references(
            scope,
            old.id,
            new.id,
            [
                {"work_item_id": done.id, "expected_version": done.version},
                {"work_item_id": historical.id, "expected_version": other_done.version},
            ],
        )
    assert exc.value.details is not None and exc.value.details["index"] == 1
    assert manager.get_work_item(scope, done.id) == done
    assert manager.list_lifecycle_history(scope, done.id).total == 2
    result = manager.migrate_status_references(
        scope,
        old.id,
        new.id,
        [
            {"work_item_id": done.id, "expected_version": done.version},
            {"work_item_id": historical.id, "expected_version": historical.version},
        ],
        reason="Rename status convention",
    )
    for before, after in zip((done, historical), result.items, strict=True):
        assert after.id == before.id and after.version == before.version + 1
        assert after.status_id == new.id and after.started_at == before.started_at
        assert (
            after.completed_at == before.completed_at
            and after.archived_at == before.archived_at
        )
        assert after.definition_revision == before.definition_revision
        event = manager.get_last_lifecycle_transition(scope, after.id)
        assert (
            event is not None
            and event.event_type is ActivityType.WORK_ITEM_STATUS_MIGRATED
        )
        assert event.previous.id == old.id and event.destination.id == new.id
        assert event.reason == "Rename status convention"
    restored = manager.reactivate_status_definition(scope, old.id, retired.version)
    assert restored.active and restored.id == retired.id
    assert any(
        r.rule_id == rule.id
        for r in manager.list_allowed_transitions(scope, pending.id)
    )

    permitted = manager.create_status_definition(
        scope, {"key": "current", "name": "Current", "category": "active"}
    )
    retired_active = manager.create_status_definition(
        scope, {"key": "legacy", "name": "Legacy", "category": "active"}
    )
    manager.create_status_transition(
        scope,
        {
            "from_status_id": config.defaults.initial_status_id,
            "to_status_id": retired_active.id,
        },
    )
    manager.create_status_transition(
        scope, {"from_status_id": retired_active.id, "to_status_id": permitted.id}
    )
    entered = manager.start_work_item(
        scope, pending.id, pending.version, target_status_id=retired_active.id
    )
    manager.deactivate_status_definition(
        scope, retired_active.id, retired_active.version
    )
    assert manager.get_work_item(scope, pending.id) == entered
    assert (
        manager.transition_work_item(
            scope, entered.id, permitted.id, entered.version
        ).status_id
        == permitted.id
    )


def test_bulk_commands_validate_and_roll_back_atomically() -> None:
    with open_work_manager(":memory:", max_batch_size=2) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        status = manager.get_workspace_lifecycle(scope).defaults
        first, second, third = [
            manager.create_work_item({"title": name})
            for name in ("One", "Two", "Three")
        ]
        commands: list[LifecycleEntry] = [
            {"work_item_id": first.id, "expected_version": first.version},
            {
                "work_item_id": second.id,
                "expected_version": second.version,
                "reason": "Second",
            },
        ]
        with rejects(ErrorCode.BATCH_LIMIT_EXCEEDED):
            manager.bulk_complete_work_items(
                scope,
                [
                    *commands,
                    {"work_item_id": third.id, "expected_version": third.version},
                ],
            )
        invalid_batches: tuple[list[LifecycleEntry], ...] = (
            [
                commands[0],
                {"work_item_id": first.id, "expected_version": first.version + 1},
            ],
            [
                commands[0],
                {"work_item_id": second.id, "expected_version": second.version + 1},
            ],
            [
                commands[0],
                {
                    "work_item_id": second.id,
                    "expected_version": second.version,
                    "target_status_id": status.start_status_id,
                },
            ],
        )
        for command_list in invalid_batches:
            before = manager.list_activity(scope).total
            with rejects(ErrorCode.BATCH_OPERATION_FAILED) as failure:
                manager.bulk_complete_work_items(scope, command_list)
            assert (
                failure.value.details is not None
                and failure.value.details["index"] == 1
            )
            assert manager.list_activity(scope).total == before
            assert manager.get_work_item(scope, first.id) == first
        finished = manager.bulk_complete_work_items(scope, commands).items
        assert [item.id for item in finished] == [first.id, second.id]
        event = manager.get_last_lifecycle_transition(scope, second.id)
        assert event is not None and event.reason == "Second"
        reopen: list[ReopenEntry] = [
            {
                "work_item_id": item.id,
                "expected_version": item.version,
                "reason": "Open again",
            }
            for item in finished
        ]
        current = manager.bulk_reopen_work_items(scope, reopen).items
        moved = manager.bulk_transition_work_items(
            scope,
            [
                {
                    "work_item_id": item.id,
                    "expected_version": item.version,
                    "target_status_id": status.start_status_id,
                }
                for item in current
            ],
        ).items
        cancelled = manager.bulk_cancel_work_items(
            scope,
            [
                {"work_item_id": item.id, "expected_version": item.version}
                for item in moved
            ],
        ).items
        assert all(
            item.cancelled_at is not None and item.version == 5 for item in cancelled
        )
        assert manager.get_work_item(scope, third.id) == third
