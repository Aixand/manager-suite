from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from sqlite3 import Connection as SQLiteConnection
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.config import database_url
from work_manager.core.shared import ActivityType, ResourceKind, ResourceRef
from work_manager.core.work import Origin, StatusCategory
from work_manager.persistence.database import SqlAlchemyStorage, create_database_engine


def _migrations() -> Config:
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    return config


def test_sqlite_foreign_keys_and_append_only_activity(
    database: Path, manager: WorkManager
) -> None:
    default = manager.initialize_storage().defaults
    other = manager.create_workspace({"name": "Other"})
    other_defaults = manager.get_workspace_defaults(other.id)
    item = manager.create_work_item({"title": "Keep"})
    engine = create_database_engine(database_url(database))
    try:
        with engine.connect() as first, engine.connect() as second:
            assert first.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert second.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert first.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        for column, foreign_id in (
            ("type_id", other_defaults.work_type_id),
            ("status_id", other_defaults.status_id),
            ("created_by", other_defaults.system_actor_id),
            ("source_actor_id", other_defaults.system_actor_id),
        ):
            with (
                pytest.raises(IntegrityError, match="FOREIGN KEY"),
                engine.begin() as connection,
            ):
                connection.exec_driver_sql(
                    f"UPDATE work_items SET {column} = ? WHERE id = ?",
                    (foreign_id.hex, item.id.hex),
                )
        for sql in (
            "UPDATE activity_events SET reason = 'changed'",
            "DELETE FROM activity_events",
        ):
            with (
                pytest.raises(IntegrityError, match="append-only"),
                engine.begin() as connection,
            ):
                connection.exec_driver_sql(sql)
    finally:
        engine.dispose()
    assert manager.get_work_item(default.workspace_id, item.id) == item
    assert manager.list_activity(default.workspace_id).total == 2


def test_migration_preserves_prototype_rows(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    command.upgrade(_migrations(), "0001")
    engine = create_database_engine(url)
    workspace_id, item_id, knowledge_id = uuid4(), uuid4(), uuid4()
    timestamp = "2025-06-23 01:02:03.000000"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO workspaces (id, name, created_at) VALUES (?, ?, ?)",
                (workspace_id.hex, "Prototype", timestamp),
            )
            connection.exec_driver_sql(
                """INSERT INTO work_items (
                    id, workspace_id, title, kind, status, intent, created_at
                ) VALUES (?, ?, 'Original', 'BUG', 'IN_PROGRESS', 'Keep intent', ?)""",
                (item_id.hex, workspace_id.hex, timestamp),
            )
            connection.exec_driver_sql(
                """INSERT INTO knowledge_records (
                    id, workspace_id, work_item_id, kind, title, body, created_at
                ) VALUES (?, ?, ?, 'NOTE', 'Original note', 'Body', ?)""",
                (knowledge_id.hex, workspace_id.hex, item_id.hex, timestamp),
            )
        command.upgrade(_migrations(), "0011")
        with engine.connect() as connection:
            prior_revisions = (
                connection.exec_driver_sql(
                    "SELECT id FROM history_revisions "
                    "WHERE target_id = ? ORDER BY sequence",
                    (item_id.hex,),
                )
                .scalars()
                .all()
            )
        assert prior_revisions
        with open_work_manager(database) as manager:
            initialized = manager.initialize_storage()
            assert (
                initialized.created
                and initialized.defaults.workspace_id != workspace_id
            )
            original = manager.get_work_item(workspace_id, item_id)
            assert (
                original.title.value == "Original" and original.intent == "Keep intent"
            )
            assert original.created_at.isoformat() == "2025-06-23T01:02:03+00:00"
            assert original.provenance.origin is Origin.IMPORTED
            assert original.version == original.definition_revision == 1
            actor = manager.get_workspace_defaults(workspace_id).system_actor_id
            assert manager.get_workspace(workspace_id).created_by == actor
            assert original.created_by == actor
            assert original.type_id == next(
                t.id for t in manager.list_work_types(workspace_id) if t.key == "bug"
            )
            statuses = {
                status.id: status.category
                for status in manager.list_status_definitions(workspace_id)
            }
            assert statuses[original.status_id] is StatusCategory.ACTIVE
            assert manager.list_activity(workspace_id).total == 0
            assert not manager.initialize_storage().created
            assert manager.get_work_item(workspace_id, item_id) == original
            assert manager.check_search_index_integrity(workspace_id).valid
            assert (
                manager.search_work_items(workspace_id, "original").items[0].target.id
                == item_id
            )
            assert (
                manager.search_knowledge_records(workspace_id, "original")
                .items[0]
                .target.id
                == knowledge_id
            )
            historical = manager.query_historical_context(
                workspace_id,
                ResourceRef(ResourceKind.WORK_ITEM, item_id),
                {"resource_version": 1},
            )
            assert historical.state is not None and historical.coverage_missing
            assert historical.state.revision.id.hex in prior_revisions
            context = manager.get_work_context(
                workspace_id,
                item_id,
                {
                    "profile": "historical",
                    "historical_anchor": {"resource_version": 1},
                },
            )
            assert context.manifest.history_coverage_complete is False
            assert any(
                note.code == "history_coverage_incomplete"
                for note in context.diagnostics
            )
        with engine.connect() as connection:
            assert (
                connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
                == "0015"
            )
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM event_outbox WHERE workspace_id = ?",
                    (workspace_id.hex,),
                ).scalar_one()
                == 0
            )
            assert (
                connection.exec_driver_sql(
                    "SELECT body FROM knowledge_records WHERE id = ?",
                    (knowledge_id.hex,),
                ).scalar_one()
                == "Body"
            )
        command.check(_migrations())
    finally:
        engine.dispose()


def test_mutations_roll_back_if_activity_recording_fails(
    database: Path, manager: WorkManager
) -> None:
    default = manager.initialize_storage().defaults
    existing = manager.create_work_item({"title": "Original"})
    baseline = manager.list_activity(default.workspace_id).total
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TRIGGER fail_activity BEFORE INSERT ON activity_events "
                "BEGIN SELECT RAISE(ABORT, 'simulated activity failure'); END"
            )
        with pytest.raises(WorkManagerError) as update:
            manager.update_work_item(
                default.workspace_id, existing.id, {"title": "Rolled back"}, 1
            )
        assert update.value.code is ErrorCode.PERSISTENCE_ERROR
        assert "simulated" not in update.value.message
        assert isinstance(update.value.__cause__, IntegrityError)
        with pytest.raises(WorkManagerError) as create:
            manager.create_work_item({"title": "New"}, idempotency_key="atomic-item")
        assert create.value.code is ErrorCode.PERSISTENCE_ERROR
        with pytest.raises(WorkManagerError) as workspace:
            manager.create_workspace(
                {"name": "New"}, idempotency_key="atomic-workspace"
            )
        assert workspace.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.get_work_item(default.workspace_id, existing.id) == existing
        assert manager.list_activity(default.workspace_id).total == baseline
        assert manager.list_work_items(default.workspace_id).total == 1
        assert manager.list_workspaces().total == 1
        with engine.begin() as connection:
            for table, expected in (
                ("work_items", 1),
                ("workspaces", 1),
                ("actors", 1),
                ("workspace_defaults", 1),
                ("creation_keys", 0),
            ):
                assert (
                    connection.exec_driver_sql(
                        f"SELECT count(*) FROM {table}"
                    ).scalar_one()
                    == expected
                )
            connection.exec_driver_sql("DROP TRIGGER fail_activity")
        created_workspace = manager.create_workspace(
            {"name": "New"}, idempotency_key="atomic-workspace"
        )
        created_item = manager.create_work_item(
            {"title": "New"}, idempotency_key="atomic-item"
        )
        assert created_workspace.version == created_item.version == 1
        assert manager.list_activity(default.workspace_id).total == baseline + 1
    finally:
        engine.dispose()


def test_busy_database_returns_retryable_error(
    database: Path, manager: WorkManager
) -> None:
    url = database_url(database)
    contended = create_database_engine(url)
    blocker = create_database_engine(url)

    def short_timeout(connection: SQLiteConnection, _: object) -> None:
        connection.execute("PRAGMA busy_timeout = 10").close()

    event.listen(contended, "connect", short_timeout)
    try:
        with (
            blocker.connect().execution_options(work_manager_write=True) as connection,
            connection.begin(),
        ):
            with pytest.raises(WorkManagerError) as exc:
                WorkManager(SqlAlchemyStorage(contended)).create_work_item(
                    {"title": "Busy"}
                )
            assert exc.value.code is ErrorCode.PERSISTENCE_ERROR
            assert exc.value.details == {"retryable": True}
        workspace_id = manager.initialize_storage().defaults.workspace_id
        assert manager.list_work_items(workspace_id).total == 0
        assert (
            manager.create_work_item({"title": "Recovered"}).workspace_id
            == workspace_id
        )
    finally:
        contended.dispose()
        blocker.dispose()


def test_concurrent_version_checks_use_real_transactions(
    database: Path, manager: WorkManager
) -> None:
    item = manager.create_work_item({"title": "Before"})
    start = Barrier(2, timeout=10)

    def update(title: str) -> tuple[str, int | ErrorCode]:
        with open_work_manager(database) as service:
            start.wait()
            try:
                result = service.update_work_item(
                    item.workspace_id, item.id, {"title": title}, 1
                )
            except WorkManagerError as exc:
                return title, exc.code
            return title, result.version

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(pool.map(update, ["First", "Second"]))
    assert sorted(str(result) for result in results.values()) == [
        "2",
        "VERSION_CONFLICT",
    ]
    committed = manager.get_work_item(item.workspace_id, item.id)
    assert committed.version == committed.definition_revision == 2
    assert results[committed.title.value] == 2
    events = manager.list_activity(
        item.workspace_id, {"target_kind": "work_item", "target_id": item.id}
    )
    assert [event.event_type for event in events.items] == [
        ActivityType.WORK_ITEM_UPDATED,
        ActivityType.WORK_ITEM_CREATED,
    ]


def test_creation_replay_conflicts_and_scope(
    manager: WorkManager, database: Path
) -> None:
    first = manager.create_workspace({"name": "  Test "}, idempotency_key="one")
    assert (
        manager.create_workspace(
            {"name": "Test", "metadata": {}, "description": ""}, idempotency_key="one"
        )
        == first
    )
    with pytest.raises(WorkManagerError) as workspace_conflict:
        manager.create_workspace({"name": "Changed"}, idempotency_key="one")
    assert workspace_conflict.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    other = manager.create_workspace(
        {"name": "Other"}, {"actor_id": first.created_by}, idempotency_key="one"
    )
    original = manager.create_work_item(
        {
            "title": "  task ",
            "workspace_id": first.id,
            "metadata": {"a": 1, "b": False},
        },
        idempotency_key="one",
    )
    with open_work_manager(database) as reopened:
        duplicate = reopened.create_work_item(
            {
                "title": "task",
                "metadata": {"b": False, "a": 1},
                "description": "",
                "type_id": original.type_id,
                "provenance": {"origin": "manual"},
            },
            {"workspace_id": first.id},
            idempotency_key="one",
        )
    assert duplicate == original
    with pytest.raises(WorkManagerError) as item_conflict:
        manager.create_work_item(
            {"title": "new", "workspace_id": first.id}, idempotency_key="one"
        )
    assert item_conflict.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    same_key = manager.create_work_item(
        {"title": "task", "workspace_id": other.id}, idempotency_key="one"
    )
    assert same_key.id != original.id
    deleted = manager.delete_work_item(first.id, original.id, 1)
    assert (
        manager.create_work_item(
            {
                "title": "task",
                "workspace_id": first.id,
                "metadata": {"a": 1, "b": False},
            },
            idempotency_key="one",
        )
        == deleted
    )
    assert (
        manager.list_activity(
            first.id, {"target_kind": "work_item", "target_id": original.id}
        ).total
        == 2
    )


def test_concurrent_requests_deduplicate_both_resource_types(
    database: Path, manager: WorkManager
) -> None:
    start_workspace, start_item = Barrier(2, timeout=10), Barrier(2, timeout=10)

    def retry(_: int) -> tuple[str, str]:
        with open_work_manager(database) as service:
            start_workspace.wait()
            workspace = service.create_workspace(
                {"name": "Concurrent"}, idempotency_key="ws-retry"
            )
            start_item.wait()
            item = service.create_work_item(
                {"title": "Concurrent", "workspace_id": workspace.id},
                idempotency_key="item-retry",
            )
            return str(workspace.id), str(item.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(retry, [1, 2])
    assert first == second
    workspace = next(
        row for row in manager.list_workspaces().items if str(row.id) == first[0]
    )
    assert manager.list_workspaces().total == 2
    assert manager.list_work_items(workspace.id).total == 1
    assert manager.list_activity(workspace.id).total == 2


def test_concurrent_initialization_creates_one_default_per_database(
    database: Path,
) -> None:
    start = Barrier(3, timeout=10)
    another_database = database.with_stem("second-installation")

    def initialize(path: Path) -> tuple[str, bool]:
        with open_work_manager(path) as service:
            start.wait()
            result = service.initialize_storage()
            return str(result.defaults.workspace_id), result.created

    with ThreadPoolExecutor(max_workers=3) as pool:
        first, retry, separate = pool.map(
            initialize, [database, database, another_database]
        )
    assert first[0] == retry[0] != separate[0]
    assert sum((first[1], retry[1])) == 1
    assert separate[1]
    for path in (database, another_database):
        with open_work_manager(path) as service:
            workspace = service.list_workspaces().items[0]
            assert service.list_workspaces().total == 1
            assert service.list_activity(workspace.id).total == 1


def test_failed_initialization_rolls_back_schema_and_defaults(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import inspect

    from work_manager.core.shared import ActivityEvent
    from work_manager.persistence.repository import SqlAlchemyWorkRepository

    def fail_activity(_: SqlAlchemyWorkRepository, event: ActivityEvent) -> None:
        assert event.event_type is ActivityType.WORKSPACE_CREATED
        raise IntegrityError(None, None, RuntimeError("simulated failure"))

    with open_work_manager(database) as service:
        with monkeypatch.context() as scoped:
            scoped.setattr(SqlAlchemyWorkRepository, "add_activity", fail_activity)
            with pytest.raises(WorkManagerError) as exc:
                service.initialize_storage()
            assert exc.value.code is ErrorCode.PERSISTENCE_ERROR
        engine = create_database_engine(database_url(database))
        try:
            assert inspect(engine).get_table_names() == []
        finally:
            engine.dispose()
        assert service.initialize_storage().created
        assert service.list_workspaces().total == 1
