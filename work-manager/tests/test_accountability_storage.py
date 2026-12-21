from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import TypeVar
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    AssignWorkEntry,
    CreateAssignment,
    SetOwnerEntry,
)
from work_manager.config import database_url
from work_manager.core.shared import ActivityType, ActorKind
from work_manager.persistence.database import create_database_engine

T = TypeVar("T")


def _race(
    database: Path,
    first: Callable[[WorkManager], T],
    second: Callable[[WorkManager], T],
) -> list[T | WorkManagerError]:
    barrier = Barrier(2)

    def run(action: Callable[[WorkManager], T]) -> T | WorkManagerError:
        with open_work_manager(database) as service:
            barrier.wait(timeout=10)
            try:
                return action(service)
            except WorkManagerError as error:
                return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        left = executor.submit(run, first)
        right = executor.submit(run, second)
        return [left.result(timeout=10), right.result(timeout=10)]


def _check_failed_entry(error: WorkManagerError, code: ErrorCode) -> None:
    assert error.code is ErrorCode.BATCH_OPERATION_FAILED
    assert error.details is not None
    assert error.details["index"] == 1
    assert error.details["error_code"] == code.value


def test_bulk_commands_are_atomic_and_retryable(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    a = manager.create_actor({"key": "a", "name": "A", "kind": "human"})
    b = manager.create_actor({"key": "b", "name": "B", "kind": "agent"})
    first = manager.create_work_item({"title": "First"})
    second = manager.create_work_item({"title": "Second"})
    third = manager.create_child_work_item(
        scope, first.id, {"title": "Untargeted child"}
    )
    foreign_scope = manager.create_workspace({"name": "Other"}).id
    foreign = manager.create_actor(
        {
            "key": "foreign",
            "name": "Outside",
            "kind": "group",
            "workspace_id": foreign_scope,
        }
    )
    count = manager.list_activity(scope).total

    with pytest.raises(WorkManagerError) as failure:
        manager.bulk_assign_work(
            scope,
            [
                {"work_item_id": first.id, "actor_id": a.id},
                {"work_item_id": second.id, "actor_id": foreign.id},
            ],
        )
    _check_failed_entry(failure.value, ErrorCode.ACTOR_NOT_FOUND)
    assert manager.list_assignments(scope).total == 0
    assert manager.list_activity(scope).total == count

    assign: list[AssignWorkEntry] = [
        {"work_item_id": first.id, "actor_id": a.id},
        {"work_item_id": second.id, "actor_id": b.id},
    ]
    periods = manager.bulk_assign_work(
        scope, assign, {"actor_id": a.id}, idempotency_key="batch"
    )
    assert (
        manager.bulk_assign_work(
            scope, assign, {"actor_id": a.id}, idempotency_key="batch"
        )
        == periods
    )
    assert all(value.created_by == a.id for value in periods)
    create: list[CreateAssignment] = [
        {"work_item_id": first.id, "actor_id": b.id, "role": "reviewer"},
        {"work_item_id": second.id, "actor_id": a.id, "role": "watcher"},
    ]
    specific = manager.bulk_create_assignments(scope, create, idempotency_key="roles")
    assert (
        manager.bulk_create_assignments(scope, create, idempotency_key="roles")
        == specific
    )
    assert manager.list_assignments(scope, {"work_item_id": third.id}).total == 0

    new_owners: list[SetOwnerEntry] = [
        {
            "work_item_id": first.id,
            "actor_id": a.id,
            "expected_owner_assignment_id": None,
        },
        {
            "work_item_id": first.id,
            "actor_id": b.id,
            "expected_owner_assignment_id": None,
        },
    ]
    with pytest.raises(WorkManagerError) as failure:
        manager.bulk_set_work_owners(scope, new_owners)
    _check_failed_entry(failure.value, ErrorCode.VALIDATION_ERROR)
    assert manager.get_work_owner(scope, first.id) is None
    new_owners[1]["work_item_id"] = second.id
    owners = manager.bulk_set_work_owners(scope, new_owners)
    assert [owner.actor_id for owner in owners] == [a.id, b.id]

    replaced = manager.bulk_reassign_work(
        scope,
        [
            {
                "assignment_id": periods[0].id,
                "new_actor_id": b.id,
                "expected_version": periods[0].version,
            },
            {
                "assignment_id": periods[1].id,
                "new_actor_id": a.id,
                "expected_version": periods[1].version,
            },
        ],
    )
    assert all(not result.previous_assignment.active for result in replaced)
    assert all(result.new_assignment.active for result in replaced)
    stale = replaced[1].new_assignment
    with pytest.raises(WorkManagerError) as failure:
        manager.bulk_end_assignments(
            scope,
            [
                {"assignment_id": replaced[0].new_assignment.id, "expected_version": 1},
                {"assignment_id": stale.id, "expected_version": stale.version + 1},
            ],
        )
    _check_failed_entry(failure.value, ErrorCode.VERSION_CONFLICT)
    assert manager.get_assignment(scope, replaced[0].new_assignment.id).active
    ended = manager.bulk_end_assignments(
        scope,
        [
            {
                "assignment_id": result.new_assignment.id,
                "expected_version": result.new_assignment.version,
            }
            for result in replaced
        ],
    )
    assert all(not value.active for value in ended)
    assert manager.list_assignment_history(scope, first.id).total == 4
    assert manager.list_assignment_history(scope, second.id).total == 4
    assert manager.list_assignments(scope, {"work_item_id": third.id}).total == 0


def test_sqlite_competing_owners_and_identity_mapping(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    a = manager.create_actor({"key": "a", "name": "A", "kind": "human"})
    b = manager.create_actor({"key": "b", "name": "B", "kind": "agent"})
    c = manager.create_actor({"key": "c", "name": "C", "kind": "group"})
    item = manager.create_work_item({"title": "Contended"})
    results = _race(
        database,
        lambda service: service.set_work_owner(scope, item.id, a.id),
        lambda service: service.set_work_owner(scope, item.id, b.id),
    )
    assert [
        result.code for result in results if isinstance(result, WorkManagerError)
    ] == [ErrorCode.OWNERSHIP_CONFLICT]
    owner = manager.get_work_owner(scope, item.id)
    assert owner is not None
    original_id, original_version = owner.id, owner.version
    alternative = a.id if owner.actor_id == b.id else b.id
    transfers = _race(
        database,
        lambda service: service.transfer_work_ownership(
            scope, item.id, c.id, original_id, original_version
        ),
        lambda service: service.transfer_work_ownership(
            scope, item.id, alternative, original_id, original_version
        ),
    )
    assert [
        value.code for value in transfers if isinstance(value, WorkManagerError)
    ] == [ErrorCode.OWNERSHIP_CONFLICT]
    assert manager.list_assignment_history(scope, item.id).total == 2
    assert manager.list_active_assignments(scope, {"role": "owner"}).total == 1
    assert manager.list_ended_assignments(scope, {"role": "owner"}).total == 1
    assert [
        event.event_type
        for event in manager.list_activity(
            scope, {"target_kind": "work_item", "target_id": item.id}
        ).items
    ].count(ActivityType.WORK_ITEM_OWNER_CHANGED) == 2

    identities = _race(
        database,
        lambda service: service.add_actor_external_identity(
            scope, a.id, {"namespace": "carrier", "external_id": "shared"}, a.version
        ),
        lambda service: service.add_actor_external_identity(
            scope, b.id, {"namespace": "carrier", "external_id": "shared"}, b.version
        ),
    )
    assert [
        value.code for value in identities if isinstance(value, WorkManagerError)
    ] == [ErrorCode.EXTERNAL_IDENTITY_CONFLICT]
    [mapped] = [
        value for value in identities if not isinstance(value, WorkManagerError)
    ]
    assert (
        manager.resolve_actor_by_external_identity(scope, "carrier", "shared") == mapped
    )
    assert (
        manager.get_actor_activity(scope, mapped.id, {"include_targeted": True}).total
        == 2
    )


def test_concurrent_retirement_preserves_whichever_responsibility_commits(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    person = manager.create_actor({"key": "a", "name": "A", "kind": "human"})
    item = manager.create_work_item({"title": "Race"})
    outcomes = _race(
        database,
        lambda service: service.deactivate_actor(scope, person.id, person.version),
        lambda service: service.assign_work_item(scope, item.id, person.id),
    )
    assert not isinstance(outcomes[0], WorkManagerError)
    assert not manager.get_actor(scope, person.id).active
    result = outcomes[1]
    if isinstance(result, WorkManagerError):
        assert result.code is ErrorCode.ACTOR_INACTIVE
        assert manager.list_active_assignments(scope).total == 0
    else:
        assert manager.is_actor_assigned(scope, item.id, person.id)
        assert (
            manager.list_accountability_issues(
                scope, issues={"kinds": ["INACTIVE_ASSIGNEE"]}
            ).total
            == 1
        )
    with pytest.raises(WorkManagerError) as failure:
        manager.create_assignment(
            {"work_item_id": item.id, "actor_id": person.id, "role": "watcher"}
        )
    assert failure.value.code is ErrorCode.ACTOR_INACTIVE


def test_database_constraints_and_rollback_on_activity_error(
    manager: WorkManager, database: Path
) -> None:
    defaults = manager.initialize_storage().defaults
    scope = defaults.workspace_id
    owner_actor = manager.create_actor({"key": "a", "name": "A", "kind": "human"})
    other_actor = manager.create_actor({"key": "b", "name": "B", "kind": "agent"})
    item = manager.create_work_item({"title": "Work"})
    owner = manager.set_work_owner(scope, item.id, owner_actor.id)
    assigned = manager.assign_work_item(scope, item.id, owner_actor.id)
    other = manager.create_work_item({"title": "Second"})
    foreign_scope = manager.create_workspace({"name": "Other"}).id
    foreign_actor = manager.get_workspace_defaults(foreign_scope).system_actor_id

    engine = create_database_engine(database_url(database))
    try:
        duplicate = """INSERT INTO assignments
          (id, workspace_id, work_item_id, actor_id, role, created_by,
           created_at, updated_at, metadata, version) SELECT ?, workspace_id,
           work_item_id, ?, role, ?, created_at, updated_at, metadata, 1
           FROM assignments WHERE id = ?"""
        for statement, parameters, match in (
            (
                duplicate,
                (
                    uuid4().hex,
                    other_actor.id.hex,
                    defaults.system_actor_id.hex,
                    owner.id.hex,
                ),
                "UNIQUE",
            ),
            (
                duplicate,
                (
                    uuid4().hex,
                    owner_actor.id.hex,
                    defaults.system_actor_id.hex,
                    assigned.id.hex,
                ),
                "UNIQUE",
            ),
            (
                duplicate,
                (uuid4().hex, other_actor.id.hex, foreign_actor.hex, assigned.id.hex),
                "FOREIGN KEY",
            ),
            (
                "UPDATE assignments SET role = 'reviewer' WHERE id = ?",
                (assigned.id.hex,),
                "immutable assignment identity",
            ),
            (
                "UPDATE actors SET kind = 'group' WHERE id = ?",
                (owner_actor.id.hex,),
                "immutable actor identity",
            ),
            (
                "UPDATE actors SET active = 0 WHERE id = ?",
                (defaults.system_actor_id.hex,),
                "required system actor is inactive",
            ),
        ):
            with (
                pytest.raises(IntegrityError, match=match),
                engine.begin() as connection,
            ):
                connection.exec_driver_sql(statement, parameters)
        with engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TRIGGER reject_accountability_activity
                BEFORE INSERT ON activity_events
                WHEN NEW.event_type = 'work_item.owner_changed'
                    OR (NEW.event_type = 'assignment.created' AND EXISTS (
                        SELECT 1 FROM assignments AS a
                        JOIN work_items AS w ON w.id = a.work_item_id
                        WHERE a.id = NEW.target_assignment_id AND w.title = 'Second'
                    ))
                BEGIN SELECT RAISE(ABORT, 'test rejects activity'); END""")
        activity_before = manager.list_activity(scope).total
        with pytest.raises(WorkManagerError) as transfer:
            manager.transfer_work_ownership(
                scope, item.id, other_actor.id, owner.id, owner.version
            )
        assert transfer.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.get_work_owner(scope, item.id) == owner
        with pytest.raises(WorkManagerError) as batch:
            manager.bulk_assign_work(
                scope,
                [
                    {"work_item_id": item.id, "actor_id": other_actor.id},
                    {"work_item_id": other.id, "actor_id": other_actor.id},
                ],
            )
        _check_failed_entry(batch.value, ErrorCode.PERSISTENCE_ERROR)
        assert not manager.is_actor_assigned(scope, item.id, other_actor.id)
        assert manager.list_active_assignments(scope).total == 2
        assert manager.list_activity(scope).total == activity_before
    finally:
        engine.dispose()


def test_upgrade_preserves_legacy_attribution_and_restart(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    command.upgrade(config, "0001")
    scope, item, legacy, event = uuid4(), uuid4(), uuid4(), uuid4()
    stored = "2025-08-01 10:00:00.000000"
    engine = create_database_engine(url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO workspaces VALUES (?, 'Existing', ?)", (scope.hex, stored)
            )
            connection.exec_driver_sql(
                """
                INSERT INTO work_items
                (id, workspace_id, title, kind, status, created_at)
                VALUES (?, ?, 'Legacy task', 'TASK', 'OPEN', ?)""",
                (item.hex, scope.hex, stored),
            )
        command.upgrade(config, "0007")
        with engine.begin() as connection:
            system = UUID(
                connection.exec_driver_sql(
                    "SELECT system_actor_id FROM workspace_defaults "
                    "WHERE workspace_id = ?",
                    (scope.hex,),
                ).scalar_one()
            )
            connection.exec_driver_sql(
                "INSERT INTO installation VALUES (1, ?)", (scope.hex,)
            )
            connection.exec_driver_sql(
                """
                INSERT INTO actors (id, workspace_id, name, kind, active,
                  external_ref, metadata, version, created_at, updated_at)
                VALUES (?, ?, 'Legacy actor', 'agent', 1, 'old:ref', '{}', 2, ?, ?)
                """,
                (legacy.hex, scope.hex, stored, stored),
            )
            connection.exec_driver_sql(
                """
                INSERT INTO activity_events (id, workspace_id, target_kind, target_id,
                    target_work_item_id, actor_id, event_type, occurred_at, changes)
                VALUES (?, ?, 'work_item', ?, ?, ?, 'work_item.created', ?, '{}')""",
                (event.hex, scope.hex, item.hex, item.hex, legacy.hex, stored),
            )
        with open_work_manager(database) as upgraded:
            assert upgraded.initialize_storage().defaults.system_actor_id == system
            assert upgraded.get_actor(scope, system).key == "system"
            actor = upgraded.get_actor(scope, legacy)
            assert actor.key == f"actor-{legacy.hex}"
            assert actor.kind is ActorKind.AGENT and actor.external_ref == "old:ref"
            assert actor.version == 2
            assert upgraded.list_actor_external_identities(scope, legacy).total == 0
            assert upgraded.list_assignments(scope, {"state": "any"}).total == 0
            assert upgraded.get_actor_activity(scope, legacy).items[0].id == event
            mapped = upgraded.add_actor_external_identity(
                scope,
                legacy,
                {"namespace": "registry", "external_id": "legacy"},
                actor.version,
            )
            assignment = upgraded.assign_work_item(
                scope, item, legacy, {"actor_id": legacy}
            )
            ended = upgraded.end_assignment(
                scope, assignment.id, assignment.version, reason="Verified"
            )
        with open_work_manager(database) as restarted:
            assert not restarted.initialize_storage().created
            assert (
                restarted.resolve_actor_by_external_identity(
                    scope, "registry", "legacy"
                )
                == mapped
            )
            assert restarted.get_assignment(scope, ended.id) == ended
            assert restarted.get_actor_activity(scope, legacy).total == 2
            assert (
                restarted.get_assignment_context(scope, ended.id).recent_activity.total
                == 2
            )
        with engine.begin() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            assert (
                connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
                == "0015"
            )
            with pytest.raises(IntegrityError, match="append.only"):
                connection.exec_driver_sql(
                    "DELETE FROM activity_events WHERE id = ?", (event.hex,)
                )
    finally:
        engine.dispose()
