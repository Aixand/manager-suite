import sqlite3
from pathlib import Path

import pytest

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import export_search_page
from work_manager.core.shared import ResourceKind, ResourceRef


def test_cross_resource_search_order_sync_and_rebuild(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    exact = manager.create_work_item({"title": "Café Moon"})
    descriptive = manager.create_work_item(
        {"title": "Backup task", "description": "Café Moon"}
    )
    record = manager.create_knowledge_record(
        {"kind": "note", "title": "Moon checklist", "content": "Café Moon"}
    )
    first = manager.search_resources(
        scope,
        '"cafe moon"',
        ["work_item", "knowledge_record", "work_item"],
        page_size=1,
    )
    assert first.items[0].target == ResourceRef(ResourceKind.WORK_ITEM, exact.id)
    assert first.next_cursor is not None
    rest = manager.search_resources(
        scope,
        '"cafe moon"',
        ["knowledge_record", "work_item"],
        cursor=first.next_cursor,
    )
    assert {hit.target.id for hit in rest.items} == {record.id, descriptive.id}
    assert first.items[0].score > max(hit.score for hit in rest.items)
    assert first.total == rest.total == 3
    filtered = manager.search_resources(
        scope,
        "moon",
        ["work_item"],
        {
            "work_item": {
                "grammar_version": 1,
                "family": "work_item",
                "where": {"field": "id", "op": "eq", "value": str(descriptive.id)},
            }
        },
        include_excerpt=True,
    )
    assert export_search_page(filtered)["items"][0]["excerpt"] == "Café Moon"
    with pytest.raises(WorkManagerError) as bad_search:
        manager.search_work_items(scope, '"unclosed phrase')
    assert bad_search.value.code is ErrorCode.INVALID_SEARCH_REQUEST
    with pytest.raises(WorkManagerError) as unsupported:
        manager.search_resources(scope, "moon", ["assignment"])
    assert unsupported.value.code is ErrorCode.UNSUPPORTED_SEARCH_FAMILY

    revised = manager.update_work_item(
        scope, exact.id, {"title": "Solar panels"}, exact.version
    )
    assert manager.search_work_items(scope, "cafe").total == 1
    assert (
        manager.search_work_items(scope, "solar").items[0].resource_version
        == revised.version
    )
    assert manager.check_search_index_integrity(scope).valid
    history = manager.get_workspace_history_summary(scope)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "DELETE FROM discovery_fts WHERE identity = ?", (exact.id.hex,)
        )
    assert manager.check_search_index_integrity(scope).missing == 1
    assert manager.search_work_items(scope, "solar").total == 0
    assert manager.rebuild_search_index(scope).valid
    assert manager.get_workspace_history_summary(scope) == history
    assert manager.get_work_item(scope, exact.id) == revised
    with open_work_manager(database) as reopened:
        assert (
            reopened.search_resources(
                scope, "moon", ["work_item", "knowledge_record"]
            ).total
            == 2
        )
        assert reopened.search_work_items(scope, "solar").total == 1


def test_search_and_historical_visibility(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Hidden nebula"})
    other = manager.create_workspace({"name": "Separate"})
    manager.create_work_item({"title": "Hidden nebula", "workspace_id": other.id})
    archived = manager.archive_work_item(scope, item.id, item.version)
    assert manager.search_work_items(scope, "nebula").total == 0
    assert (
        manager.search_resources(
            scope, "nebula", ["work_item"], visibility="include_archived"
        ).total
        == 1
    )
    deleted = manager.delete_work_item(scope, archived.id, archived.version)
    assert (
        manager.search_resources(
            scope, "nebula", ["work_item"], visibility="include_archived"
        ).total
        == 0
    )
    result = manager.search_resources(
        scope, "nebula", ["work_item"], visibility="historical"
    )
    assert result.total == 1 and result.items[0].target.id == deleted.id
    assert manager.search_work_items(other.id, "nebula").total == 1
    for method in (manager.query_activity, manager.query_revisions):
        assert all(
            row.document.get("target") != {"kind": "work_item", "id": str(item.id)}
            for row in method(scope).items
        )
    with pytest.raises(WorkManagerError) as failure:
        manager.search_resources(scope, "nebula", ["revision"])
    assert failure.value.code is ErrorCode.UNSUPPORTED_HISTORICAL_QUERY
    historical = manager.search_resources(
        scope,
        "nebula",
        ["revision"],
        visibility="historical",
        historical=True,
    )
    assert historical.total > 0
    assert all(hit.target.kind is ResourceKind.REVISION for hit in historical.items)


def test_index_and_read_generation_roll_back_together(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first = manager.create_work_item({"title": "Consistent original"})
    manager.create_work_item({"title": "Consistent second"})
    page = manager.search_work_items(scope, "consistent", page_size=1)
    cursor = page.next_cursor
    assert cursor is not None
    with sqlite3.connect(database) as connection:
        connection.execute("""
            CREATE TRIGGER fail_discovery_fixture BEFORE INSERT ON history_revisions
            WHEN json_extract(NEW.snapshot, '$.title') = 'Rolled back'
            BEGIN SELECT RAISE(ABORT, 'reject fixture change'); END
        """)
    with pytest.raises(WorkManagerError):
        manager.update_work_item(
            scope, first.id, {"title": "Rolled back"}, first.version
        )
    assert manager.search_work_items(scope, "rolled").total == 0
    assert manager.search_work_items(scope, "consistent", cursor=cursor).total == 2
    assert manager.check_search_index_integrity(scope).valid
