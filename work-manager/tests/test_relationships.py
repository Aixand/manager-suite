from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    AddDependency,
    BlockerReason,
    CreateRelationship,
    DependencyChange,
    RelationshipPatch,
    WorkBlockerPatch,
    export_activity,
    export_relationship,
    export_work_blocker,
)
from work_manager.application.relationships.validation import (
    DependencyGraphQueryInput,
    RelationshipDirectionInput,
)
from work_manager.core.shared import ActivityType
from work_manager.core.work import StatusCategory


@contextmanager
def rejects(
    code: ErrorCode,
) -> Generator[pytest.ExceptionInfo[WorkManagerError], None, None]:
    with pytest.raises(WorkManagerError) as captured:
        yield captured
    assert captured.value.code is code


def test_relationship_crud_symmetry_scope_and_history(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    a, b, c = [manager.create_work_item({"title": title}) for title in ("A", "B", "C")]
    command: CreateRelationship = {
        "kind": "relates_to",
        "source": {"kind": "work_item", "id": a.id},
        "target": {"kind": "work_item", "id": b.id},
        "description": "Related",
        "reason": "Context",
        "metadata": {"labels": ["review"]},
    }
    now = manager.create_relationship(command, idempotency_key="symmetric")
    assert (now.source.id, now.target.id) == tuple(sorted((a.id, b.id)))
    reverse: CreateRelationship = {
        **command,
        "source": command["target"],
        "target": command["source"],
    }
    assert manager.create_relationship(reverse, idempotency_key="symmetric") == now
    assert manager.create_relationship(reverse) == now
    with rejects(ErrorCode.IDEMPOTENCY_CONFLICT):
        manager.create_relationship(
            {**command, "description": "Other"}, idempotency_key="symmetric"
        )
    with rejects(ErrorCode.RELATIONSHIP_ALREADY_EXISTS):
        manager.create_relationship({**command, "description": "Other"})
    assert manager.get_relationship(scope, now.id) == now
    for item, other in ((a, b), (b, a)):
        directions: tuple[RelationshipDirectionInput, ...] = ("incoming", "outgoing")
        for direction in directions:
            (relation,) = manager.list_related_work(
                scope, item.id, {"direction": direction}
            ).items
            assert relation.relationship == now and relation.work_item == other
    assert [
        r.id
        for r in manager.list_relationships(
            scope, {"kind": "relates_to", "source_id": now.source.id}
        ).items
    ] == [now.id]
    assert manager.list_relationships(scope, {"target_id": now.target.id}).total == 1

    extra: CreateRelationship = {
        "kind": "relates_to",
        "source": command["target"],
        "target": {"kind": "work_item", "id": c.id},
    }
    manager.create_relationship(extra)
    manager.create_relationship(
        {**extra, "source": extra["target"], "target": command["source"]}
    )
    contribution = manager.create_relationship({**extra, "kind": "contributes_to"})
    assert contribution.source.id == b.id and contribution.target.id == c.id
    assert (
        manager.list_related_work(
            scope, b.id, {"direction": "incoming", "kind": "contributes_to"}
        ).total
        == 0
    )
    assert (
        manager.list_related_work(
            scope, c.id, {"direction": "incoming", "kind": "contributes_to"}
        ).total
        == 1
    )
    assert manager.get_dependency_readiness(scope, b.id).ready
    assert (
        manager.get_work_item(scope, a.id) == a
        and manager.get_work_item(scope, b.id) == b
    )

    with rejects(ErrorCode.IMMUTABLE_FIELD):
        manager.update_relationship(
            scope, now.id, cast(RelationshipPatch, {"kind": "depends_on"}), now.version
        )
    updated = manager.update_relationship(
        scope,
        now.id,
        {"description": "New description", "metadata": {}, "reason": None},
        now.version,
    )
    assert (
        updated.id == now.id
        and updated.created_at == now.created_at
        and updated.version == 2
    )
    assert updated.reason is None and updated.metadata == {}
    assert export_relationship(updated).get("description") == "New description"
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.update_relationship(
            scope, now.id, {"description": "Stale"}, now.version
        )
    removed = manager.remove_relationship(
        scope, now.id, updated.version, reason="Cleanup"
    )
    assert removed.deleted_at is not None and removed.version == 3
    assert manager.remove_relationship(scope, now.id, removed.version) == removed
    with rejects(ErrorCode.RELATIONSHIP_NOT_FOUND):
        manager.get_relationship(scope, now.id)
    assert manager.get_relationship(scope, now.id, include_removed=True) == removed
    assert manager.list_relationships(scope, {"removal_state": "only"}).items == [
        removed
    ]
    restored = manager.restore_relationship(
        scope, now.id, removed.version, reason="Retain link"
    )
    assert (
        restored.id == now.id and restored.deleted_at is None and restored.version == 4
    )
    removed = manager.remove_relationship(scope, now.id, restored.version)
    implicit = manager.create_relationship(reverse)
    assert implicit.id == removed.id and implicit.version == removed.version + 1
    assert (
        manager.create_relationship(command, idempotency_key="symmetric").id
        == implicit.id
    )
    events = manager.list_activity(
        scope, {"target_kind": "relationship", "target_id": implicit.id}
    ).items
    assert [event.event_type for event in reversed(events)] == [
        ActivityType.RELATIONSHIP_CREATED,
        ActivityType.RELATIONSHIP_UPDATED,
        ActivityType.RELATIONSHIP_REMOVED,
        ActivityType.RELATIONSHIP_RESTORED,
        ActivityType.RELATIONSHIP_REMOVED,
        ActivityType.RELATIONSHIP_RESTORED,
    ]
    assert export_activity(events[0])["target"]["kind"] == "relationship"
    assert events[0].changes["kind"] == {"before": "relates_to", "after": "relates_to"}
    assert manager.get_work_item(scope, a.id) == a

    other_scope = manager.create_workspace({"name": "Other"})
    remote = manager.create_work_item(
        {"title": "Remote", "workspace_id": other_scope.id}
    )
    with rejects(ErrorCode.INVALID_RELATIONSHIP_ENDPOINT):
        manager.create_relationship(
            {**command, "target": {"kind": "work_item", "id": remote.id}}
        )
    with rejects(ErrorCode.RELATIONSHIP_NOT_FOUND):
        manager.get_relationship(other_scope.id, now.id, include_removed=True)
    with rejects(ErrorCode.SELF_RELATIONSHIP):
        manager.create_relationship({**command, "target": command["source"]})
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.create_relationship(
            cast(CreateRelationship, {**command, "kind": "comments_on"})
        )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.create_relationship(
            cast(
                CreateRelationship,
                {**command, "target": {"kind": "collection", "id": c.id}},
            )
        )
    foreign = manager.create_work_item(
        {"title": "Exclusive", "workspace_id": other_scope.id}
    )
    remote_link = manager.add_dependency(other_scope.id, remote.id, foreign.id)
    manager.archive_workspace(other_scope.id, other_scope.version)
    with rejects(ErrorCode.WORKSPACE_ARCHIVED):
        manager.remove_dependency(other_scope.id, remote_link.id, remote_link.version)


def test_duplicate_and_supersession_use_canonical_relationships(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    a, b, c = [
        manager.create_work_item({"title": title})
        for title in ("Previous", "Current", "Alternative")
    ]
    original = manager.mark_duplicate(
        scope, a.id, b.id, a.version, reason="Same intent"
    )
    duplicate = manager.list_relationships(scope, {"kind": "duplicates"}).items[0]
    assert duplicate.source.id == a.id and duplicate.target.id == b.id
    with rejects(ErrorCode.DUPLICATE_TARGET_CONFLICT):
        manager.create_relationship(
            {
                "kind": "duplicates",
                "source": {"kind": "work_item", "id": a.id},
                "target": {"kind": "work_item", "id": c.id},
            }
        )
    removed = manager.remove_relationship(scope, duplicate.id, duplicate.version)
    assert manager.get_duplicate_target(scope, a.id) is None
    assert manager.get_work_item(scope, a.id) == original
    assert manager.list_duplicate_history(scope, a.id).items == [removed]
    restored = manager.mark_duplicate(scope, a.id, b.id, original.version)
    assert (
        manager.list_relationships(scope, {"kind": "duplicates"}).items[0].id
        == duplicate.id
    )
    assert manager.get_duplicate_target(scope, restored.id) == b
    manager.supersede_work_item(scope, b.id, c.id, b.version)
    (next_link,) = manager.list_relationships(scope, {"kind": "supersedes"}).items
    assert next_link.source.id == c.id and next_link.target.id == b.id
    assert manager.get_intake_context(scope, b.id).superseded_by == next_link
    with rejects(ErrorCode.SUPERSESSION_CONFLICT):
        manager.create_relationship(
            {
                "kind": "supersedes",
                "source": {"kind": "work_item", "id": a.id},
                "target": {"kind": "work_item", "id": b.id},
            }
        )


def test_dependency_replacement_restoration_and_hierarchy_independence(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project_type = manager.resolve_work_type_by_key(scope, "project")
    first = manager.create_work_item(
        {"title": "First project", "type_id": project_type.id}
    )
    second = manager.create_work_item(
        {"title": "Second project", "type_id": project_type.id}
    )
    a = manager.create_child_work_item(scope, first.id, {"title": "Depends"})
    b = manager.create_child_work_item(
        scope, second.id, {"title": "Initial prerequisite"}
    )
    c = manager.create_child_work_item(
        scope, second.id, {"title": "Other prerequisite"}
    )
    d = manager.create_child_work_item(scope, second.id, {"title": "Replacement"})
    ab = manager.add_dependency(scope, a.id, b.id, reason="Required")
    ac = manager.add_dependency(scope, a.id, c.id)
    manager.add_dependency(scope, d.id, a.id)
    manager.add_dependency(scope, first.id, a.id)
    assert {
        i.prerequisite_id for i in manager.list_direct_prerequisites(scope, a.id).items
    } == {b.id, c.id}
    assert {
        i.dependent_id for i in manager.list_direct_dependents(scope, a.id).items
    } == {first.id, d.id}
    assert manager.get_work_item(scope, a.id).parent_id == first.id
    assert manager.get_work_item(scope, b.id).parent_id == second.id
    initial_total = manager.list_activity(scope).total
    with rejects(ErrorCode.DEPENDENCY_CYCLE) as error:
        manager.replace_dependency(scope, ab.id, d.id, ab.version)
    assert error.value.details is not None
    assert error.value.details["cycle"] == [str(a.id), str(d.id), str(a.id)]
    assert manager.get_dependency(scope, ab.id) == ab
    assert manager.list_activity(scope).total == initial_total
    with rejects(ErrorCode.SELF_RELATIONSHIP):
        manager.add_dependency(scope, a.id, a.id)
    with rejects(ErrorCode.DEPENDENCY_CYCLE):
        manager.add_dependency(scope, c.id, d.id)
    manager.delete_work_item(scope, b.id, b.version)
    assert manager.get_dependency_readiness(scope, a.id).unsatisfied_count == 2
    e = manager.create_work_item({"title": "Eligible replacement"})
    ae = manager.replace_dependency(
        scope, ab.id, e.id, ab.version, reason="Replace obsolete prerequisite"
    )
    assert ae.source.id == a.id and ae.target.id == e.id
    historical = manager.get_dependency(scope, ab.id, include_removed=True)
    assert historical.deleted_at is not None
    assert (
        manager.list_activity(
            scope, {"target_kind": "relationship", "target_id": ab.id}
        )
        .items[0]
        .event_type
        is ActivityType.DEPENDENCY_REPLACED
    )
    replacement_events = manager.list_activity(
        scope, {"target_kind": "relationship", "target_id": ae.id}
    ).items
    assert [event.event_type for event in replacement_events] == [
        ActivityType.DEPENDENCY_REPLACED
    ]
    with rejects(ErrorCode.RESOURCE_DELETED):
        manager.restore_relationship(scope, ab.id, historical.version)
    removed_ac = manager.remove_dependency(scope, ac.id, ac.version)
    manager.add_dependency(scope, c.id, a.id)
    with rejects(ErrorCode.DEPENDENCY_CYCLE):
        manager.restore_relationship(scope, ac.id, removed_ac.version)
    assert manager.get_dependency(scope, ac.id, include_removed=True) == removed_ac
    assert manager.get_work_item(scope, a.id) == a


def test_dependency_satisfaction_and_visibility_follow_canonical_state(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    dependent = manager.create_work_item({"title": "Release"})
    prerequisite = manager.create_work_item({"title": "Test"})
    relation = manager.add_dependency(scope, dependent.id, prerequisite.id)
    other = manager.create_work_item({"title": "Other"})
    finished = manager.create_status_definition(
        scope, {"key": "done_external", "name": "Delivered", "category": "completed"}
    )

    def issue() -> BlockerReason | None:
        return manager.list_prerequisites(scope, dependent.id).items[0].reason_code

    assert issue() is BlockerReason.PREREQUISITE_PENDING
    started = manager.start_work_item(scope, prerequisite.id, prerequisite.version)
    assert issue() is BlockerReason.PREREQUISITE_ACTIVE
    paused = manager.pause_work_item(scope, started.id, started.version)
    assert issue() is BlockerReason.PREREQUISITE_ACTIVE
    archived = manager.archive_work_item(scope, paused.id, paused.version)
    assert issue() is BlockerReason.PREREQUISITE_ARCHIVED_INCOMPLETE
    assert manager.get_dependency(scope, relation.id) == relation
    with rejects(ErrorCode.RESOURCE_ARCHIVED):
        manager.add_dependency(scope, other.id, archived.id)
    open_again = manager.unarchive_work_item(scope, archived.id, archived.version)
    cancelled = manager.cancel_work_item(scope, open_again.id, open_again.version)
    assert issue() is BlockerReason.PREREQUISITE_CANCELLED
    reopened = manager.reopen_work_item(
        scope, cancelled.id, cancelled.version, reason="Retest"
    )
    assert issue() is BlockerReason.PREREQUISITE_PENDING
    done = manager.complete_work_item(
        scope, reopened.id, reopened.version, target_status_id=finished.id
    )
    assert (
        issue() is None and manager.get_dependency_readiness(scope, dependent.id).ready
    )
    paused_parent = manager.create_work_item({"title": "Parent"})
    moved = manager.move_work_item(scope, done.id, paused_parent.id, done.version)
    parent = manager.archive_work_item(scope, paused_parent.id, paused_parent.version)
    assert issue() is None
    manager.unarchive_work_item(scope, parent.id, parent.version)
    deleted = manager.delete_work_item(scope, moved.id, moved.version)
    assert issue() is BlockerReason.PREREQUISITE_DELETED
    assert manager.get_dependency(scope, relation.id) == relation
    restored = manager.restore_work_item(scope, deleted.id, deleted.version)
    assert issue() is None
    duplicate = manager.mark_duplicate(scope, restored.id, other.id, restored.version)
    assert issue() is BlockerReason.PREREQUISITE_DUPLICATE
    undup = manager.unmark_duplicate(scope, duplicate.id, duplicate.version)
    obsolete = manager.supersede_work_item(scope, undup.id, other.id, undup.version)
    assert issue() is BlockerReason.PREREQUISITE_SUPERSEDED
    manager.complete_work_item(scope, other.id, other.version)
    assert issue() is BlockerReason.PREREQUISITE_SUPERSEDED
    current = manager.remove_supersession(scope, obsolete.id, obsolete.version)
    assert issue() is None
    manager.reopen_work_item(scope, current.id, current.version, reason="Regression")
    assert issue() is BlockerReason.PREREQUISITE_PENDING
    assert manager.get_work_item(scope, dependent.id) == dependent
    assert manager.list_lifecycle_history(scope, dependent.id).total == 0


def test_explicit_blockers_and_bounded_explanations(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Has multiple issues"})
    first = manager.create_work_item({"title": "Prerequisite"})
    dep = manager.add_dependency(
        scope, item.id, first.id, description="External sign-off"
    )
    desk = manager.create_work_blocker(
        scope,
        item.id,
        {
            "title": "Missing equipment",
            "references": [{"uri": "https://example.com/device"}],
        },
    )
    answer = manager.create_work_blocker(scope, item.id, {"title": "Awaiting reply"})
    assert export_work_blocker(desk)["title"] == "Missing equipment"
    assert manager.get_work_blocker(scope, desk.id) == desk
    assert manager.list_work_blockers(scope, {"work_item_id": item.id}).total == 2
    summary = manager.get_blocker_summary(scope, item.id)
    assert summary.by_reason == {
        BlockerReason.PREREQUISITE_PENDING: 1,
        BlockerReason.EXPLICIT_BLOCKER: 2,
    }
    assert summary.total_blockers == 3
    details = manager.list_blockers(scope, item.id, {"limit": 1})
    assert (
        details.total == 3
        and details.has_more
        and details.items[0].relationship_id == dep.id
    )
    explicit = manager.list_blockers(scope, item.id, {"limit": 2, "offset": 1})
    assert {entry.explicit_blocker_id for entry in explicit.items} == {
        desk.id,
        answer.id,
    }
    assert not explicit.has_more
    before = manager.get_dependency_readiness(scope, item.id, {"limit": 1})
    assert not before.ready and before.truncated and before.total_blockers == 3
    updated = manager.update_work_blocker(
        scope, desk.id, {"description": "Deliver by Friday"}, desk.version
    )
    with rejects(ErrorCode.IMMUTABLE_FIELD):
        manager.update_work_blocker(
            scope,
            desk.id,
            cast(WorkBlockerPatch, {"resolved_by": desk.created_by}),
            updated.version,
        )
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.resolve_work_blocker(scope, desk.id, desk.version)
    resolved = manager.resolve_work_blocker(
        scope, desk.id, updated.version, reason="Delivered"
    )
    assert resolved.resolved_at is not None and resolved.resolved_by == desk.created_by
    assert resolved.resolution_reason == "Delivered"
    assert (
        manager.resolve_work_blocker(scope, resolved.id, resolved.version) == resolved
    )
    assert manager.list_work_blockers(scope, {"resolution_state": "only"}).items == [
        resolved
    ]
    manager.complete_work_item(scope, first.id, first.version)
    assert not manager.get_dependency_readiness(scope, item.id).ready
    manager.resolve_work_blocker(scope, answer.id, answer.version)
    assert manager.get_dependency_readiness(scope, item.id).ready
    reopened = manager.reopen_work_blocker(
        scope, resolved.id, resolved.version, reason="Missing again"
    )
    assert (
        reopened.resolved_at
        is reopened.resolved_by
        is reopened.resolution_reason
        is None
    )
    assert manager.get_dependency_readiness(scope, item.id).explicit_blocker_count == 1
    assert manager.get_work_item(scope, item.id) == item
    active = manager.start_work_item(scope, item.id, item.version)
    assert not manager.get_dependency_readiness(scope, item.id).ready
    terminal = manager.complete_work_item(scope, active.id, active.version)
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.create_work_blocker(scope, terminal.id, {"title": "Terminal"})
    final_blocker = manager.resolve_work_blocker(scope, reopened.id, reopened.version)
    assert final_blocker.resolved_by == desk.created_by
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.reopen_work_blocker(scope, final_blocker.id, final_blocker.version)
    events = manager.list_activity(
        scope, {"target_kind": "work_blocker", "target_id": desk.id}
    )
    assert events.total == 5
    assert events.items[1].event_type is ActivityType.WORK_BLOCKER_REOPENED
    assert events.items[1].changes["resolution_reason"] == {
        "before": "Delivered",
        "after": None,
    }


def test_graph_paths_order_and_read_only_impact(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    root, one, two, shared, independent = [
        manager.create_work_item({"title": title})
        for title in ("Root", "First", "Second", "Shared", "Independent")
    ]
    first = manager.add_dependency(scope, root.id, one.id)
    manager.add_dependency(scope, root.id, two.id)
    manager.add_dependency(scope, one.id, shared.id)
    manager.add_dependency(scope, two.id, shared.id)
    graph = manager.get_dependency_graph(scope, root.id)
    assert [n.depth for n in graph.nodes] == [0, 1, 1, 2]
    assert {n.work_item_id for n in graph.nodes} == {root.id, one.id, two.id, shared.id}
    assert len(graph.edges) == 4 and not graph.truncated
    limits: tuple[DependencyGraphQueryInput, ...] = (
        {"max_nodes": 2},
        {"max_edges": 1},
        {"max_depth": 1},
    )
    for query in limits:
        limited = manager.get_dependency_graph(scope, root.id, query)
        assert limited.truncated
        assert len(limited.nodes) < 4 and len(limited.edges) < 4
    assert len(manager.list_transitive_prerequisites(scope, root.id).nodes) == 3
    assert len(manager.list_transitive_dependents(scope, shared.id).nodes) == 3
    both = manager.get_dependency_graph(scope, one.id, {"direction": "both"})
    assert len(both.edges) == 4 and len(both.nodes) == 4
    paths = manager.get_dependency_paths(scope, root.id, shared.id)
    assert set(paths.paths) == {
        (root.id, one.id, shared.id),
        (root.id, two.id, shared.id),
    }
    assert not paths.truncated
    short = manager.get_dependency_paths(scope, root.id, shared.id, {"max_paths": 1})
    assert len(short.paths) == 1 and short.truncated
    assert not manager.get_dependency_paths(scope, root.id, independent.id).paths

    done_shared = manager.complete_work_item(scope, shared.id, shared.version)
    active_one = manager.start_work_item(scope, one.id, one.version)
    done_two = manager.complete_work_item(scope, two.id, two.version)
    selected = [root.id, independent.id]
    order = manager.get_dependency_order(scope, selected)
    assert order == manager.get_dependency_order(scope, list(reversed(selected)))
    assert order.ordered_work_item_ids == (independent.id, root.id)
    assert set(order.external_prerequisites) == {one.id, two.id, shared.id}
    assert order.unsatisfied_external_prerequisites == (one.id,)
    extended = manager.get_dependency_order(
        scope, selected, include_external_prerequisites=True
    )
    assert set(extended.dependency_layers[0]) == {independent.id, shared.id}
    assert set(extended.dependency_layers[1]) == {one.id, two.id}
    assert extended.dependency_layers[2] == (root.id,)
    projected = manager.get_dependency_order(scope, [root.id, shared.id])
    assert projected.ordered_work_item_ids == (shared.id, root.id)

    baseline = manager.list_activity(scope).total
    impact = manager.get_dependency_impact(scope, shared.id)
    assert {entry.dependent_id for entry in impact.direct_dependents} == {
        one.id,
        two.id,
    }
    assert [node.work_item_id for node in impact.transitive_dependents] == [root.id]
    changes: list[DependencyChange] = [
        {"kind": "reopen_prerequisite", "work_item_id": shared.id},
        {"kind": "delete_prerequisite", "work_item_id": shared.id},
        {"kind": "supersede_prerequisite", "work_item_id": shared.id},
    ]
    for change in changes:
        predicted = manager.preview_dependency_change(scope, change)
        assert predicted.active_dependents_affected == (one.id,)
        assert predicted.completed_dependents_affected == (two.id,)
        assert all(
            effect.ready_before and not effect.ready_after
            for effect in predicted.direct_dependents
        )
        assert predicted.transitive_dependents == impact.transitive_dependents
    pending = manager.preview_dependency_change(
        scope, {"kind": "cancel_prerequisite", "work_item_id": one.id}
    )
    (effect,) = pending.direct_dependents
    assert effect.reason_before is BlockerReason.PREREQUISITE_ACTIVE
    assert effect.reason_after is BlockerReason.PREREQUISITE_CANCELLED
    assert not effect.ready_before and not effect.ready_after
    removal = manager.preview_dependency_change(
        scope, {"kind": "remove_dependency", "relationship_id": first.id}
    )
    assert (
        removal.direct_dependents[0].ready_after
        and not removal.direct_dependents[0].present_after
    )
    addition = manager.preview_dependency_change(
        scope,
        {
            "kind": "add_dependency",
            "dependent_id": independent.id,
            "prerequisite_id": one.id,
        },
    )
    assert (
        not addition.direct_dependents[0].ready_after
        and not addition.direct_dependents[0].present_before
    )
    with rejects(ErrorCode.DEPENDENCY_CYCLE):
        manager.preview_dependency_change(
            scope,
            {
                "kind": "add_dependency",
                "dependent_id": shared.id,
                "prerequisite_id": root.id,
            },
        )
    assert manager.list_activity(scope).total == baseline
    assert manager.get_work_item(scope, shared.id) == done_shared
    assert manager.get_work_item(scope, one.id) == active_one
    assert manager.get_work_item(scope, two.id) == done_two
    assert manager.get_work_item(scope, root.id) == root


def test_filters_combine_coordination_organization_intake_and_lifecycle(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    parent = manager.create_work_item({"title": "Project"})
    names = (
        "Ready",
        "Blocked",
        "Paused",
        "Deferred",
        "Completed",
        "Duplicate",
        "Superseded",
        "Archived",
        "Selected",
        "Only prepared",
        "External blocked",
    )
    (
        ready,
        pending,
        paused,
        deferred,
        completed,
        dupe,
        previous,
        archived,
        selected,
        prepared,
        external_blocked,
    ) = [
        manager.create_child_work_item(scope, parent.id, {"title": title})
        for title in names
    ]
    collection = manager.create_collection({"name": "Release"})
    for item in (ready, pending, selected, external_blocked):
        manager.add_collection_member(scope, collection.id, item.id)
    manager.add_dependency(scope, pending.id, deferred.id)
    manager.add_dependency(scope, external_blocked.id, deferred.id)
    manager.add_dependency(scope, completed.id, deferred.id)
    manager.create_relationship(
        {
            "kind": "contributes_to",
            "source": {"kind": "work_item", "id": ready.id},
            "target": {"kind": "work_item", "id": parent.id},
        }
    )
    active = manager.start_work_item(scope, paused.id, paused.version)
    manager.pause_work_item(scope, active.id, active.version)
    manager.defer_work_item(scope, deferred.id, deferred.version)
    manager.complete_work_item(scope, completed.id, completed.version)
    manager.mark_duplicate(scope, dupe.id, ready.id, dupe.version)
    manager.supersede_work_item(scope, previous.id, ready.id, previous.version)
    manager.archive_work_item(scope, archived.id, archived.version)
    manager.triage_work_item(
        scope,
        selected.id,
        {"maturity": "prepared", "disposition": "selected"},
        selected.version,
    )
    manager.set_work_maturity(scope, prepared.id, "prepared", prepared.version)
    manager.triage_work_item(
        scope,
        external_blocked.id,
        {"maturity": "prepared", "disposition": "selected"},
        external_blocked.version,
    )
    manager.create_work_blocker(scope, pending.id, {"title": "Other issue"})
    baseline = manager.list_activity(scope).total
    assert {
        item.id
        for item in manager.list_actionable_work(
            scope, {"ancestor_id": parent.id}
        ).items
    } == {ready.id, selected.id, prepared.id}
    assert [
        item.id
        for item in manager.list_actionable_work(
            scope, {"collection_id": collection.id}, profile="external_consumer"
        ).items
    ] == [selected.id]
    assert (
        manager.list_blocked_work(
            scope, {"collection_id": collection.id, "limit": 1}
        ).total
        == 2
    )
    assert manager.list_ready_work(scope, {"collection_id": collection.id}).total == 2
    assert [
        item.id
        for item in manager.list_work_items(
            scope, {"dependency_blocked": True, "has_explicit_blockers": True}
        ).items
    ] == [pending.id]
    assert [
        item.id
        for item in manager.list_work_items(scope, {"has_dependents": True}).items
    ] == [deferred.id]
    assert (
        manager.list_work_items(
            scope, {"depends_on_id": deferred.id, "has_unsatisfied_prerequisites": True}
        ).total
        == 3
    )
    assert [
        item.id
        for item in manager.list_work_items(scope, {"required_by_id": pending.id}).items
    ] == [deferred.id]
    assert [
        item.id
        for item in manager.list_work_items(
            scope,
            {"relationship_kind": "contributes_to", "related_work_item_id": parent.id},
        ).items
    ] == [ready.id]
    summary = manager.get_dependency_summary(
        scope, {"collection_id": collection.id, "limit": 1}
    )
    assert (
        summary.total,
        summary.ready,
        summary.blocked,
        summary.with_explicit_blockers,
    ) == (4, 2, 2, 1)
    context = manager.get_coordination_context(scope, pending.id, {"limit": 1})
    assert (
        context.truncated
        and context.blockers.total == 2
        and context.prerequisites.total == 1
    )
    assert (
        context.lifecycle_category is StatusCategory.PENDING
        and not context.readiness.ready
    )
    follow = manager.create_work_item({"title": "Depends on completed but blocked"})
    manager.add_dependency(scope, follow.id, completed.id)
    dependent = manager.get_coordination_context(scope, follow.id)
    assert (
        dependent.readiness.ready
        and dependent.prerequisites.items[0].inconsistent_completion
    )
    assert manager.list_activity(scope).total == baseline + 2
    assert manager.get_work_item(scope, pending.id) == pending


def test_bulk_graph_updates_are_atomic_and_replayable() -> None:
    with open_work_manager(":memory:", max_batch_size=3) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        a, b, c = [
            manager.create_work_item({"title": title}) for title in ("A", "B", "C")
        ]
        commands: list[AddDependency] = [
            {"dependent_id": a.id, "prerequisite_id": b.id},
            {"dependent_id": b.id, "prerequisite_id": c.id},
        ]
        total = manager.list_activity(scope).total
        with rejects(ErrorCode.BATCH_OPERATION_FAILED) as cycle:
            manager.bulk_add_dependencies(
                scope, [*commands, {"dependent_id": c.id, "prerequisite_id": a.id}]
            )
        assert cycle.value.details is not None and cycle.value.details["index"] == 2
        assert cycle.value.details["error_code"] == ErrorCode.DEPENDENCY_CYCLE.value
        assert (
            manager.list_relationships(scope).total == 0
            and manager.list_activity(scope).total == total
        )
        with rejects(ErrorCode.BATCH_LIMIT_EXCEEDED):
            manager.bulk_add_dependencies(scope, commands * 2)
        first, second = manager.bulk_add_dependencies(
            scope, commands, idempotency_key="dependencies"
        )
        assert manager.bulk_add_dependencies(
            scope, commands, idempotency_key="dependencies"
        ) == [first, second]
        with rejects(ErrorCode.IDEMPOTENCY_CONFLICT):
            manager.bulk_add_dependencies(
                scope, list(reversed(commands)), idempotency_key="dependencies"
            )
        with rejects(ErrorCode.BATCH_OPERATION_FAILED):
            manager.bulk_remove_dependencies(
                scope,
                [
                    {"relationship_id": first.id, "expected_version": first.version},
                    {
                        "relationship_id": second.id,
                        "expected_version": second.version + 1,
                    },
                ],
            )
        assert manager.get_dependency(scope, first.id) == first
        assert manager.list_relationships(scope).total == 2
        removed = manager.bulk_remove_dependencies(
            scope,
            [
                {"relationship_id": first.id, "expected_version": first.version},
                {"relationship_id": second.id, "expected_version": second.version},
            ],
        )
        assert all(relation.deleted_at is not None for relation in removed)
        assert (
            manager.bulk_add_dependencies(
                scope, commands, idempotency_key="dependencies"
            )
            == removed
        )
        link: CreateRelationship = {
            "kind": "relates_to",
            "source": {"kind": "work_item", "id": a.id},
            "target": {"kind": "work_item", "id": c.id},
        }
        reversed_link: CreateRelationship = {
            **link,
            "source": link["target"],
            "target": link["source"],
        }
        with rejects(ErrorCode.BATCH_OPERATION_FAILED):
            manager.bulk_create_relationships(scope, [link, reversed_link])
        (created,) = manager.bulk_create_relationships(
            scope, [link], idempotency_key="related"
        )
        assert manager.bulk_create_relationships(
            scope, [reversed_link], idempotency_key="related"
        ) == [created]
        (tombstone,) = manager.bulk_remove_relationships(
            scope,
            [{"relationship_id": created.id, "expected_version": created.version}],
        )
        assert tombstone.deleted_at is not None
        assert manager.list_relationships(scope).total == 0


@given(st.sets(st.tuples(st.integers(0, 5), st.integers(0, 5)), max_size=14))
@settings(max_examples=16, deadline=None)
def test_dag_order_and_mutation_invariants(pairs: set[tuple[int, int]]) -> None:
    with open_work_manager(":memory:") as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        items = [
            manager.create_work_item({"title": f"Item {index}"}) for index in range(6)
        ]
        edges = [
            (items[source].id, items[target].id)
            for source, target in sorted(pairs)
            if source > target
        ]
        for source, target in edges:
            manager.add_dependency(scope, source, target)
        order = manager.get_dependency_order(scope, [item.id for item in items])
        positions = {
            key: index for index, key in enumerate(order.ordered_work_item_ids)
        }
        for source, target in edges:
            assert positions[target] < positions[source]
        for layer in order.dependency_layers:
            assert layer == tuple(sorted(layer))
        if edges:
            source, target = edges[-1]
            with rejects(ErrorCode.DEPENDENCY_CYCLE):
                manager.add_dependency(scope, target, source)
            edge = manager.list_prerequisites(scope, source).items[-1].relationship
            manager.remove_dependency(scope, edge.id, edge.version)
            manager.restore_relationship(scope, edge.id, edge.version + 1)
        assert (
            manager.get_dependency_order(scope, [item.id for item in reversed(items)])
            == order
        )
        assert all(manager.get_work_item(scope, item.id) == item for item in items)
