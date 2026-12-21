from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    CollectionKind,
    CreateCollection,
    WorkItemPatch,
    export_activity,
    export_collection,
    export_membership,
    export_work_item,
)
from work_manager.core.shared import ActivityType
from work_manager.core.work import WorkKind


def test_collections_are_independent_and_classification_is_mutable(
    manager: WorkManager, database: Path
) -> None:
    workspace_id = manager.initialize_storage().defaults.workspace_id
    start = datetime(2025, 4, 5, 10, tzinfo=UTC)
    end = start + timedelta(days=2)
    default = manager.create_collection(
        {"name": " Roadmap "}, idempotency_key="roadmap"
    )
    assert default.kind is CollectionKind.LIST and default.version == 1
    assert default.name.value == "Roadmap" and default.parent_collection_id is None
    assert default.metadata == {} and default.start_at is default.end_at is None
    assert manager.list_collection_members(workspace_id, default.id).total == 0
    assert manager.list_work_items(workspace_id).total == 0
    assert (
        manager.create_collection(
            {"name": "Roadmap", "kind": "list"}, idempotency_key="roadmap"
        )
        == default
    )
    with pytest.raises(WorkManagerError) as conflict:
        manager.create_collection({"name": "Other"}, idempotency_key="roadmap")
    assert conflict.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    for kind in ("list", "portfolio", "iteration", "release", "category"):
        saved = manager.create_collection({"name": "Duplicate", "kind": kind})
        assert saved.kind.value == kind
    assert manager.list_collections(workspace_id, {"kind": "list"}).total == 2
    with pytest.raises(WorkManagerError) as invalid_kind:
        manager.create_collection(
            cast(CreateCollection, {"name": "invalid", "kind": "inbox"})
        )
    assert invalid_kind.value.code is ErrorCode.VALIDATION_ERROR
    with pytest.raises(WorkManagerError) as invalid_window:
        manager.create_collection({"name": "invalid", "start_at": end, "end_at": start})
    assert invalid_window.value.code is ErrorCode.INVALID_TIME_WINDOW
    with pytest.raises(WorkManagerError) as missing_workspace:
        manager.create_collection({"name": "missing", "workspace_id": uuid4()})
    assert missing_workspace.value.code is ErrorCode.WORKSPACE_NOT_FOUND

    item = manager.create_work_item({"title": "One item"})
    member = manager.add_collection_member(workspace_id, default.id, item.id)
    changed = manager.update_collection(
        workspace_id,
        default.id,
        {
            "kind": "iteration",
            "start_at": start,
            "end_at": end,
            "metadata": {"sprint": 4},
        },
        default.version,
    )
    assert changed.id == default.id and changed.version == 2
    assert changed.kind is CollectionKind.ITERATION
    assert manager.get_membership(workspace_id, member.id) == member
    assert manager.update_collection(workspace_id, default.id, {}, 2) == changed
    with pytest.raises(WorkManagerError) as stale:
        manager.update_collection(workspace_id, default.id, {"description": "stale"}, 1)
    assert stale.value.code is ErrorCode.VERSION_CONFLICT
    with pytest.raises(WorkManagerError) as invalid_patch:
        manager.update_collection(
            workspace_id, default.id, {"end_at": start - timedelta(days=1)}, 2
        )
    assert invalid_patch.value.code is ErrorCode.INVALID_TIME_WINDOW
    assert export_collection(changed)["kind"] == "iteration"
    with open_work_manager(database) as restarted:
        assert restarted.get_collection(workspace_id, default.id) == changed
        assert restarted.list_work_items_in_collection(
            workspace_id, default.id
        ).items == [item]


def test_multiple_memberships_share_current_items_and_restore_identity(
    manager: WorkManager,
) -> None:
    workspace_id = manager.initialize_storage().defaults.workspace_id
    root = manager.create_work_item({"title": "Root"})
    item = manager.create_child_work_item(workspace_id, root.id, {"title": "Original"})
    first, second = (
        manager.create_collection({"name": name}) for name in ("First", "Second")
    )
    a = manager.add_collection_member(
        workspace_id, first.id, item.id, metadata={"rank_note": "Important"}
    )
    b = manager.add_collection_member(workspace_id, second.id, item.id)
    assert manager.add_collection_member(workspace_id, first.id, item.id) == a
    assert a.id != b.id and a.work_item_id == b.work_item_id == item.id
    assert [
        result.collection
        for result in manager.list_work_item_memberships(workspace_id, item.id).items
    ] == [first, second]
    changed = manager.update_work_item(workspace_id, item.id, {"title": "Updated"}, 1)
    for collection in (first, second):
        assert manager.list_work_items_in_collection(
            workspace_id, collection.id
        ).items == [changed]
    assert manager.list_collections_for_work_item(workspace_id, item.id).items == [
        first,
        second,
    ]
    removed = manager.remove_collection_member(workspace_id, a.id, 1)
    assert removed.deleted_at is not None and removed.version == 2
    assert manager.remove_collection_member(workspace_id, a.id, 2) == removed
    assert manager.list_collection_members(workspace_id, first.id).total == 0
    assert manager.get_membership(workspace_id, a.id, include_deleted=True) == removed
    assert manager.get_membership(workspace_id, b.id) == b
    assert manager.get_work_item(workspace_id, item.id) == changed
    assert changed.parent_id == root.id
    revived = manager.add_collection_member(
        workspace_id, first.id, item.id, expected_version=2
    )
    assert revived.id == a.id and revived.metadata == a.metadata
    assert (
        revived.created_at == a.created_at
        and revived.position == a.position
        and revived.version == 3
    )
    assert export_membership(revived)["position"] == a.position
    events = manager.list_activity(
        workspace_id, {"target_kind": "membership", "target_id": a.id}
    ).items
    assert [event.event_type for event in events] == [
        ActivityType.MEMBERSHIP_RESTORED,
        ActivityType.MEMBERSHIP_REMOVED,
        ActivityType.MEMBERSHIP_ADDED,
    ]
    for event in events:
        assert export_activity(event)["target"]["kind"] == "membership"
        changes = event.changes["collection_id"]
        assert isinstance(changes, dict) and changes["after"] == str(first.id)


def test_collection_tree_lifecycle_and_memberships_are_independent(
    manager: WorkManager,
) -> None:
    workspace_id = manager.initialize_storage().defaults.workspace_id
    grand = manager.create_collection({"name": "Top", "kind": "portfolio"})
    zulu = manager.create_collection({"name": "Zulu", "parent_collection_id": grand.id})
    alpha = manager.create_collection(
        {"name": "Alpha", "parent_collection_id": grand.id}
    )
    leaf = manager.create_collection({"name": "Leaf", "parent_collection_id": alpha.id})
    item = manager.create_work_item({"title": "Member"})
    member = manager.add_collection_member(workspace_id, leaf.id, item.id)
    assert manager.list_child_collections(workspace_id, grand.id).items == [alpha, zulu]
    assert manager.get_parent_collection(workspace_id, leaf.id) == alpha
    assert manager.list_collection_ancestors(workspace_id, leaf.id).items == [
        grand,
        alpha,
    ]
    assert manager.list_collection_descendants(workspace_id, grand.id).items == [
        alpha,
        leaf,
        zulu,
    ]
    assert manager.list_collection_descendants(
        workspace_id, grand.id, {"max_depth": 1}
    ).items == [alpha, zulu]
    assert manager.list_collection_members(workspace_id, grand.id).total == 0
    tree = manager.get_collection_tree(workspace_id, grand.id, max_nodes=2)
    assert (
        tree.truncated
        and tree.roots[0].has_more_children
        and tree.roots[0].children[0].has_more_children
    )
    with pytest.raises(WorkManagerError) as cycle:
        manager.move_collection(workspace_id, grand.id, leaf.id, 1)
    assert cycle.value.code is ErrorCode.HIERARCHY_CYCLE
    with pytest.raises(WorkManagerError) as children:
        manager.delete_collection(workspace_id, grand.id, 1)
    assert children.value.code is ErrorCode.RESOURCE_HAS_CHILDREN
    moved = manager.move_collection(workspace_id, alpha.id, zulu.id, 1)
    assert moved.id == alpha.id and moved.version == 2
    assert manager.get_parent_collection(workspace_id, leaf.id) == moved
    assert manager.get_membership(workspace_id, member.id) == member
    assert manager.move_collection(workspace_id, moved.id, zulu.id, 2) == moved
    assert manager.list_collections(
        workspace_id, {"parent_collection_id": zulu.id}
    ).items == [moved]
    assert manager.list_collections(workspace_id, {"root_only": True}).items == [grand]
    archive = manager.archive_collection(workspace_id, grand.id, 1)
    assert archive.archived_at is not None
    assert manager.list_collections(workspace_id).items == []
    assert (
        manager.list_collections(
            workspace_id, {"effective_archive_state": "only"}
        ).total
        == 4
    )
    assert manager.get_collection(workspace_id, leaf.id, include_archived=True) == leaf
    assert manager.get_work_item(workspace_id, item.id) == item
    assert manager.list_collection_members(workspace_id, leaf.id).total == 0
    assert (
        manager.list_collection_members(workspace_id, leaf.id, {"archive_state": "any"})
        .items[0]
        .membership
        == member
    )
    assert (
        manager.get_collection_tree(workspace_id, include_archived=True)
        .roots[0]
        .collection
        == archive
    )
    manager.unarchive_collection(workspace_id, grand.id, 2)
    deleted = manager.delete_collection(workspace_id, leaf.id, 1)
    assert manager.get_work_item(workspace_id, item.id) == item
    assert manager.list_collection_members(workspace_id, leaf.id).total == 0
    assert (
        manager.list_collection_members(
            workspace_id, leaf.id, {"deletion_state": "only"}
        )
        .items[0]
        .membership
        == member
    )
    manager.archive_collection(workspace_id, alpha.id, 2)
    with pytest.raises(WorkManagerError) as restore_blocked:
        manager.restore_collection(workspace_id, leaf.id, deleted.version)
    assert restore_blocked.value.code is ErrorCode.PARENT_ARCHIVED
    manager.unarchive_collection(workspace_id, alpha.id, 3)
    restored = manager.restore_collection(workspace_id, leaf.id, 2)
    assert restored.id == leaf.id and restored.parent_collection_id == alpha.id
    assert manager.get_membership(workspace_id, member.id) == member
    events = manager.list_activity(
        workspace_id, {"target_kind": "collection", "target_id": alpha.id}
    ).items
    change = next(
        event.changes["parent_collection_id"]
        for event in events
        if event.event_type is ActivityType.COLLECTION_MOVED
    )
    assert change == {"before": str(grand.id), "after": str(zulu.id)}


def test_structural_navigation_moves_projects_and_context(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    expected_types = {kind.value for kind in WorkKind}
    assert {
        work_type.key for work_type in manager.list_work_types(scope)
    } == expected_types
    project_type = manager.resolve_work_type_by_key(scope, "project")
    bug_type = manager.resolve_work_type_by_key(scope, "bug")
    assert manager.get_work_type(scope, project_type.id) == project_type
    project = manager.create_work_item({"title": "Project", "type_id": project_type.id})
    a = manager.create_child_work_item(
        scope, project.id, {"title": "Nested", "type_id": project_type.id}
    )
    b = manager.create_child_work_item(
        scope, project.id, {"title": "Bug", "type_id": bug_type.id}
    )
    leaf = manager.create_child_work_item(
        scope, a.id, {"title": "Child"}, idempotency_key="child"
    )
    assert (
        manager.create_child_work_item(
            scope, a.id, {"title": " Child "}, idempotency_key="child"
        )
        == leaf
    )
    standalone = manager.create_work_item({"title": "Standalone"})
    collection = manager.create_collection({"name": "Related"})
    member = manager.add_collection_member(scope, collection.id, a.id)
    assert manager.list_work_item_memberships(scope, leaf.id).total == 0
    assert manager.list_root_work_items(scope).items == [project, standalone]
    assert manager.get_parent(scope, project.id) is None
    assert manager.get_parent(scope, leaf.id) == a
    assert manager.list_children(scope, project.id).items == [a, b]
    assert manager.list_ancestors(scope, project.id).total == 0
    assert manager.list_ancestors(scope, leaf.id).items == [project, a]
    assert manager.list_descendants(scope, leaf.id).total == 0
    assert manager.count_children(scope, project.id) == 2
    assert manager.count_descendants(scope, project.id) == 3
    assert manager.list_descendants(scope, project.id, {"max_depth": 1}).items == [a, b]
    assert manager.list_descendants(
        scope, project.id, {"limit": 1, "offset": 1}
    ).items == [leaf]
    assert manager.get_work_item_path(scope, leaf.id, limit=2).items == [a, leaf]
    assert manager.get_work_item_path(scope, leaf.id, limit=2).offset == 1
    context = manager.get_organization_context(scope, a.id)
    assert (
        context.item == a
        and context.parent == project
        and context.workspace.id == scope
    )
    assert context.ancestors.items == [project] and context.children.items == [leaf]
    assert context.memberships.items[0].membership == member
    assert manager.list_work_items(scope, {"root_only": True}).total == 2
    assert manager.list_work_items(scope, {"parent_id": a.id}).items == [leaf]
    assert manager.list_work_items(scope, {"ancestor_id": project.id}).total == 3
    assert manager.list_work_items(
        scope, {"type_key": "bug", "ancestor_id": project.id}
    ).items == [b]
    associated = manager.list_work_items(
        scope, {"collection_id": collection.id, "limit": 1}
    )
    assert associated.items == [a] and associated.total == 1
    tree = manager.get_work_tree(scope, max_depth=1)
    assert tree.truncated and tree.roots[0].children[0].has_more_children
    subtree = manager.get_work_subtree(scope, a.id, max_nodes=1)
    assert subtree.item == a and subtree.has_more_children and subtree.children == []
    assert [
        node.item for node in manager.get_work_subtree(scope, project.id).children
    ] == [a, b]
    assert manager.get_work_item(scope, project.id) == project
    assert export_work_item(leaf).get("position") == leaf.position

    with pytest.raises(WorkManagerError) as cycle:
        manager.move_work_item(scope, project.id, leaf.id, 1)
    assert cycle.value.code is ErrorCode.HIERARCHY_CYCLE
    with pytest.raises(WorkManagerError) as self_parent:
        manager.move_work_item(scope, project.id, project.id, 1)
    assert self_parent.value.code is ErrorCode.HIERARCHY_CYCLE
    with pytest.raises(WorkManagerError) as missing:
        manager.move_work_item(scope, a.id, uuid4(), 1)
    assert missing.value.code is ErrorCode.INVALID_PARENT
    moved = manager.move_work_item(scope, a.id, standalone.id, 1)
    assert moved.id == a.id and moved.version == 2 and moved.definition_revision == 1
    assert manager.move_work_item(scope, a.id, standalone.id, 2) == moved
    assert manager.get_work_item_path(scope, leaf.id).items == [standalone, moved, leaf]
    assert manager.get_membership(scope, member.id) == member
    moved = manager.move_work_item(scope, a.id, None, 2)
    assert (
        moved.parent_id is None
        and manager.list_root_work_items(scope).items[-1] == moved
    )
    changed = manager.change_work_item_type(scope, a.id, bug_type.id, 3)
    assert changed.type_id == bug_type.id and changed.id == a.id
    assert changed.definition_revision == 2 and changed.version == 4
    assert (
        manager.get_parent(scope, leaf.id) == changed
        and manager.get_membership(scope, member.id) == member
    )
    assert manager.change_work_item_type(scope, a.id, bug_type.id, 4) == changed
    assert manager.get_work_item(scope, project.id).status_id == project.status_id
    history = manager.list_activity(
        scope, {"target_kind": "work_item", "target_id": a.id}
    ).items
    assert history[0].event_type is ActivityType.WORK_ITEM_TYPE_CHANGED
    assert history[0].changes["type_id"] == {
        "before": str(project_type.id),
        "after": str(bug_type.id),
    }
    assert history[1].changes["parent_id"] == {
        "before": str(standalone.id),
        "after": None,
    }
    assert history[2].changes["parent_id"] == {
        "before": str(project.id),
        "after": str(standalone.id),
    }


def test_work_archive_leaf_and_bottom_up_restore(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    parent = manager.create_work_item({"title": "Parent"})
    child = manager.create_child_work_item(scope, parent.id, {"title": "Child"})
    second = manager.create_child_work_item(
        scope, parent.id, {"title": "Independent archive"}
    )
    collection = manager.create_collection({"name": "See child"})
    member = manager.add_collection_member(scope, collection.id, child.id)
    archived_child = manager.archive_work_item(scope, second.id, 1)
    assert manager.list_leaf_work_items(scope).items == [child]
    assert manager.list_leaf_work_items(scope, leaf_kind="visible").items == [child]
    assert manager.count_children(scope, parent.id) == 1
    assert manager.count_children(scope, parent.id, {"archive_state": "any"}) == 2
    with pytest.raises(WorkManagerError) as has_children:
        manager.delete_work_item(scope, parent.id, 1)
    assert has_children.value.code is ErrorCode.RESOURCE_HAS_CHILDREN
    archived_parent = manager.archive_work_item(scope, parent.id, 1)
    assert manager.get_work_tree(scope).roots == []
    assert manager.list_work_items(scope).total == 0
    assert (
        manager.list_work_items(scope, {"effective_archive_state": "only"}).total == 3
    )
    assert manager.get_work_item(scope, child.id, include_archived=True) == child
    assert (
        manager.get_work_item(scope, second.id, include_archived=True) == archived_child
    )
    assert manager.list_collection_members(scope, collection.id).items == []
    assert manager.add_collection_member(scope, collection.id, child.id) == member
    assert (
        manager.list_collection_members(scope, collection.id, {"archive_state": "any"})
        .items[0]
        .membership
        == member
    )
    assert (
        manager.list_activity(
            scope, {"target_kind": "work_item", "target_id": child.id}
        ).total
        == 1
    )
    with pytest.raises(WorkManagerError) as archived:
        manager.update_work_item(scope, child.id, {"description": "Blocked"}, 1)
    assert archived.value.code is ErrorCode.RESOURCE_ARCHIVED
    with pytest.raises(WorkManagerError) as archived_dest:
        manager.create_child_work_item(scope, parent.id, {"title": "Blocked"})
    assert archived_dest.value.code is ErrorCode.PARENT_ARCHIVED
    manager.unarchive_work_item(scope, parent.id, archived_parent.version)
    assert manager.list_children(scope, parent.id).items == [child]
    assert manager.get_membership(scope, member.id) == member
    gone = manager.delete_work_item(scope, child.id, 1)
    assert manager.count_descendants(scope, parent.id) == 0
    assert (
        manager.count_descendants(
            scope, parent.id, {"archive_state": "any", "deletion_state": "any"}
        )
        == 2
    )
    assert (
        manager.list_leaf_work_items(scope, leaf_kind="visible").items[0].id
        == parent.id
    )
    assert manager.list_leaf_work_items(scope).total == 0
    assert manager.list_collection_members(scope, collection.id).total == 0
    assert manager.get_membership(scope, member.id, include_deleted=True) == member
    manager.delete_work_item(scope, second.id, 2)
    assert manager.list_leaf_work_items(scope).items[0].id == parent.id
    deleted_parent = manager.delete_work_item(scope, parent.id, 3)
    with pytest.raises(WorkManagerError) as unavailable:
        manager.restore_work_item(scope, child.id, gone.version)
    assert unavailable.value.code is ErrorCode.PARENT_DELETED
    assert (
        manager.get_work_item(scope, child.id, include_deleted=True).parent_id
        == parent.id
    )
    manager.restore_work_item(scope, parent.id, deleted_parent.version)
    restored = manager.restore_work_item(scope, child.id, gone.version)
    assert (
        restored.id == child.id
        and restored.position == child.position
        and restored.parent_id == parent.id
    )
    assert manager.get_membership(scope, member.id) == member
    stuck = manager.restore_work_item(scope, second.id, 3)
    assert stuck.archived_at == archived_child.archived_at
    assert manager.list_children(scope, parent.id).items == [restored]


def test_independent_orders_survive_restart_and_validate_references(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first, second, third = [
        manager.create_work_item({"title": title}) for title in ("A", "B", "C")
    ]
    child = manager.create_child_work_item(scope, first.id, {"title": "child"})
    child_two = manager.create_child_work_item(scope, first.id, {"title": "child #2"})
    left, right = [
        manager.create_collection({"name": name}) for name in ("Left", "Right")
    ]
    lm = [
        manager.add_collection_member(scope, left.id, item.id)
        for item in (first, second, third)
    ]
    rm = [
        manager.add_collection_member(scope, right.id, item.id)
        for item in (third, first)
    ]
    reordered = manager.reorder_work_item(scope, third.id, first.id, None, 1)
    assert (
        reordered.version == 2
        and reordered.definition_revision == 1
        and reordered.parent_id is None
    )
    assert manager.reorder_work_item(scope, third.id, first.id, None, 2) == reordered
    last = manager.reorder_work_item(scope, third.id, None, second.id, 2)
    assert last.version == 3
    manager.reorder_work_item(scope, child_two.id, child.id, None, 1)
    assert [item.id for item in manager.list_children(scope, first.id).items] == [
        child_two.id,
        child.id,
    ]
    with pytest.raises(WorkManagerError) as wrong_group:
        manager.reorder_work_item(scope, third.id, child.id, None, 3)
    assert wrong_group.value.code is ErrorCode.INVALID_ORDER_REFERENCE
    with pytest.raises(WorkManagerError) as wrong_collection:
        manager.reorder_collection_member(scope, lm[0].id, rm[0].id, None, 1)
    assert wrong_collection.value.code is ErrorCode.INVALID_ORDER_REFERENCE
    with pytest.raises(WorkManagerError) as wrong_order:
        manager.reorder_work_item(scope, third.id, first.id, second.id, 3)
    assert wrong_order.value.code is ErrorCode.INVALID_ORDER_REFERENCE
    moved_member = manager.reorder_collection_member(scope, lm[2].id, lm[0].id, None, 1)
    assert moved_member.version == 2 and moved_member.position != rm[0].position
    assert manager.get_work_item(scope, third.id) == last
    assert (
        manager.reorder_collection_member(scope, lm[2].id, lm[0].id, None, 2)
        == moved_member
    )
    order_history = manager.list_activity(
        scope, {"target_kind": "work_item", "target_id": third.id}
    ).items
    assert order_history[0].changes["position"] == {
        "before": reordered.position,
        "after": last.position,
    }
    with open_work_manager(database) as restarted:
        assert [item.id for item in restarted.list_root_work_items(scope).items] == [
            first.id,
            second.id,
            third.id,
        ]
        assert [
            entry.item.id
            for entry in restarted.list_collection_members(scope, left.id).items
        ] == [third.id, first.id, second.id]
        assert [
            entry.item.id
            for entry in restarted.list_collection_members(scope, right.id).items
        ] == [third.id, first.id]


def test_cross_workspace_organization_and_patch_validation(
    manager: WorkManager,
) -> None:
    first = manager.initialize_storage().defaults.workspace_id
    other = manager.create_workspace({"name": "Other"}).id
    a = manager.create_work_item({"title": "A"})
    b = manager.create_work_item({"title": "B", "workspace_id": other})
    local = manager.create_collection({"name": "Local"})
    remote = manager.create_collection({"name": "Remote", "workspace_id": other})
    for call in (
        lambda: manager.move_work_item(first, a.id, b.id, 1),
        lambda: manager.create_child_work_item(first, b.id, {"title": "Invalid"}),
        lambda: manager.move_collection(first, local.id, remote.id, 1),
        lambda: manager.create_collection(
            {"name": "Invalid", "parent_collection_id": remote.id}
        ),
    ):
        with pytest.raises(WorkManagerError) as e:
            call()
        assert e.value.code is ErrorCode.INVALID_PARENT
    for call in (
        lambda: manager.add_collection_member(first, local.id, b.id),
        lambda: manager.add_collection_member(first, remote.id, a.id),
        lambda: manager.get_work_subtree(first, b.id),
        lambda: manager.list_collection_descendants(first, remote.id),
    ):
        with pytest.raises(WorkManagerError) as e:
            call()
        assert e.value.code is ErrorCode.RESOURCE_NOT_FOUND
    assert manager.list_work_items(first, {"parent_id": b.id}).total == 0
    assert manager.list_work_items(first, {"collection_id": remote.id}).total == 0
    assert (
        manager.list_collections(first, {"parent_collection_id": remote.id}).total == 0
    )
    with pytest.raises(WorkManagerError) as immutable:
        manager.update_work_item(first, a.id, cast(WorkItemPatch, {"position": "0"}), 1)
    assert immutable.value.code is ErrorCode.IMMUTABLE_FIELD
    with pytest.raises(WorkManagerError) as wrong_type:
        manager.change_work_item_type(
            first, a.id, manager.resolve_work_type_by_key(other, "bug").id, 1
        )
    assert wrong_type.value.code is ErrorCode.WORK_TYPE_NOT_FOUND


@settings(max_examples=18, deadline=None)
@given(st.lists(st.tuples(st.integers(0, 5), st.integers(0, 6)), max_size=20))
def test_generated_reparenting_sequences_preserve_a_forest(
    moves: list[tuple[int, int]],
) -> None:
    with open_work_manager(":memory:") as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        items = [manager.create_work_item({"title": str(i)}) for i in range(6)]
        parents: list[int | None] = [None] * len(items)
        for node, target in moves:
            destination = target if target < len(items) else None
            cursor = destination
            while cursor is not None and cursor != node:
                cursor = parents[cursor]
            if cursor == node:
                with pytest.raises(WorkManagerError) as cycle:
                    manager.move_work_item(
                        scope, items[node].id, items[target].id, items[node].version
                    )
                assert cycle.value.code is ErrorCode.HIERARCHY_CYCLE
            else:
                parent_id = items[destination].id if destination is not None else None
                items[node] = manager.move_work_item(
                    scope, items[node].id, parent_id, items[node].version
                )
                parents[node] = destination
        observed = manager.list_work_items(scope)
        assert observed.total == len(items)
        for index, item in enumerate(items):
            relation = parents[index]
            assert manager.get_parent(scope, item.id) == (
                items[relation] if relation is not None else None
            )
