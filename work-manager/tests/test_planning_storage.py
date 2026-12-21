from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application.validation import PriorityInput
from work_manager.config import database_url
from work_manager.core.planning import MAX_MINUTES
from work_manager.core.shared import ActivityType
from work_manager.persistence.database import create_database_engine

AT = datetime(2027, 3, 14, 12, tzinfo=UTC)


def test_upgrade_from_0006_preserves_history_and_keeps_planning_unknown(
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    command.upgrade(config, "0001")
    scope, pending, completed, event_id = uuid4(), uuid4(), uuid4(), uuid4()
    stored = "2025-08-01 10:00:00.000000"
    engine = create_database_engine(url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO workspaces VALUES (?, 'Existing', ?)",
                (scope.hex, stored),
            )
            connection.exec_driver_sql(
                """INSERT INTO work_items
                (id, workspace_id, title, kind, status, created_at)
                VALUES (?, ?, ?, 'TASK', ?, ?)""",
                [
                    (pending.hex, scope.hex, "Existing pending", "OPEN", stored),
                    (completed.hex, scope.hex, "Existing done", "COMPLETED", stored),
                ],
            )
        command.upgrade(config, "0006")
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
            connection.exec_driver_sql(
                """UPDATE work_items SET completed_at = ?, status_changed_at = ?,
                version = 2 WHERE id = ?""",
                (stored, stored, completed.hex),
            )
            connection.exec_driver_sql(
                """INSERT INTO activity_events
                (id, workspace_id, target_kind, target_id, target_work_item_id,
                actor_id, event_type, occurred_at, changes, reason)
                VALUES (?, ?, 'work_item', ?, ?, ?, 'work_item.completed', ?, '{}',
                'Legacy completion')""",
                (
                    event_id.hex,
                    scope.hex,
                    completed.hex,
                    completed.hex,
                    actor.hex,
                    stored,
                ),
            )
        with open_work_manager(database) as manager:
            assert not manager.initialize_storage().created
            prior = manager.get_work_item(scope, pending)
            done = manager.get_work_item(scope, completed)
            assert (
                prior.planning
                is prior.progress
                is done.planning
                is done.progress
                is None
            )
            assert prior.version == 1 and done.version == 2
            assert manager.get_initial_effort_estimate(scope, pending) is None
            history = manager.list_activity(scope).items
            assert [(event.id, event.reason) for event in history] == [
                (event_id, "Legacy completion")
            ]
            temporal = manager.get_work_temporal_state(scope, completed, AT)
            assert (
                temporal.last_completion is not None
                and temporal.last_completion.completed_at == done.completed_at
            )
            assert temporal.last_completion.deadline_at_completion is None
            assert temporal.completed_late is temporal.last_completion.late is None
            planned = manager.set_work_due_date(scope, pending, AT, prior.version)
            updated = manager.add_actual_effort(
                scope, pending, 35, planned.version, idempotency_key="after-upgrade"
            )
            progress = manager.report_work_progress(scope, pending, 0, updated.version)
        with open_work_manager(database) as manager:
            assert not manager.initialize_storage().created
            assert manager.get_work_item(scope, pending) == progress
            assert (
                manager.add_actual_effort(
                    scope, pending, 35, planned.version, idempotency_key="after-upgrade"
                )
                == progress
            )
            assert manager.list_actual_effort_history(scope, pending).total == 1
            assert manager.get_work_item(scope, completed) == done
        with engine.begin() as connection:
            assert (
                connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
                == "0015"
            )
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()


def test_planning_activity_failure_rolls_back_item_batch_and_replay_keys(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first, second = [manager.create_work_item({"title": title}) for title in ("A", "B")]
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f"""CREATE TRIGGER reject_planning_activity
                BEFORE INSERT ON activity_events
                WHEN NEW.event_type = 'work_item.actual_effort_recorded'
                    OR (NEW.event_type = 'work_item.due_date_changed'
                        AND NEW.target_id = '{second.id.hex}')
                BEGIN SELECT RAISE(ABORT, 'failed planning activity'); END""")
        baseline = manager.list_activity(scope).total
        with pytest.raises(WorkManagerError) as failure:
            manager.bulk_set_due_dates(
                scope,
                [
                    {
                        "work_item_id": first.id,
                        "expected_version": first.version,
                        "due_at": AT,
                    },
                    {
                        "work_item_id": second.id,
                        "expected_version": second.version,
                        "due_at": AT,
                    },
                ],
            )
        assert failure.value.code is ErrorCode.BATCH_OPERATION_FAILED
        assert failure.value.details is not None and failure.value.details["index"] == 1
        assert failure.value.details["error_code"] == ErrorCode.PERSISTENCE_ERROR.value
        with pytest.raises(WorkManagerError) as effort:
            manager.add_actual_effort(
                scope, first.id, 99, first.version, idempotency_key="retry"
            )
        assert effort.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.get_work_item(scope, first.id) == first
        assert manager.get_work_item(scope, second.id) == second
        assert manager.list_activity(scope).total == baseline
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER reject_planning_activity")
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM creation_keys"
                ).scalar_one()
                == 0
            )
        result = manager.add_actual_effort(
            scope, first.id, 99, first.version, idempotency_key="retry"
        )
        assert result.planning is not None and result.planning.actual_minutes == 99
    finally:
        engine.dispose()


def test_planning_mutations_serialize_versions_and_idempotent_additions(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Concurrent plan"})
    gate = Barrier(2, timeout=10)

    def set_priority(priority: PriorityInput) -> int | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            try:
                return service.set_work_priority(
                    scope, item.id, priority, item.version
                ).version
            except WorkManagerError as error:
                return error.code

    values: tuple[PriorityInput, PriorityInput] = ("high", "critical")
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(set_priority, values))
    assert set(result) == {2, ErrorCode.VERSION_CONFLICT}
    latest = manager.get_work_item(scope, item.id)
    gate = Barrier(2, timeout=10)

    def add(_: int) -> tuple[int, int | None]:
        with open_work_manager(database) as service:
            gate.wait()
            updated = service.add_actual_effort(
                scope, item.id, 10, latest.version, idempotency_key="once"
            )
            return (
                updated.version,
                updated.planning.actual_minutes if updated.planning else None,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(add, [0, 1]))
    assert outcomes == [(3, 10), (3, 10)]
    assert manager.list_actual_effort_history(scope, item.id).total == 1
    assert (
        manager.get_work_item(scope, item.id).definition_revision
        == item.definition_revision
    )


def test_database_planning_constraints_and_effort_overflow(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Check database guards"})
    other = manager.create_workspace({"name": "Other"})
    engine = create_database_engine(database_url(database))
    try:
        for sql, parameters in (
            ("UPDATE work_items SET priority = 'medium' WHERE id = ?", (item.id.hex,)),
            ("UPDATE work_items SET actual_minutes = 0.5 WHERE id = ?", (item.id.hex,)),
            (
                "UPDATE work_items SET estimated_minutes = -1 WHERE id = ?",
                (item.id.hex,),
            ),
            (
                """UPDATE work_items
                SET planned_start_at = '2027-03-02 00:00:00.000000',
                planned_end_at = '2027-03-01 00:00:00.000000' WHERE id = ?""",
                (item.id.hex,),
            ),
            (
                "UPDATE work_items SET progress_percent = 100 WHERE id = ?",
                (item.id.hex,),
            ),
            (
                """UPDATE work_items SET progress_percent = 0,
                progress_reported_at = CURRENT_TIMESTAMP, progress_reported_by = ?
                WHERE id = ?""",
                (other.created_by.hex, item.id.hex),
            ),
        ):
            with (
                pytest.raises(IntegrityError, match="invalid planning or progress"),
                engine.begin() as connection,
            ):
                connection.exec_driver_sql(sql, parameters)
        stored = manager.set_actual_effort(scope, item.id, MAX_MINUTES, item.version)
        with pytest.raises(WorkManagerError) as overflow:
            manager.add_actual_effort(scope, stored.id, 1, stored.version)
        assert overflow.value.code is ErrorCode.VALIDATION_ERROR
        assert manager.get_actual_effort(scope, item.id) == MAX_MINUTES
        assert manager.list_actual_effort_history(scope, item.id).total == 1
        archived = manager.archive_work_item(scope, item.id, stored.version)
        with pytest.raises(WorkManagerError) as withheld:
            manager.set_work_priority(scope, item.id, "high", archived.version)
        assert withheld.value.code is ErrorCode.RESOURCE_ARCHIVED
        assert (
            manager.list_activity(scope).items[1].event_type
            is ActivityType.WORK_ITEM_ACTUAL_EFFORT_RECORDED
        )
    finally:
        engine.dispose()
