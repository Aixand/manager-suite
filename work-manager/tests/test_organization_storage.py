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
from work_manager.application import Membership
from work_manager.config import database_url
from work_manager.core.shared import ActivityType
from work_manager.persistence.database import create_database_engine


@pytest.mark.parametrize("kind", ["work_item", "collection"])
def test_concurrent_opposing_moves_cannot_create_cycles(
    kind: Literal["work_item", "collection"], manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    if kind == "work_item":
        first = manager.create_work_item({"title": "First"})
        second = manager.create_work_item({"title": "Second"})
    else:
        first = manager.create_collection({"name": "First"})
        second = manager.create_collection({"name": "Second"})
    gate = Barrier(2, timeout=10)

    def move(pair: tuple[UUID, UUID]) -> UUID | ErrorCode:
        with open_work_manager(database) as service:
            gate.wait()
            child, parent = pair
            try:
                if kind == "work_item":
                    return service.move_work_item(scope, child, parent, 1).id
                return service.move_collection(scope, child, parent, 1).id
            except WorkManagerError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(move, [(first.id, second.id), (second.id, first.id)]))
    assert results.count(ErrorCode.HIERARCHY_CYCLE) == 1
    winner = next(result for result in results if isinstance(result, UUID))
    root = second.id if winner == first.id else first.id
    if kind == "work_item":
        assert [item.id for item in manager.list_root_work_items(scope).items] == [root]
        assert [item.id for item in manager.list_descendants(scope, root).items] == [
            winner
        ]
    else:
        assert [
            item.id
            for item in manager.list_collections(scope, {"root_only": True}).items
        ] == [root]
        assert [
            item.id for item in manager.list_collection_descendants(scope, root).items
        ] == [winner]
    events = manager.list_activity(scope).items
    assert (
        sum(
            event.event_type
            in (ActivityType.WORK_ITEM_MOVED, ActivityType.COLLECTION_MOVED)
            for event in events
        )
        == 1
    )


def test_concurrent_membership_creation_and_archive(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    collection = manager.create_collection({"name": "List"})
    parent = manager.create_work_item({"title": "Parent"})
    item = manager.create_child_work_item(scope, parent.id, {"title": "Member"})
    gate = Barrier(2, timeout=10)

    def add(_: int) -> Membership:
        with open_work_manager(database) as service:
            gate.wait()
            return service.add_collection_member(scope, collection.id, item.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(add, [1, 2])
    assert first == second
    assert (
        manager.list_activity(
            scope, {"target_kind": "membership", "target_id": first.id}
        ).total
        == 1
    )
    other = manager.create_collection({"name": "Race"})
    barrier = Barrier(2, timeout=10)

    def archive() -> None:
        with open_work_manager(database) as service:
            barrier.wait()
            service.archive_work_item(scope, parent.id, 1)

    def attach() -> Membership | ErrorCode:
        with open_work_manager(database) as service:
            barrier.wait()
            try:
                return service.add_collection_member(scope, other.id, item.id)
            except WorkManagerError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        archive_future = pool.submit(archive)
        attached = pool.submit(attach).result()
        archive_future.result()
    assert manager.list_collection_members(scope, other.id).total == 0
    assert manager.list_collection_members(scope, collection.id).total == 0
    history = manager.list_collection_members(
        scope, other.id, {"archive_state": "any"}
    ).items
    if isinstance(attached, Membership):
        assert [row.membership for row in history] == [attached]
    else:
        assert attached is ErrorCode.RESOURCE_ARCHIVED and history == []
    manager.unarchive_work_item(scope, parent.id, 2)
    assert (
        manager.list_collection_members(scope, collection.id).items[0].membership
        == first
    )


def test_organization_mutations_and_order_roll_back_with_activity(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    root = manager.create_work_item({"title": "Root"})
    child = manager.create_work_item({"title": "Other"})
    collection = manager.create_collection({"name": "List"})
    one = manager.add_collection_member(scope, collection.id, root.id)
    two = manager.add_collection_member(scope, collection.id, child.id)
    other = manager.create_collection({"name": "Empty"})
    events = manager.list_activity(scope).total
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TRIGGER fail_activity BEFORE INSERT ON activity_events "
                "BEGIN SELECT RAISE(ABORT, 'simulated'); END"
            )
        for mutate in (
            lambda: manager.reorder_work_item(scope, child.id, root.id, None, 1),
            lambda: manager.reorder_collection_member(scope, two.id, one.id, None, 1),
            lambda: manager.add_collection_member(scope, other.id, root.id),
            lambda: manager.move_work_item(scope, child.id, root.id, 1),
            lambda: manager.move_collection(scope, other.id, collection.id, 1),
        ):
            with pytest.raises(WorkManagerError) as exc:
                mutate()
            assert exc.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.list_root_work_items(scope).items == [root, child]
        assert [
            row.membership
            for row in manager.list_collection_members(scope, collection.id).items
        ] == [one, two]
        assert manager.list_collection_members(scope, other.id).total == 0
        assert manager.get_collection(scope, other.id) == other
        assert manager.list_activity(scope).total == events
    finally:
        engine.dispose()


def test_database_enforces_membership_uniqueness_and_scope(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    elsewhere = manager.create_workspace({"name": "Elsewhere"}).id
    foreign = manager.create_work_item({"title": "Wrong", "workspace_id": elsewhere})
    parent = manager.create_collection({"name": "Collection"})
    wrong_collection = manager.create_collection(
        {"name": "Wrong", "workspace_id": elsewhere}
    )
    child = manager.create_work_item({"title": "Local"})
    member = manager.add_collection_member(scope, parent.id, child.id)
    manager.remove_collection_member(scope, member.id, 1)
    engine = create_database_engine(database_url(database))
    try:
        for sql, parameters in (
            (
                "UPDATE memberships SET work_item_id = ? WHERE id = ?",
                (foreign.id.hex, member.id.hex),
            ),
            (
                "UPDATE work_items SET parent_id = ? WHERE id = ?",
                (foreign.id.hex, child.id.hex),
            ),
            (
                "UPDATE collections SET parent_collection_id = ? WHERE id = ?",
                (wrong_collection.id.hex, parent.id.hex),
            ),
        ):
            with (
                pytest.raises(IntegrityError, match="FOREIGN KEY"),
                engine.begin() as connection,
            ):
                connection.exec_driver_sql(sql, parameters)
        with (
            pytest.raises(IntegrityError, match="UNIQUE"),
            engine.begin() as connection,
        ):
            connection.exec_driver_sql(
                """INSERT INTO memberships (
                id, workspace_id, collection_id, work_item_id, position, created_by,
                created_at, updated_at, version, metadata
            ) SELECT ?, workspace_id, collection_id, work_item_id, position, created_by,
                created_at, updated_at, 1, metadata FROM memberships WHERE id = ?""",
                (uuid4().hex, member.id.hex),
            )
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE work_types SET active = 0 "
                "WHERE key = 'bug' AND workspace_id = ?",
                (scope.hex,),
            )
        bug = manager.resolve_work_type_by_key(scope, "bug")
        with pytest.raises(WorkManagerError) as inactive:
            manager.change_work_item_type(scope, child.id, bug.id, 1)
        assert inactive.value.code is ErrorCode.WORK_TYPE_INACTIVE
    finally:
        engine.dispose()


def test_corrupted_links_are_bounded_by_recursive_queries(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    root = manager.create_work_item({"title": "Root"})
    child = manager.create_child_work_item(scope, root.id, {"title": "Child"})
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE work_items SET parent_id=? WHERE id=?",
                (child.id.hex, root.id.hex),
            )
        assert [item.id for item in manager.list_ancestors(scope, root.id).items] == [
            child.id
        ]
        assert manager.list_descendants(scope, root.id).items == [child]
        tree = manager.get_work_subtree(scope, root.id, max_depth=1000)
        assert tree.children[0].item == child and tree.children[0].children == []
        assert manager.get_work_tree(scope).roots == []
    finally:
        engine.dispose()


def test_upgrade_0002_preserves_history_and_backfills_positions_and_types(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    command.upgrade(config, "0001")
    workspace, first, second, activity_id = [uuid4() for _ in range(4)]
    engine = create_database_engine(url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO workspaces VALUES "
                "(?, 'Existing', '2025-02-01 09:00:00.000000')",
                (workspace.hex,),
            )
            connection.exec_driver_sql(
                """INSERT INTO work_items
                (id, workspace_id, title, kind, status, created_at)
                VALUES (?, ?, ?, 'TASK', 'OPEN', '2025-02-02 09:00:00.000000')""",
                [
                    (identifier.hex, workspace.hex, title)
                    for identifier, title in [
                        (first, "Old first"),
                        (second, "Old second"),
                    ]
                ],
            )
        command.upgrade(config, "0002")
        with engine.begin() as connection:
            defaults = connection.exec_driver_sql(
                "SELECT system_actor_id, work_type_id FROM workspace_defaults "
                "WHERE workspace_id = ?",
                (workspace.hex,),
            ).one()
            connection.exec_driver_sql(
                "UPDATE work_types SET name='Kept' WHERE id = ?",
                (defaults.work_type_id,),
            )
            connection.exec_driver_sql(
                "DELETE FROM work_types WHERE workspace_id = ? AND key='milestone'",
                (workspace.hex,),
            )
            connection.exec_driver_sql(
                "INSERT INTO installation VALUES (1, ?)", (workspace.hex,)
            )
            connection.exec_driver_sql(
                "UPDATE work_items SET version = 7 WHERE id = ?", (first.hex,)
            )
            connection.exec_driver_sql(
                """INSERT INTO activity_events (id, workspace_id,
                target_kind, target_id, target_work_item_id, event_type, actor_id,
                occurred_at, changes) VALUES (?, ?, 'work_item', ?, ?,
                'work_item.updated', ?, '2025-02-03 09:00:00.000000',
                '{"old":true}')""",
                (
                    activity_id.hex,
                    workspace.hex,
                    first.hex,
                    first.hex,
                    defaults.system_actor_id,
                ),
            )
        with open_work_manager(database) as service:
            assert not service.initialize_storage().created
            assert service.initialize_storage().defaults.workspace_id == workspace
            ordered = service.list_root_work_items(workspace).items
            assert [item.id for item in ordered] == sorted([first, second])
            assert [item.position for item in ordered] == sorted(
                {item.position for item in ordered}
            )
            assert service.get_work_item(workspace, first).version == 7
            task = service.resolve_work_type_by_key(workspace, "task")
            assert task.name == "Kept" and task.id.hex == defaults.work_type_id
            milestone = service.resolve_work_type_by_key(workspace, "milestone")
            assert service.initialize_storage().defaults.work_type_id == task.id
            assert service.resolve_work_type_by_key(workspace, "milestone") == milestone
            events = service.list_activity(workspace).items
            assert (
                len(events) == 1
                and events[0].id == activity_id
                and events[0].changes == {"old": True}
            )
        command.check(config)
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()


def test_concurrent_insertion_before_same_sibling_keeps_distinct_positions(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    anchor, first, second = [
        manager.create_work_item({"title": name})
        for name in ("Anchor", "First", "Second")
    ]
    latch = Barrier(2, timeout=10)

    def reorder(identifier: UUID) -> str:
        with open_work_manager(database) as service:
            latch.wait()
            return service.reorder_work_item(
                scope, identifier, anchor.id, None, 1
            ).position

    with ThreadPoolExecutor(max_workers=2) as pool:
        positions = list(pool.map(reorder, [first.id, second.id]))
    assert len(set(positions)) == 2
    assert all(position < anchor.position for position in positions)
    ordered = manager.list_root_work_items(scope).items
    assert [item.position for item in ordered] == sorted([*positions, anchor.position])
    assert ordered[-1] == anchor
