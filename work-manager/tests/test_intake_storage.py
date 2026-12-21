from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Literal
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application.common import creation_fingerprint
from work_manager.config import database_url
from work_manager.core.shared import ActivityType
from work_manager.core.work import Disposition, Maturity, Origin
from work_manager.persistence.database import create_database_engine


@pytest.mark.parametrize("kind", ["duplicates", "supersedes"])
def test_concurrent_opposing_links_never_form_cycles(
    kind: Literal["duplicates", "supersedes"], manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first = manager.quick_capture({"content": "First"})
    second = manager.quick_capture({"content": "Second"})
    gate = Barrier(2, timeout=10)

    def link(pair: tuple[UUID, UUID]) -> UUID | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            try:
                if kind == "duplicates":
                    return service.mark_duplicate(scope, *pair, 1).id
                return service.supersede_work_item(scope, *pair, 1).id
            except WorkManagerError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(link, [(first.id, second.id), (second.id, first.id)]))
    expected = (
        ErrorCode.DUPLICATE_CYCLE
        if kind == "duplicates"
        else ErrorCode.SUPERSESSION_CYCLE
    )
    assert results.count(expected) == 1
    changed = next(value for value in results if isinstance(value, UUID))
    assert manager.get_work_item(scope, changed).version == 2
    assert manager.count_inbox(scope) == 1
    events = manager.list_activity(scope).items
    assert (
        sum(
            event.event_type
            in {
                ActivityType.WORK_ITEM_DUPLICATE_MARKED,
                ActivityType.WORK_ITEM_SUPERSEDED,
            }
            for event in events
        )
        == 1
    )


def test_concurrent_batch_replay_and_optimistic_triage(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    gate = Barrier(2, timeout=10)

    def capture(_: int) -> tuple[UUID, ...]:
        with open_work_manager(database) as service:
            gate.wait()
            result = service.bulk_capture(
                [{"content": "One"}, {"content": "Two"}], idempotency_key="shared"
            )
            return tuple(item.id for item in result.items)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(capture, [1, 2])
    assert first == second and manager.list_work_items(scope).total == 2
    assert manager.list_activity(scope).total == 3
    gate = Barrier(2, timeout=10)

    def mutate(title: str) -> int | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            try:
                return service.triage_work_item(
                    scope, first[0], {"title": title}, 1
                ).version
            except WorkManagerError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(mutate, ["Updated", "Other title"]))
    assert 2 in results and ErrorCode.VERSION_CONFLICT in results
    item = manager.get_work_item(scope, first[0])
    assert item.definition_revision == 2 and item.provenance.original_content == "One"
    assert (
        manager.list_activity(
            scope, {"target_kind": "work_item", "target_id": item.id}
        ).total
        == 2
    )


def test_rejected_activity_rolls_back_relationships_triage_and_later_batch_entries(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.quick_capture({"content": "Triage"})
    second = manager.quick_capture({"content": "Canonical"})
    collection = manager.create_collection({"name": "Triage list"})
    before = manager.list_activity(scope).total
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("""CREATE TRIGGER fail_intake
                BEFORE INSERT ON activity_events
                WHEN NEW.event_type IN (
                    'work_item.triaged', 'work_item.duplicate_marked'
                )
                OR NEW.changes LIKE '%Blocked by test%'
                BEGIN SELECT RAISE(ABORT, 'failed activity'); END""")
        with pytest.raises(WorkManagerError) as triage:
            manager.triage_work_item(
                scope,
                item.id,
                {"title": "Changed", "add_collections": [collection.id]},
                1,
            )
        assert triage.value.code is ErrorCode.PERSISTENCE_ERROR
        with pytest.raises(WorkManagerError) as link:
            manager.mark_duplicate(scope, item.id, second.id, 1)
        assert link.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.get_work_item(scope, item.id) == item
        assert manager.list_collection_members(scope, collection.id).total == 0
        assert manager.get_duplicate_target(scope, item.id) is None
        with pytest.raises(WorkManagerError) as bulk:
            manager.bulk_capture(
                [{"content": "First"}, {"content": "Blocked by test"}],
                idempotency_key="atomic",
            )
        assert bulk.value.code is ErrorCode.BATCH_OPERATION_FAILED
        assert bulk.value.details is not None and bulk.value.details["index"] == 1
        assert bulk.value.details["error_code"] == "PERSISTENCE_ERROR"
        with pytest.raises(WorkManagerError) as decomposition:
            manager.decompose_work_item(
                scope,
                item.id,
                [{"title": "Child"}, {"title": "Blocked by test"}],
                1,
                idempotency_key="decomp",
            )
        assert decomposition.value.code is ErrorCode.BATCH_OPERATION_FAILED
        assert (
            decomposition.value.details is not None
            and decomposition.value.details["index"] == 1
        )
        assert manager.count_children(scope, item.id) == 0
        assert manager.list_work_items(scope).total == 2
        assert manager.list_activity(scope).total == before
        with engine.begin() as connection:
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM creation_keys"
                ).scalar_one()
                == 0
            )
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM intake_relationships"
                ).scalar_one()
                == 0
            )
            connection.exec_driver_sql("DROP TRIGGER fail_intake")
        recovered = manager.bulk_capture(
            [{"content": "First"}, {"content": "Blocked by test"}],
            idempotency_key="atomic",
        )
        assert len(recovered.items) == 2
        assert (
            len(
                manager.decompose_work_item(
                    scope,
                    item.id,
                    [{"title": "Child"}, {"title": "Blocked by test"}],
                    1,
                    idempotency_key="decomp",
                ).children
            )
            == 2
        )
    finally:
        engine.dispose()


def test_database_scopes_deferral_attribution_and_relationship_endpoints(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    other = manager.create_workspace({"name": "Foreign"})
    remote = manager.create_work_item(
        {"title": "Foreign item", "workspace_id": other.id}
    )
    item = manager.create_work_item({"title": "Local item"})
    deferred = manager.defer_work_item(scope, item.id, 1)
    canonical = manager.create_work_item({"title": "Canonical"})
    manager.mark_duplicate(scope, item.id, canonical.id, deferred.version)
    relation = manager.list_duplicate_history(scope, item.id).items[0]
    sqls = [
        (
            "UPDATE work_items SET deferred_by = ? WHERE id = ?",
            (other.created_by.hex, item.id.hex),
        ),
        (
            "UPDATE intake_relationships SET target_id = ? WHERE id = ?",
            (remote.id.hex, relation.id.hex),
        ),
    ]
    engine = create_database_engine(database_url(database))
    try:
        for sql, parameters in sqls:
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.exec_driver_sql(sql, parameters)
        with (
            pytest.raises(IntegrityError, match="UNIQUE"),
            engine.begin() as connection,
        ):
            connection.exec_driver_sql(
                """INSERT INTO intake_relationships (
                id, workspace_id, source_id, target_id, kind, created_by, created_at,
                updated_at, version
            ) SELECT ?, workspace_id, source_id, target_id, kind, created_by,
                created_at, updated_at, 1 FROM intake_relationships WHERE id = ?""",
                (uuid4().hex, relation.id.hex),
            )
    finally:
        engine.dispose()


def test_upgrade_from_organization_keeps_prior_definition_provenance_and_activity(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    command.upgrade(config, "0001")
    workspace, first, second, event_id = [uuid4() for _ in range(4)]
    timestamp = "2025-08-01 10:00:00.000000"
    engine = create_database_engine(url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO workspaces VALUES (?, 'Existing', ?)",
                (workspace.hex, timestamp),
            )
            connection.exec_driver_sql(
                """INSERT INTO work_items
                (id, workspace_id, title, kind, status, created_at) VALUES
                (?, ?, ?, 'TASK', 'OPEN', ?)""",
                [
                    (identifier.hex, workspace.hex, title, timestamp)
                    for identifier, title in ((first, "Existing"), (second, "Manual"))
                ],
            )
        command.upgrade(config, "0003")
        with engine.begin() as connection:
            actor = connection.exec_driver_sql(
                "SELECT system_actor_id FROM workspace_defaults WHERE workspace_id = ?",
                (workspace.hex,),
            ).scalar_one()
            connection.exec_driver_sql(
                "INSERT INTO installation VALUES (1, ?)", (workspace.hex,)
            )
            connection.exec_driver_sql(
                """UPDATE work_items SET provenance = ?, version = 7,
                definition_revision = 4, maturity = 'defined', disposition = 'backlog'
                WHERE id = ?""",
                ('{"origin":"planned","reason":"Prior plan"}', first.hex),
            )
            connection.exec_driver_sql(
                "UPDATE work_items SET provenance = '{}' WHERE id = ?", (second.hex,)
            )
            connection.exec_driver_sql(
                """INSERT INTO activity_events
                (id, workspace_id, target_kind, target_id, target_work_item_id,
                event_type, actor_id, occurred_at, changes)
                VALUES (?, ?, 'work_item', ?, ?, 'work_item.updated', ?, ?, '{}')""",
                (event_id.hex, workspace.hex, first.hex, first.hex, actor, timestamp),
            )
            type_id = connection.exec_driver_sql(
                "SELECT work_type_id FROM workspace_defaults WHERE workspace_id = ?",
                (workspace.hex,),
            ).scalar_one()
            fingerprint = creation_fingerprint(
                {
                    "title": "Manual",
                    "description": "",
                    "type_id": str(UUID(type_id)),
                    "metadata": {},
                    "provenance": {"origin": "manual"},
                }
            )
            connection.exec_driver_sql(
                "INSERT INTO creation_keys VALUES ('work_item.create', ?, ?, ?, ?, ?)",
                (
                    str(workspace),
                    str(UUID(actor)),
                    "pre-intake",
                    fingerprint,
                    second.hex,
                ),
            )
        with open_work_manager(database) as manager:
            assert not manager.initialize_storage().created
            kept = manager.get_work_item(workspace, first)
            assert kept.version == 7 and kept.definition_revision == 4
            assert (
                kept.maturity is Maturity.DEFINED
                and kept.disposition is Disposition.BACKLOG
            )
            assert (
                kept.provenance.origin is Origin.PLANNED
                and kept.provenance.reason == "Prior plan"
            )
            assert (
                kept.provenance.original_content is None
                and kept.deferral is None
                and kept.references == ()
            )
            fallback = manager.get_work_item(workspace, second)
            assert (
                manager.create_work_item(
                    {"title": "Manual"}, idempotency_key="pre-intake"
                )
                == fallback
            )
            assert (
                fallback.provenance.origin is Origin.MANUAL
                and fallback.provenance.original_content is None
            )
            assert manager.list_backlog(workspace, {"origin": "planned"}).items == [
                kept
            ]
            assert [event.id for event in manager.list_activity(workspace).items] == [
                event_id
            ]
        command.check(config)
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()
