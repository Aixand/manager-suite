from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.config import database_url
from work_manager.core.shared import ActivityType
from work_manager.core.work import StatusCategory
from work_manager.persistence.database import create_database_engine


def test_upgrade_existing_statuses_and_activity(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    command.upgrade(config, "0001")
    scope, paused_item, review_item, done_item, activity_id = [
        uuid4() for _ in range(5)
    ]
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
                (id, workspace_id, title, kind, status, created_at) VALUES
                (?, ?, ?, 'TASK', ?, ?)""",
                [
                    (identifier.hex, scope.hex, title, status, timestamp)
                    for identifier, title, status in (
                        (paused_item, "Paused previously", "IN_PROGRESS"),
                        (review_item, "In review", "IN_PROGRESS"),
                        (done_item, "Done previously", "COMPLETED"),
                    )
                ],
            )
        command.upgrade(config, "0004")
        with engine.begin() as connection:
            status_ids = dict(
                (key, UUID(identifier))
                for key, identifier in connection.exec_driver_sql(
                    "SELECT key, id FROM status_definitions WHERE workspace_id = ?",
                    (scope.hex,),
                )
            )
            actor = connection.exec_driver_sql(
                "SELECT system_actor_id FROM workspace_defaults WHERE workspace_id = ?",
                (scope.hex,),
            ).scalar_one()
            connection.exec_driver_sql(
                "INSERT INTO installation VALUES (1, ?)", (scope.hex,)
            )
            connection.exec_driver_sql(
                "UPDATE status_definitions SET name = 'Waiting for approval' "
                "WHERE id = ?",
                (status_ids["review"].hex,),
            )
            connection.exec_driver_sql(
                "UPDATE status_definitions SET active = 0 WHERE id = ?",
                (status_ids["cancelled"].hex,),
            )
            for item_id, status_key in (
                (paused_item, "paused"),
                (review_item, "review"),
            ):
                connection.exec_driver_sql(
                    "UPDATE work_items SET status_id = ? WHERE id = ?",
                    (status_ids[status_key].hex, item_id.hex),
                )
            connection.exec_driver_sql(
                """INSERT INTO activity_events
                (id, workspace_id, target_kind, target_id, target_work_item_id,
                event_type, actor_id, occurred_at, changes, reason, correlation_id)
                VALUES (?, ?, 'work_item', ?, ?, 'work_item.updated', ?, ?, '{}',
                'Prior activity', 'example')""",
                (
                    activity_id.hex,
                    scope.hex,
                    review_item.hex,
                    review_item.hex,
                    actor,
                    timestamp,
                ),
            )

        with open_work_manager(database) as manager:
            assert not manager.initialize_storage().created
            assert not manager.initialize_storage().created
            statuses = {s.key: s for s in manager.list_status_definitions(scope)}
            assert all(
                statuses[key].id == identifier for key, identifier in status_ids.items()
            )
            assert (
                statuses["paused"].category
                is statuses["review"].category
                is StatusCategory.ACTIVE
            )
            assert statuses["review"].name == "Waiting for approval"
            assert statuses["review"].created_at is None
            assert statuses["in_progress"].created_at is not None
            assert (
                not statuses["cancelled"].active
                and statuses["default_cancelled"].active
            )
            defaults = manager.get_workspace_lifecycle(scope).defaults
            assert defaults.start_status_id == statuses["in_progress"].id
            assert defaults.pause_status_id == statuses["paused"].id
            assert defaults.cancellation_status_id == statuses["default_cancelled"].id
            for identifier, key in (
                (paused_item, "paused"),
                (review_item, "review"),
                (done_item, "completed"),
            ):
                current = manager.get_work_item(scope, identifier)
                assert current.status_id == status_ids[key]
                assert (
                    current.started_at
                    is current.completed_at
                    is current.cancelled_at
                    is current.status_changed_at
                    is None
                )
                assert manager.list_lifecycle_history(scope, identifier).total == 0
            (prior,) = manager.list_activity(scope).items
            assert (prior.id, prior.reason, prior.correlation_id) == (
                activity_id,
                "Prior activity",
                "example",
            )
            paused = manager.get_work_item(scope, paused_item)
            resumed = manager.resume_work_item(scope, paused.id, paused.version)
            assert resumed.status_id == statuses["in_progress"].id
        with open_work_manager(database) as manager:
            assert manager.get_work_item(scope, resumed.id) == resumed
            assert manager.get_workspace_lifecycle(scope).defaults == defaults
            event = manager.get_last_lifecycle_transition(scope, resumed.id)
            assert event is not None and event.previous.id == status_ids["paused"]
            assert event.event_type is ActivityType.WORK_ITEM_RESUMED_LIFECYCLE
        with engine.begin() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        with (
            pytest.raises(IntegrityError, match="append-only"),
            engine.begin() as connection,
        ):
            connection.exec_driver_sql(
                "DELETE FROM activity_events WHERE id = ?", (activity_id.hex,)
            )
    finally:
        engine.dispose()


def test_lifecycle_constraints_and_activity_rollback(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    defaults = manager.get_workspace_lifecycle(scope).defaults
    other = manager.create_workspace({"name": "Other"})
    remote = manager.get_workspace_lifecycle(other.id).defaults
    item = manager.create_work_item({"title": "Starts normally"})
    failing = manager.create_work_item({"title": "Reject lifecycle activity"})
    status = manager.create_status_definition(
        scope,
        {
            "name": "Obsolete",
            "key": "obsolete",
            "category": "pending",
        },
    )
    rule = manager.create_status_transition(
        scope,
        {
            "from_status_id": defaults.initial_status_id,
            "to_status_id": defaults.start_status_id,
        },
    )
    engine = create_database_engine(database_url(database))
    try:
        for sql, parameters, message in (
            (
                "UPDATE status_definitions SET category = 'active' WHERE id = ?",
                (status.id.hex,),
                "immutable status identity",
            ),
            (
                "UPDATE workspace_lifecycle SET start_status_id = ? "
                "WHERE workspace_id = ?",
                (remote.start_status_id.hex, scope.hex),
                "FOREIGN KEY",
            ),
            (
                "UPDATE status_transitions SET to_status_id = ? WHERE id = ?",
                (remote.start_status_id.hex, rule.id.hex),
                "FOREIGN KEY",
            ),
            (
                """INSERT INTO status_transitions (
                id, workspace_id, from_status_id, to_status_id, description, active,
                reason_required, version, created_at, updated_at)
                SELECT ?, workspace_id, from_status_id, to_status_id, description,
                active, reason_required, version, created_at, updated_at
                FROM status_transitions WHERE id = ?""",
                (uuid4().hex, rule.id.hex),
                "UNIQUE",
            ),
            (
                """UPDATE work_items SET completed_at = CURRENT_TIMESTAMP,
                cancelled_at = CURRENT_TIMESTAMP WHERE id = ?""",
                (item.id.hex,),
                "conflicting terminal timestamps",
            ),
        ):
            with (
                pytest.raises(IntegrityError, match=message),
                engine.begin() as connection,
            ):
                connection.exec_driver_sql(sql, parameters)
        with engine.begin() as connection:
            connection.exec_driver_sql(f"""CREATE TRIGGER reject_lifecycle_activity
                BEFORE INSERT ON activity_events
                WHEN (NEW.target_id = '{failing.id.hex}'
                    AND NEW.event_type = 'work_item.completed')
                OR NEW.event_type IN ('status_definition.deactivated',
                    'workspace.transition_mode_changed', 'status_transition.removed')
                BEGIN SELECT RAISE(ABORT, 'failed lifecycle activity'); END""")
        baseline = manager.list_activity(scope).total
        config = manager.get_workspace_lifecycle(scope)
        with pytest.raises(WorkManagerError) as failure:
            manager.bulk_complete_work_items(
                scope,
                [
                    {"work_item_id": item.id, "expected_version": item.version},
                    {"work_item_id": failing.id, "expected_version": failing.version},
                ],
            )
        assert failure.value.code is ErrorCode.BATCH_OPERATION_FAILED
        assert failure.value.details is not None
        assert (
            failure.value.details["index"] == 1
            and failure.value.details["error_code"] == "PERSISTENCE_ERROR"
        )
        for action in (
            lambda: manager.complete_work_item(scope, failing.id, failing.version),
            lambda: manager.deactivate_status_definition(
                scope, status.id, status.version
            ),
            lambda: manager.remove_status_transition(scope, rule.id, rule.version),
            lambda: manager.set_workspace_transition_mode(
                scope, "restricted", config.version
            ),
        ):
            with pytest.raises(WorkManagerError) as rejected:
                action()
            assert rejected.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.get_work_item(scope, item.id) == item
        assert manager.get_work_item(scope, failing.id) == failing
        assert manager.get_status_definition(scope, status.id) == status
        assert manager.get_status_transition(scope, rule.id) == rule
        assert manager.get_workspace_lifecycle(scope) == config
        assert manager.list_activity(scope).total == baseline
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER reject_lifecycle_activity")
        assert (
            manager.complete_work_item(scope, failing.id, failing.version).completed_at
            is not None
        )
    finally:
        engine.dispose()


def test_concurrent_status_lifecycle_and_rule_changes(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    config = manager.get_workspace_lifecycle(scope)
    rule = manager.create_status_transition(
        scope,
        {
            "from_status_id": config.defaults.initial_status_id,
            "to_status_id": config.defaults.start_status_id,
        },
    )
    manager.set_workspace_transition_mode(scope, "restricted", config.version)
    item = manager.create_work_item({"title": "Race with rule removal"})
    gate = Barrier(2, timeout=10)

    def start() -> int | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            try:
                return service.start_work_item(scope, item.id, item.version).version
            except WorkManagerError as exc:
                return exc.code

    def remove() -> None:
        with open_work_manager(database) as service:
            gate.wait()
            service.remove_status_transition(scope, rule.id, rule.version)

    with ThreadPoolExecutor(max_workers=2) as pool:
        starting, removing = pool.submit(start), pool.submit(remove)
        result = starting.result(timeout=15)
        removing.result(timeout=15)
    assert result in {2, ErrorCode.TRANSITION_NOT_ALLOWED}
    assert manager.get_status_transition(scope, rule.id).removed_at is not None
    events = manager.list_lifecycle_history(scope, item.id)
    all_events = manager.list_activity(scope).items
    if result == 2:
        assert events.total == 1
        removed = next(
            e for e in all_events if e.event_type is ActivityType.TRANSITION_REMOVED
        )
        assert events.items[0].occurred_at <= removed.occurred_at
    else:
        assert events.total == 0 and manager.get_work_item(scope, item.id) == item

    config = manager.get_workspace_lifecycle(scope)
    status = manager.create_status_definition(
        scope,
        {
            "key": "alternate",
            "name": "Alternate",
            "category": "pending",
        },
    )
    gate = Barrier(2, timeout=10)

    def map_default() -> str | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            try:
                service.set_workspace_lifecycle_defaults(
                    scope, {"initial_status_id": status.id}, config.version
                )
            except WorkManagerError as exc:
                return exc.code
            return "mapped"

    def retire() -> str | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            try:
                service.deactivate_status_definition(scope, status.id, status.version)
            except WorkManagerError as exc:
                return exc.code
            return "retired"

    with ThreadPoolExecutor(max_workers=2) as pool:
        mapping, retiring = pool.submit(map_default), pool.submit(retire)
        results = (mapping.result(timeout=15), retiring.result(timeout=15))
    assert results in {
        ("mapped", ErrorCode.STATUS_REQUIRED_BY_DEFAULT),
        (ErrorCode.INVALID_LIFECYCLE_DEFAULT, "retired"),
    }
    current = manager.get_workspace_lifecycle(scope).defaults.initial_status_id
    assert manager.get_status_definition(scope, current).active
    assert (
        manager.create_work_item({"title": "Uses valid default"}).status_id == current
    )


def test_concurrent_lifecycle_commands_cannot_overwrite_newer_state(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Competing changes"})
    gate = Barrier(2, timeout=10)

    def mutate(completing: bool) -> int | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            method = (
                service.complete_work_item if completing else service.cancel_work_item
            )
            try:
                return method(scope, item.id, item.version).version
            except WorkManagerError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(mutate, (True, False)))
    assert set(results) == {2, ErrorCode.VERSION_CONFLICT}
    current = manager.get_work_item(scope, item.id)
    assert current.version == 2 and (current.completed_at is None) != (
        current.cancelled_at is None
    )
    assert manager.list_lifecycle_history(scope, item.id).total == 1
