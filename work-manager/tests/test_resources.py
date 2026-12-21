from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    CallerContext,
    CreateWorkItem,
    CreateWorkspace,
    WorkItemPatch,
    WorkItemQueryInput,
    WorkspacePatch,
    WorkspaceQueryInput,
    export_activity,
    export_work_item,
    export_workspace,
)
from work_manager.application.validation import Metadata
from work_manager.core.shared import ActivityType
from work_manager.core.work import Disposition, Maturity, Origin, StatusCategory


@contextmanager
def expect_error(code: ErrorCode) -> Generator[WorkManagerError | None, None, None]:
    with pytest.raises(WorkManagerError) as exc:
        yield None
    assert exc.value.code is code
    assert exc.value.message == str(exc.value)


def test_initialization_defaults_and_restart(database: Path) -> None:
    with open_work_manager(database) as service:
        initialized = service.initialize_storage()
        assert initialized.created
        repeat = service.initialize_storage()
        assert repeat.defaults == initialized.defaults and not repeat.created
        workspace = service.get_workspace(initialized.defaults.workspace_id)
        item = service.create_work_item({"title": "  Plan "})
        assert item.title.value == "Plan"
        assert item.workspace_id == workspace.id
        assert item.created_by == initialized.defaults.system_actor_id
        assert item.type_id == initialized.defaults.work_type_id
        assert item.status_id == initialized.defaults.status_id
        assert item.created_at == item.updated_at and item.created_at.tzinfo is UTC
        assert item.version == item.definition_revision == 1
        assert item.provenance.origin is Origin.MANUAL
        assert item.maturity is Maturity.CAPTURED
        assert item.disposition is Disposition.INBOX
        assert item.parent_id is item.archived_at is item.deleted_at is None
        assert item.metadata == {}
        types = {
            work_type.id: work_type
            for work_type in service.list_work_types(workspace.id)
        }
        statuses = {
            status.id: status
            for status in service.list_status_definitions(workspace.id)
        }
        assert types[item.type_id].key == "task"
        assert statuses[item.status_id].category is StatusCategory.PENDING
        assert export_workspace(workspace).get("created_by") == str(item.created_by)
        assert export_work_item(item)["type_id"] == str(item.type_id)
        assert service.list_activity(workspace.id).total == 2

    with open_work_manager(database) as restarted:
        assert restarted.get_work_item(workspace.id, item.id) == item
        assert restarted.get_work_item(workspace.id, item.id).version == 1
        assert restarted.initialize_storage().defaults == initialized.defaults
        assert restarted.list_workspaces().total == 1
        archived = restarted.archive_workspace(workspace.id, workspace.version)
        assert restarted.initialize_storage().defaults == initialized.defaults
        with expect_error(ErrorCode.WORKSPACE_ARCHIVED):
            restarted.create_work_item({"title": "Keep default archived"})
        assert restarted.get_workspace(archived.id, include_archived=True) == archived
        assert restarted.list_workspaces().total == 0


def test_context_precedence_and_workspace_isolation(manager: WorkManager) -> None:
    installation = manager.initialize_storage().defaults
    other = manager.create_workspace(
        {"name": "Operations"}, {"actor_id": installation.system_actor_id}
    )
    other_defaults = manager.get_workspace_defaults(other.id)
    assert other_defaults.work_type_id != installation.work_type_id
    assert other_defaults.status_id != installation.status_id
    assert other.created_by != installation.system_actor_id
    assert manager.list_activity(other.id).items[0].actor_id == other.created_by
    selected_type = next(t for t in manager.list_work_types(other.id) if t.key == "bug")
    item = manager.create_work_item(
        {"title": "Isolated", "type_id": selected_type.id},
        {
            "actor_id": other.created_by,
            "reason": "Reported by QA",
            "correlation_id": "run-12",
        },
    )
    assert item.workspace_id == other.id and item.created_by == other.created_by
    assert item.type_id == selected_type.id
    assert item.status_id == other_defaults.status_id
    assert manager.list_work_items(installation.workspace_id).items == []
    assert manager.list_work_items(other.id).items == [item]
    event = manager.list_activity(
        other.id, {"target_kind": "work_item", "target_id": item.id}
    ).items[0]
    assert event.actor_id == item.created_by and event.correlation_id == "run-12"
    assert export_activity(event).get("reason") == "Reported by QA"
    with expect_error(ErrorCode.RESOURCE_NOT_FOUND):
        manager.get_work_item(installation.workspace_id, item.id)
    with expect_error(ErrorCode.RESOURCE_NOT_FOUND):
        manager.update_work_item(
            installation.workspace_id, item.id, {"title": "Wrong"}, 1
        )
    with expect_error(ErrorCode.WORKSPACE_NOT_FOUND):
        manager.get_workspace(uuid4())
    with expect_error(ErrorCode.WORKSPACE_MISMATCH):
        manager.create_work_item(
            {"title": "Wrong scope", "workspace_id": other.id},
            {"workspace_id": installation.workspace_id},
        )
    with expect_error(ErrorCode.INVALID_REFERENCE):
        manager.create_work_item(
            {"title": "Wrong type", "type_id": installation.work_type_id},
            {"workspace_id": other.id},
        )
    with expect_error(ErrorCode.INVALID_REFERENCE):
        manager.create_work_item(
            {"title": "Wrong workspace actor"},
            {"workspace_id": other.id, "actor_id": installation.system_actor_id},
        )
    with expect_error(ErrorCode.INVALID_REFERENCE):
        manager.create_work_item(
            {
                "title": "Wrong item source",
                "provenance": {"origin": "derived", "source_work_item_id": item.id},
            }
        )
    with expect_error(ErrorCode.INVALID_REFERENCE):
        manager.create_work_item(
            {
                "title": "Wrong actor source",
                "provenance": {
                    "origin": "requested",
                    "source_actor_id": other.created_by,
                },
            }
        )
    follow_up = manager.create_work_item(
        {
            "title": "Valid source",
            "provenance": {
                "origin": "discovered",
                "source_work_item_id": item.id,
                "source_actor_id": other.created_by,
                "original_content": "  original text  ",
                "references": [
                    {"uri": "repo:path", "kind": "repository", "anchor": "notes"}
                ],
            },
        },
        {"workspace_id": other.id},
    )
    loaded = manager.get_work_item(other.id, follow_up.id)
    assert loaded.provenance == follow_up.provenance
    assert loaded.provenance.source_work_item_id == item.id
    assert loaded.provenance.references[0].uri == "repo:path"
    assert loaded.provenance.original_content == "  original text  "


def test_partial_updates_revisions_and_activity(manager: WorkManager) -> None:
    workspace = manager.create_workspace(
        {"name": "Engineering", "description": "Team", "metadata": {"owner": "a"}}
    )
    updated = manager.update_workspace(
        workspace.id, {"name": " Product ", "metadata": {}}, 1
    )
    assert updated.id == workspace.id and updated.created_at == workspace.created_at
    assert updated.name.value == "Product" and updated.description == "Team"
    assert updated.metadata == {} and updated.version == 2
    assert manager.update_workspace(updated.id, {"name": "Product"}, 2) == updated
    with expect_error(ErrorCode.VERSION_CONFLICT):
        manager.update_workspace(updated.id, {"description": "stale"}, 1)

    item = manager.create_work_item(
        {"title": "Original", "description": "Keep me", "workspace_id": updated.id}
    )
    meta: Metadata = {
        "labels": ["eng", {"nested": [1, False, None, 1.25]}],
        "version": 500,
    }
    after = manager.update_work_item(updated.id, item.id, {"metadata": meta}, 1)
    assert after.definition_revision == 1 and after.version == 2
    assert manager.get_work_item(updated.id, item.id).metadata == meta
    assert manager.get_work_item(updated.id, item.id).version == 2
    assert manager.update_work_item(updated.id, item.id, {"metadata": meta}, 2) == after
    changed = manager.update_work_item(
        updated.id,
        item.id,
        {
            "title": "Changed",
            "intent": "clarify",
            "expected_outcome": "document",
            "metadata": {},
        },
        2,
    )
    assert changed.definition_revision == 2 and changed.version == 3
    assert (
        changed.metadata == {}
        and changed.id == item.id
        and changed.description == "Keep me"
    )
    assert changed.status_id == item.status_id and changed.type_id == item.type_id
    cleared = manager.update_work_item(
        updated.id, item.id, {"intent": None, "expected_outcome": None}, 3
    )
    assert (
        cleared.intent is cleared.expected_outcome is None
        and cleared.definition_revision == 3
    )
    assert cleared.updated_at >= changed.updated_at
    page = manager.list_activity(
        updated.id, {"target_kind": "work_item", "target_id": item.id, "limit": 3}
    )
    assert page.total == 4 and page.has_more
    assert page.items[0].changes["intent"] == {"before": "clarify", "after": None}
    assert page.items[1].changes["title"] == {"before": "Original", "after": "Changed"}
    assert page.items[2].event_type is ActivityType.WORK_ITEM_UPDATED
    assert all(event.actor_id == item.created_by for event in page.items)
    assert (
        manager.list_activity(
            updated.id, {"target_kind": "workspace", "target_id": updated.id}
        ).total
        == 2
    )


def test_archive_delete_restore_work_item_and_workspace(manager: WorkManager) -> None:
    workspace = manager.create_workspace({"name": "Archive"})
    item = manager.create_work_item({"title": "Keep", "workspace_id": workspace.id})
    archived = manager.archive_work_item(workspace.id, item.id, 1)
    assert archived.archived_at is not None and archived.deleted_at is None
    assert (
        archived.version == 2
        and manager.archive_work_item(workspace.id, item.id, 2) == archived
    )
    assert manager.list_work_items(workspace.id).items == []
    assert manager.list_work_items(workspace.id, {"archive_state": "only"}).items == [
        archived
    ]
    with expect_error(ErrorCode.RESOURCE_NOT_FOUND):
        manager.get_work_item(workspace.id, item.id)
    with expect_error(ErrorCode.RESOURCE_ARCHIVED):
        manager.update_work_item(workspace.id, item.id, {"title": "Blocked"}, 2)
    with expect_error(ErrorCode.VERSION_CONFLICT):
        manager.delete_work_item(workspace.id, item.id, 1)
    deleted = manager.delete_work_item(workspace.id, item.id, 2)
    assert deleted.version == 3 and deleted.deleted_at is not None
    assert manager.delete_work_item(workspace.id, item.id, 3) == deleted
    assert (
        manager.get_work_item(
            workspace.id, item.id, include_archived=True, include_deleted=True
        )
        == deleted
    )
    assert manager.list_work_items(
        workspace.id, {"archive_state": "any", "deletion_state": "only"}
    ).items == [deleted]
    with expect_error(ErrorCode.RESOURCE_DELETED):
        manager.update_work_item(workspace.id, item.id, {"title": "Blocked"}, 3)
    with expect_error(ErrorCode.RESOURCE_NOT_FOUND):
        manager.get_work_item(workspace.id, item.id, include_archived=True)

    arc_workspace = manager.archive_workspace(workspace.id, 1)
    assert (
        arc_workspace.version == 2
        and manager.archive_workspace(workspace.id, 2) == arc_workspace
    )
    with expect_error(ErrorCode.WORKSPACE_NOT_FOUND):
        manager.get_workspace(workspace.id)
    assert manager.get_workspace(workspace.id, include_archived=True) == arc_workspace
    assert manager.list_workspaces({"archive_state": "only"}).items == [arc_workspace]
    with expect_error(ErrorCode.WORKSPACE_ARCHIVED):
        manager.update_workspace(workspace.id, {"description": "Blocked"}, 2)
    with expect_error(ErrorCode.WORKSPACE_ARCHIVED):
        manager.restore_work_item(workspace.id, item.id, 3)
    with expect_error(ErrorCode.WORKSPACE_ARCHIVED):
        manager.create_work_item({"title": "Blocked", "workspace_id": workspace.id})
    assert (
        manager.get_work_item(
            workspace.id, item.id, include_archived=True, include_deleted=True
        )
        == deleted
    )
    revived = manager.unarchive_workspace(workspace.id, 2)
    assert (
        revived.version == 3 and manager.unarchive_workspace(workspace.id, 3) == revived
    )
    with expect_error(ErrorCode.VERSION_CONFLICT):
        manager.restore_work_item(workspace.id, item.id, 2)
    restored = manager.restore_work_item(workspace.id, item.id, 3)
    assert restored.id == item.id and restored.title == item.title
    assert (
        restored.created_at == item.created_at
        and restored.archived_at == archived.archived_at
    )
    assert restored.deleted_at is None and restored.version == 4
    assert manager.list_work_items(workspace.id).items == []
    live = manager.unarchive_work_item(workspace.id, item.id, 4)
    assert manager.unarchive_work_item(workspace.id, item.id, 5) == live
    assert manager.restore_work_item(workspace.id, item.id, 5) == live
    assert manager.list_work_items(workspace.id).items == [live]
    assert (
        manager.list_activity(
            workspace.id, {"target_kind": "work_item", "target_id": item.id}
        )
        .items[1]
        .event_type
        is ActivityType.WORK_ITEM_RESTORED
    )
    assert manager.list_activity(workspace.id).total == 8


def test_filter_sort_paginate_and_tie_break(
    manager: WorkManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = datetime(2025, 2, 4, 8, 30, tzinfo=UTC)
    monkeypatch.setattr(
        "work_manager.application.work.resources.utc_now", lambda: fixed
    )
    workspace = manager.create_workspace({"name": "Pagination"})
    kinds = manager.list_work_types(workspace.id)
    bug = next(kind for kind in kinds if kind.key == "bug")
    zed = manager.create_work_item({"title": "Zed", "workspace_id": workspace.id})
    aye = manager.create_work_item(
        {"title": "Aye", "workspace_id": workspace.id, "type_id": bug.id}
    )
    later = fixed + timedelta(minutes=1)
    monkeypatch.setattr(
        "work_manager.application.work.resources.utc_now", lambda: later
    )
    updated = manager.update_work_item(
        workspace.id, zed.id, {"description": "Changed"}, 1
    )
    assert [item.id for item in manager.list_work_items(workspace.id).items] == sorted(
        [aye.id, zed.id]
    )
    page = manager.list_work_items(
        workspace.id, {"sort": "title", "direction": "asc", "limit": 1}
    )
    assert (
        page.items == [aye]
        and page.total == 2
        and page.limit == 1
        and page.offset == 0
        and page.has_more
    )
    second = manager.list_work_items(
        workspace.id, {"sort": "title", "direction": "asc", "limit": 1, "offset": 1}
    )
    assert second.items == [updated] and second.total == 2 and not second.has_more
    empty = manager.list_work_items(workspace.id, {"limit": 1, "offset": 9})
    assert empty.items == [] and empty.total == 2 and not empty.has_more
    assert manager.list_work_items(
        workspace.id,
        {
            "type_id": bug.id,
            "status_id": aye.status_id,
            "title": "Aye",
            "created_from": fixed,
            "created_to": fixed,
        },
    ).items == [aye]
    assert manager.list_work_items(workspace.id, {"title": "aye"}).items == []
    assert manager.list_work_items(
        workspace.id, {"updated_from": later, "updated_to": later}
    ).items == [updated]
    assert (
        manager.list_work_items(workspace.id, {"sort": "updated_at"}).items[0]
        == updated
    )
    assert (
        manager.list_workspaces({"sort": "name", "direction": "asc"}).items[-1]
        == workspace
    )
    assert manager.list_workspaces({"limit": 200}).limit == 200
    with expect_error(ErrorCode.VALIDATION_ERROR):
        manager.list_work_items(
            workspace.id, {"created_from": later, "created_to": fixed}
        )


def test_invalid_input_is_structured_and_changes_nothing(manager: WorkManager) -> None:
    workspace = manager.create_workspace({"name": "Validation"})
    item = manager.create_work_item({"title": "Keep", "workspace_id": workspace.id})
    for payload in (
        {"name": " \t"},
        {"name": 1},
        {"name": "Valid", "description": None},
        {"name": "Valid", "extra": True},
    ):
        with expect_error(ErrorCode.VALIDATION_ERROR):
            manager.create_workspace(cast(CreateWorkspace, payload))
    for payload in (
        {"title": " \n"},
        {"title": 1},
        {"title": "valid", "workspace_id": "bad"},
        {"title": "valid", "description": None},
        {"title": "valid", "status_id": str(uuid4())},
        {"title": "valid", "metadata": {"nested": [float("nan")]}},
        {"title": "valid", "metadata": {"nested": {"bad": object()}}},
        {"title": "valid", "metadata": {"nested": ["\ud800"]}},
        {"title": "valid", "metadata": {"bad": (1, 2)}},
        {"title": "valid", "provenance": {"origin": "bad"}},
    ):
        with expect_error(ErrorCode.VALIDATION_ERROR):
            manager.create_work_item(
                cast(CreateWorkItem, payload), {"workspace_id": workspace.id}
            )
    with pytest.raises(WorkManagerError) as error:
        manager.get_work_item(workspace.id, cast(UUID, "invalid"))
    assert error.value.code is ErrorCode.VALIDATION_ERROR
    assert error.value.details is not None and "errors" in error.value.details
    for field in (
        "id",
        "workspace_id",
        "version",
        "created_at",
        "created_by",
        "definition_revision",
        "archived_at",
        "deleted_at",
        "parent_id",
        "status_id",
        "completed_at",
    ):
        with expect_error(ErrorCode.IMMUTABLE_FIELD):
            manager.update_work_item(
                workspace.id, item.id, cast(WorkItemPatch, {field: "bad"}), 1
            )
    with expect_error(ErrorCode.IMMUTABLE_FIELD):
        manager.update_workspace(
            workspace.id, cast(WorkspacePatch, {"created_by": item.created_by}), 1
        )
    with expect_error(ErrorCode.VALIDATION_ERROR):
        manager.update_work_item(
            workspace.id, item.id, cast(WorkItemPatch, {"title": None}), 1
        )
    with expect_error(ErrorCode.VALIDATION_ERROR):
        manager.update_work_item(
            workspace.id, item.id, cast(WorkItemPatch, {"unknown": "bad"}), 1
        )
    with expect_error(ErrorCode.VALIDATION_ERROR):
        manager.update_work_item(workspace.id, item.id, {"title": "Changed"}, True)
    with expect_error(ErrorCode.VALIDATION_ERROR):
        manager.create_work_item(
            {"title": "Test"}, cast(CallerContext, {"actor_id": 17})
        )
    for query in (
        {"limit": 201},
        {"limit": 0},
        {"limit": "2"},
        {"offset": -1},
        {"sort": "name"},
        {"unsupported": True},
        {"created_from": "2025-12-01T01:00:00"},
    ):
        with expect_error(ErrorCode.VALIDATION_ERROR):
            manager.list_work_items(workspace.id, cast(WorkItemQueryInput, query))
    with expect_error(ErrorCode.VALIDATION_ERROR):
        manager.list_workspaces(cast(WorkspaceQueryInput, {"sort": "title"}))
    assert manager.list_work_items(workspace.id).items == [item]
    assert manager.get_workspace(workspace.id) == workspace
    assert manager.list_activity(workspace.id).total == 2


def test_archiving_workspace_leaves_its_active_children_untouched(
    manager: WorkManager,
) -> None:
    workspace = manager.create_workspace({"name": "Parent"})
    children = [
        manager.create_work_item({"title": title, "workspace_id": workspace.id})
        for title in ("Keep active", "Delete later")
    ]
    manager.archive_workspace(workspace.id, workspace.version)
    for item in children:
        with expect_error(ErrorCode.RESOURCE_NOT_FOUND):
            manager.get_work_item(workspace.id, item.id)
        assert (
            manager.get_work_item(workspace.id, item.id, include_archived=True) == item
        )
        with expect_error(ErrorCode.WORKSPACE_ARCHIVED):
            manager.update_work_item(workspace.id, item.id, {"title": "Blocked"}, 1)
        with expect_error(ErrorCode.WORKSPACE_ARCHIVED):
            manager.delete_work_item(workspace.id, item.id, 1)
    manager.unarchive_workspace(workspace.id, 2)
    manager.delete_work_item(workspace.id, children[1].id, 1)
    assert manager.list_work_items(workspace.id).items == [children[0]]
