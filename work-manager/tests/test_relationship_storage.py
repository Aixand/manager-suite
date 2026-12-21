from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import AddDependency, BlockerReason, RelationshipKind
from work_manager.config import database_url
from work_manager.core.shared import ActivityType
from work_manager.persistence.database import create_database_engine


def _legacy_database(
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Config, UUID, tuple[UUID, UUID, UUID], UUID]:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    command.upgrade(config, "0001")
    scope = uuid4()
    items = (uuid4(), uuid4(), uuid4())
    timestamp = "2025-08-01 10:00:00.000000"
    engine = create_database_engine(url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO workspaces VALUES (?, 'Existing', ?)",
                (scope.hex, timestamp),
            )
            connection.exec_driver_sql(
                """INSERT INTO work_items
                (id, workspace_id, title, kind, status, created_at)
                VALUES (?, ?, ?, 'TASK', 'OPEN', ?)""",
                [
                    (value.hex, scope.hex, str(index), timestamp)
                    for index, value in enumerate(items)
                ],
            )
        command.upgrade(config, "0005")
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO installation VALUES (1, ?)", (scope.hex,)
            )
            actor = UUID(
                connection.exec_driver_sql(
                    "SELECT system_actor_id FROM workspace_defaults "
                    "WHERE workspace_id = ?",
                    (scope.hex,),
                ).scalar_one()
            )
        return config, scope, items, actor
    finally:
        engine.dispose()


def test_upgrade_preserves_active_and_removed_intake_relationships_and_activity(
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, scope, (first, second, third), actor = _legacy_database(database, monkeypatch)
    url = database_url(database)
    engine = create_database_engine(url)
    timestamp = "2025-08-01 10:00:00.000000"
    duplicate, supersession, activity = uuid4(), uuid4(), uuid4()
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                """INSERT INTO intake_relationships
                (id, workspace_id, source_id, target_id, kind, created_by, created_at,
                updated_at, version, deleted_at, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        duplicate.hex,
                        scope.hex,
                        first.hex,
                        second.hex,
                        "duplicates",
                        actor.hex,
                        timestamp,
                        timestamp,
                        2,
                        None,
                        "Original duplicate",
                    ),
                    (
                        supersession.hex,
                        scope.hex,
                        third.hex,
                        first.hex,
                        "supersedes",
                        actor.hex,
                        timestamp,
                        timestamp,
                        3,
                        timestamp,
                        "Original replacement",
                    ),
                ],
            )
            connection.exec_driver_sql(
                """INSERT INTO activity_events
                (id, workspace_id, target_kind, target_id, target_work_item_id,
                event_type, actor_id, occurred_at, changes) VALUES
                (?, ?, 'work_item', ?, ?, 'work_item.duplicate_marked', ?, ?, ?)""",
                (
                    activity.hex,
                    scope.hex,
                    first.hex,
                    first.hex,
                    actor.hex,
                    timestamp,
                    '{"relationship_id":{"before":null,"after":"'
                    + str(duplicate)
                    + '"}}',
                ),
            )
        with open_work_manager(database) as manager:
            assert not manager.initialize_storage().created
            active = manager.get_relationship(scope, duplicate)
            removed = manager.get_relationship(
                scope, supersession, include_removed=True
            )
            assert active.version == 2 and active.reason == "Original duplicate"
            assert active.metadata == {} and active.description == ""
            assert removed.version == 3 and removed.deleted_at is not None
            assert (
                removed.kind is RelationshipKind.SUPERSEDES
                and removed.reason == "Original replacement"
            )
            canonical = manager.get_duplicate_target(scope, first)
            assert canonical is not None and canonical.id == second
            assert manager.get_intake_context(scope, first).superseded_by is None
            events = manager.list_activity(scope).items
            assert [event.id for event in events] == [activity]
            assert (
                manager.list_activity(
                    scope, {"target_kind": "relationship", "target_id": duplicate}
                ).items
                == events
            )
            stored = manager.add_dependency(scope, first, third)
            blocker = manager.create_work_blocker(scope, second, {"title": "Not yet"})
        with open_work_manager(database) as manager:
            assert not manager.initialize_storage().created
            assert manager.get_dependency(scope, stored.id) == stored
            assert manager.get_work_blocker(scope, blocker.id) == blocker
            assert manager.get_relationship(scope, duplicate) == active
            assert (
                manager.get_relationship(scope, supersession, include_removed=True)
                == removed
            )
            assert manager.list_activity(scope).total == 3
        with engine.begin() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            assert (
                connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
                == "0015"
            )
        with (
            pytest.raises(IntegrityError, match="append-only"),
            engine.begin() as connection,
        ):
            connection.exec_driver_sql(
                "DELETE FROM activity_events WHERE id = ?", (activity.hex,)
            )
    finally:
        engine.dispose()


def test_upgrade_rejects_corrupt_legacy_cycles_without_changes(
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, scope, (first, second, _), actor = _legacy_database(database, monkeypatch)
    engine = create_database_engine(database_url(database))
    timestamp = "2025-08-01 10:00:00.000000"
    first_id, second_id = uuid4(), uuid4()
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                """INSERT INTO intake_relationships
                (id, workspace_id, source_id, target_id, kind, created_by,
                created_at, updated_at, version)
                VALUES (?, ?, ?, ?, 'duplicates', ?, ?, ?, 1)""",
                [
                    (
                        first_id.hex,
                        scope.hex,
                        first.hex,
                        second.hex,
                        actor.hex,
                        timestamp,
                        timestamp,
                    ),
                    (
                        second_id.hex,
                        scope.hex,
                        second.hex,
                        first.hex,
                        actor.hex,
                        timestamp,
                        timestamp,
                    ),
                ],
            )
        with pytest.raises(
            RuntimeError, match="Repair cyclic duplicates relationships"
        ) as error:
            command.upgrade(config, "head")
        assert first_id.hex in str(error.value) and second_id.hex in str(error.value)
        with engine.begin() as connection:
            assert (
                connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
                == "0005"
            )
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM intake_relationships"
                ).scalar_one()
                == 2
            )
    finally:
        engine.dispose()


def test_concurrent_relationship_writes_serialize_cycle_validation(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first, second, third = [
        manager.create_work_item({"title": title}) for title in ("A", "B", "C")
    ]
    initial = manager.add_dependency(scope, first.id, second.id)
    gate = Barrier(2, timeout=10)

    def link(pair: tuple[UUID, UUID]) -> UUID | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            try:
                return service.add_dependency(scope, *pair).id
            except WorkManagerError as error:
                return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(link, [(second.id, third.id), (third.id, first.id)]))
    assert results.count(ErrorCode.DEPENDENCY_CYCLE) == 1
    assert manager.list_relationships(scope).total == 2
    assert (
        len(
            manager.get_dependency_order(
                scope, [first.id, second.id, third.id]
            ).ordered_work_item_ids
        )
        == 3
    )
    added = [
        event
        for event in manager.list_activity(scope).items
        if event.event_type is ActivityType.DEPENDENCY_ADDED
    ]
    assert len(added) == 2

    gate = Barrier(2, timeout=10)

    def edit(description: str) -> int | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            try:
                return service.update_relationship(
                    scope, initial.id, {"description": description}, initial.version
                ).version
            except WorkManagerError as error:
                return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        edited = list(pool.map(edit, ["First update", "Second update"]))
    assert set(edited) == {2, ErrorCode.VERSION_CONFLICT}
    assert manager.get_dependency(scope, initial.id).version == 2


def test_activity_failures_roll_back_relationships_replacements_and_blockers(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first, second, third = [
        manager.create_work_item({"title": title}) for title in ("A", "B", "C")
    ]
    initial = manager.add_dependency(scope, first.id, second.id)
    blocker = manager.create_work_blocker(scope, first.id, {"title": "Waiting"})
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("""CREATE TRIGGER reject_coordination_activity
                BEFORE INSERT ON activity_events
                WHEN NEW.event_type IN ('work_blocker.resolved', 'dependency.replaced')
                OR (NEW.event_type = 'dependency.added'
                    AND NEW.changes LIKE '%Reject insert%')
                BEGIN SELECT RAISE(ABORT, 'failed coordination activity'); END""")
        baseline = manager.list_activity(scope).total
        batch: list[AddDependency] = [
            {"dependent_id": first.id, "prerequisite_id": third.id},
            {
                "dependent_id": second.id,
                "prerequisite_id": third.id,
                "description": "Reject insert",
            },
        ]
        with pytest.raises(WorkManagerError) as failed:
            manager.bulk_add_dependencies(scope, batch, idempotency_key="rollback")
        assert failed.value.code is ErrorCode.BATCH_OPERATION_FAILED
        assert failed.value.details is not None and failed.value.details["index"] == 1
        assert failed.value.details["error_code"] == ErrorCode.PERSISTENCE_ERROR.value
        for operation in (
            lambda: manager.replace_dependency(
                scope, initial.id, third.id, initial.version
            ),
            lambda: manager.resolve_work_blocker(scope, blocker.id, blocker.version),
        ):
            with pytest.raises(WorkManagerError) as rejected:
                operation()
            assert rejected.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.list_relationships(scope, {"removal_state": "any"}).items == [
            initial
        ]
        assert manager.get_work_blocker(scope, blocker.id) == blocker
        assert manager.list_activity(scope).total == baseline
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER reject_coordination_activity")
        assert (
            len(manager.bulk_add_dependencies(scope, batch, idempotency_key="rollback"))
            == 2
        )
    finally:
        engine.dispose()


def test_database_constraints_and_integrity_diagnostics(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    other = manager.create_workspace({"name": "Other"})
    first, second, third = [
        manager.create_work_item({"title": title}) for title in ("A", "B", "C")
    ]
    foreign = manager.create_work_item({"title": "Foreign", "workspace_id": other.id})
    link = manager.add_dependency(scope, first.id, second.id)
    blocker = manager.create_work_blocker(scope, first.id, {"title": "External"})
    engine = create_database_engine(database_url(database))
    try:
        for sql, parameters in (
            (
                "UPDATE intake_relationships SET target_id = ? WHERE id = ?",
                (foreign.id.hex, link.id.hex),
            ),
            (
                "UPDATE work_blockers SET work_item_id = ? WHERE id = ?",
                (foreign.id.hex, blocker.id.hex),
            ),
            (
                "UPDATE work_blockers SET resolved_by = created_by WHERE id = ?",
                (blocker.id.hex,),
            ),
        ):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.exec_driver_sql(sql, parameters)
        with (
            pytest.raises(IntegrityError, match="UNIQUE"),
            engine.begin() as connection,
        ):
            connection.exec_driver_sql(
                """INSERT INTO intake_relationships
                (id, workspace_id, source_id, target_id, kind, created_by,
                created_at, updated_at, version)
                SELECT ?, workspace_id, source_id, target_id, kind, created_by,
                created_at, updated_at, version
                FROM intake_relationships WHERE id = ?""",
                (uuid4().hex, link.id.hex),
            )
        missing = uuid4()
        with closing(connect(database)) as raw, raw:
            raw.execute("PRAGMA foreign_keys = OFF")
            raw.execute(
                "UPDATE intake_relationships SET target_id = ? WHERE id = ?",
                (missing.hex, link.id.hex),
            )
        detail = manager.get_dependency_readiness(scope, first.id).blockers[0]
        assert detail.reason_code is BlockerReason.PREREQUISITE_MISSING
        assert detail.integrity_error and detail.prerequisite_id == missing
        with pytest.raises(WorkManagerError) as invalid:
            manager.get_dependency_graph(scope, first.id)
        assert invalid.value.code is ErrorCode.DEPENDENCY_GRAPH_CORRUPTED
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE intake_relationships SET target_id = ? WHERE id = ?",
                (second.id.hex, link.id.hex),
            )
            connection.exec_driver_sql(
                """INSERT INTO intake_relationships
                (id, workspace_id, source_id, target_id, kind, created_by,
                created_at, updated_at, version)
                SELECT ?, workspace_id, target_id, source_id, kind, created_by,
                created_at, updated_at, 1
                FROM intake_relationships WHERE id = ?""",
                (uuid4().hex, link.id.hex),
            )
        for api in (
            lambda: manager.get_dependency_graph(scope, first.id, {"max_depth": 0}),
            lambda: manager.get_dependency_order(scope, [first.id]),
            lambda: manager.add_dependency(scope, first.id, third.id),
            lambda: manager.preview_dependency_change(
                scope, {"kind": "delete_prerequisite", "work_item_id": first.id}
            ),
        ):
            with pytest.raises(WorkManagerError) as error:
                api()
            assert error.value.code is ErrorCode.DEPENDENCY_GRAPH_CORRUPTED
    finally:
        engine.dispose()


def test_long_dependency_cycle_is_rejected_beyond_graph_query_limits() -> None:
    with open_work_manager(":memory:", max_batch_size=100) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        items = [manager.create_work_item({"title": str(index)}) for index in range(66)]
        chain: list[AddDependency] = [
            {"dependent_id": source.id, "prerequisite_id": target.id}
            for source, target in zip(items[:-1], items[1:], strict=True)
        ]
        manager.bulk_add_dependencies(scope, chain)
        graph = manager.get_dependency_graph(scope, items[0].id, {"max_depth": 2})
        assert graph.truncated and len(graph.nodes) == 3
        with pytest.raises(WorkManagerError) as cycle:
            manager.add_dependency(scope, items[-1].id, items[0].id)
        assert cycle.value.code is ErrorCode.DEPENDENCY_CYCLE
        assert cycle.value.details is not None and cycle.value.details["cycle"] == [
            str(items[-1].id),
            *(str(item.id) for item in items),
        ]
        assert manager.list_relationships(scope).total == 65
