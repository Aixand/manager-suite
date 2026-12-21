from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import CallerContext, HistoryIssueCode, RevisionKind
from work_manager.config import database_url
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.persistence.database import create_database_engine


def test_concurrent_history_writes_have_one_winner(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Original"})
    target = ResourceRef(ResourceKind.WORK_ITEM, item.id)
    barrier = Barrier(2)

    def mutate(title: str) -> str | ErrorCode:
        with open_work_manager(database) as worker:
            barrier.wait(timeout=10)
            try:
                value = worker.update_work_item(
                    scope, item.id, {"title": title}, item.version
                )
            except WorkManagerError as exc:
                return exc.code
            return value.title.value

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(mutate, ["First", "Second"]))
    assert results.count(ErrorCode.VERSION_CONFLICT) == 1
    winner = manager.get_work_item(scope, item.id)
    assert winner.title.value in results and winner.version == 2
    snapshots = manager.list_resource_revisions(
        scope, target, {"revision_kind": "resource_state", "direction": "asc"}
    )
    assert [row.revision_number for row in snapshots.items] == [1, 2]
    assert len({row.id for row in snapshots.items}) == 2
    assert snapshots.items[1].snapshot["title"] == winner.title.value
    assert manager.list_resource_activity(scope, target).total == 2
    assert manager.check_history_integrity(scope).valid


def test_batch_history_correlation_replay_and_atomic_rollback(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    operator = manager.create_actor(
        {"key": "operator", "name": "Operator", "kind": "human"}
    )
    actor_context: CallerContext = {
        "workspace_id": scope,
        "actor_id": operator.id,
        "correlation_id": "same-review",
    }
    result = manager.bulk_capture(
        [{"content": "Captured one"}, {"content": "Captured two"}],
        actor_context,
        idempotency_key="history-batch",
    )
    assert (
        manager.bulk_capture(
            [{"content": "Captured one"}, {"content": "Captured two"}],
            actor_context,
            idempotency_key="history-batch",
        )
        == result
    )
    events = manager.get_correlated_activity(scope, "same-review")
    assert (
        events.total == 2
        and events.items[0].operation_id == events.items[1].operation_id
    )
    identifier = events.items[0].operation_id
    assert isinstance(identifier, UUID)
    grouped = manager.list_operation_events(scope, identifier)
    assert [event.operation_index for event in grouped.items] == [1, 2]
    assert all(event.actor_id == operator.id for event in grouped.items)
    draft = manager.create_work_item({"title": "Another"}, actor_context)
    assert manager.get_change_correlation_context(
        scope, "same-review"
    ).operation_ids != (identifier,)
    before = manager.get_workspace_history_summary(scope)
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TRIGGER test_reject_history BEFORE INSERT ON history_revisions
                WHEN json_extract(NEW.snapshot, '$.title') = 'Abort second'
                BEGIN SELECT RAISE(ABORT, 'test history failure'); END
            """)
        with pytest.raises(WorkManagerError):
            manager.bulk_capture(
                [{"content": "Transient first"}, {"content": "Abort second"}],
                actor_context,
                idempotency_key="failed-batch",
            )
        assert manager.get_workspace_history_summary(scope) == before
        assert all(
            value.title.value != "Transient first"
            for value in manager.list_work_items(scope).items
        )
        assert manager.check_history_integrity(scope).valid
        archived = manager.archive_work_item(scope, draft.id, draft.version)
        deleted = manager.delete_work_item(scope, draft.id, archived.version)
        ref = ResourceRef(ResourceKind.WORK_ITEM, draft.id)
        assert (
            manager.get_resource_at_version(scope, ref, 1).revision.snapshot["title"]
            == "Another"
        )
        assert (
            manager.get_latest_resource_revision(scope, ref).resource_version
            == deleted.version
        )
        foreign = manager.create_workspace({"name": "Secondary space"})
        with pytest.raises(WorkManagerError) as access:
            manager.get_resource_at_version(foreign.id, ref, 1)
        assert access.value.code is ErrorCode.RESOURCE_NOT_FOUND
        assert manager.list_operation_events(foreign.id, identifier).total == 0
    finally:
        engine.dispose()


def test_immutable_history_integrity_and_reopening(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Original state"})
    ref = ResourceRef(ResourceKind.WORK_ITEM, item.id)
    original = manager.get_latest_resource_revision(scope, ref)
    effort = manager.set_actual_effort(scope, item.id, 100, item.version)
    corrected = manager.correct_actual_effort(
        scope, item.id, 90, effort.version, reason="Deduplicate time entry"
    )
    corrections = manager.list_historical_corrections(scope)
    assert (
        corrections.total == 1
        and corrections.items[0].reason == "Deduplicate time entry"
    )
    assert (
        manager.get_resource_at_version(scope, ref, effort.version).revision.snapshot[
            "planning"
        ]
        != (
            manager.get_resource_at_version(
                scope, ref, corrected.version
            ).revision.snapshot["planning"]
        )
    )
    with open_work_manager(database) as reopened:
        assert reopened.get_revision(scope, original.id) == original
        assert reopened.list_historical_corrections(scope).items == corrections.items
        assert reopened.get_history_storage_summary(scope).inline_snapshot_bytes > 0
    engine = create_database_engine(database_url(database))
    try:
        for statement in (
            "UPDATE history_revisions SET snapshot_schema_version = 7 WHERE id = ?",
            "DELETE FROM history_revisions WHERE id = ?",
        ):
            with (
                pytest.raises(IntegrityError) as rejected,
                engine.begin() as connection,
            ):
                connection.exec_driver_sql(statement, (original.id.hex,))
            assert "append-only" in str(rejected.value)
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE work_items SET title = 'Divergent state' WHERE id = ?",
                (item.id.hex,),
            )
        audit = manager.check_history_integrity(scope)
        assert not audit.valid
        assert any(
            issue.code is HistoryIssueCode.CURRENT_STATE_MISMATCH
            for issue in audit.issues
        )
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER history_revisions_no_update")
            connection.exec_driver_sql(
                "UPDATE history_revisions SET snapshot_schema_version = 99 "
                "WHERE id = ?",
                (original.id.hex,),
            )
        audit = manager.check_history_integrity(scope)
        assert any(
            issue.code is HistoryIssueCode.UNSUPPORTED_SNAPSHOT_SCHEMA
            for issue in audit.issues
        )
        with pytest.raises(WorkManagerError) as unsupported:
            manager.get_revision(scope, original.id)
        assert unsupported.value.code is ErrorCode.SNAPSHOT_SCHEMA_UNSUPPORTED
        assert (
            manager.get_latest_resource_revision(
                scope, ref, RevisionKind.RESOURCE_STATE
            ).snapshot["title"]
            == "Original state"
        )
    finally:
        engine.dispose()
