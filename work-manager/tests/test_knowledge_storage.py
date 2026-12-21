from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    CreateKnowledgeRecord,
    DecisionDetails,
    DecisionStatus,
    SupersessionResult,
)
from work_manager.application.relationships.validation import CreateRelationship
from work_manager.config import database_url
from work_manager.core.shared import ActivityType
from work_manager.persistence.database import create_database_engine


def _assert_batch(error: WorkManagerError, index: int, code: ErrorCode) -> None:
    assert error.code is ErrorCode.BATCH_OPERATION_FAILED
    assert error.details is not None
    assert error.details["index"] == index
    assert error.details["error_code"] == code.value


def test_atomic_batches_and_idempotency(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    task = manager.create_work_item({"title": "Task"})
    another = manager.create_work_item({"title": "Another"})
    other = manager.create_workspace({"name": "Elsewhere"})
    actor = manager.create_actor({"key": "person", "name": "Person", "kind": "human"})
    before = manager.list_activity(scope).total
    valid: CreateKnowledgeRecord = {"kind": "finding", "title": "Found"}
    invalid: CreateKnowledgeRecord = {
        "kind": "document",
        "title": "No",
        "scope": {"kind": "workspace", "resource_id": other.id},
    }
    with pytest.raises(WorkManagerError) as failure:
        manager.bulk_create_knowledge_records(scope, [valid, invalid])
    _assert_batch(failure.value, 1, ErrorCode.INVALID_KNOWLEDGE_SCOPE)
    assert manager.list_knowledge_records(scope).total == 0
    assert manager.list_activity(scope).total == before

    commands: list[CreateKnowledgeRecord] = [
        valid,
        {"kind": "document", "title": "Doc"},
    ]
    created = manager.bulk_create_knowledge_records(
        scope, commands, {"actor_id": actor.id}, idempotency_key="batch"
    )
    first, second = created
    assert all(record.created_by == actor.id for record in created)
    assert (
        manager.bulk_create_knowledge_records(
            scope, commands, {"actor_id": actor.id}, idempotency_key="batch"
        )
        == created
    )
    with pytest.raises(WorkManagerError) as changed:
        manager.bulk_create_knowledge_records(
            scope,
            list(reversed(commands)),
            {"actor_id": actor.id},
            idempotency_key="batch",
        )
    assert changed.value.code is ErrorCode.IDEMPOTENCY_CONFLICT

    first_link: CreateRelationship = {
        "kind": "informs",
        "source": {"kind": "knowledge_record", "id": first.id},
        "target": {"kind": "work_item", "id": task.id},
    }
    mistaken: CreateRelationship = {
        "kind": "documents",
        "source": {"kind": "knowledge_record", "id": first.id},
        "target": {"kind": "work_item", "id": another.id},
    }
    with pytest.raises(WorkManagerError) as failed_links:
        manager.bulk_link_knowledge(scope, [first_link, mistaken])
    _assert_batch(failed_links.value, 1, ErrorCode.INVALID_KNOWLEDGE_RELATIONSHIP)
    assert manager.list_relationships(scope).total == 0
    correct: CreateRelationship = {
        **mistaken,
        "source": {"kind": "knowledge_record", "id": second.id},
    }
    links = manager.bulk_link_knowledge(
        scope, [first_link, correct], idempotency_key="links"
    )
    assert (
        manager.bulk_link_knowledge(
            scope, [first_link, correct], idempotency_key="links"
        )
        == links
    )
    assert manager.list_relationships(scope).total == 2
    assert manager.get_work_item(scope, task.id) == task

    decision = manager.create_decision(
        {"title": "Choice", "details": {"decision": "Use this", "rationale": "Reason"}}
    )
    accepted = manager.accept_decision(scope, decision.id, decision.version)
    with pytest.raises(WorkManagerError) as updates:
        manager.bulk_update_knowledge_records(
            scope,
            [
                {
                    "record_id": first.id,
                    "expected_version": first.version,
                    "patch": {"summary": "Would write"},
                },
                {
                    "record_id": accepted.id,
                    "expected_version": accepted.version,
                    "patch": {"content": "Rewrite"},
                },
            ],
        )
    _assert_batch(updates.value, 1, ErrorCode.ACCEPTED_DECISION_IMMUTABLE)
    assert manager.get_finding(scope, first.id) == first
    [updated] = manager.bulk_update_knowledge_records(
        scope,
        [
            {
                "record_id": first.id,
                "expected_version": first.version,
                "patch": {"summary": "Updated"},
            },
        ],
    )
    with pytest.raises(WorkManagerError) as archives:
        manager.bulk_archive_knowledge_records(
            scope,
            [
                {"record_id": first.id, "expected_version": updated.version},
                {"record_id": second.id, "expected_version": second.version + 1},
            ],
        )
    _assert_batch(archives.value, 1, ErrorCode.VERSION_CONFLICT)
    assert manager.get_finding(scope, first.id) == updated
    archived = manager.bulk_archive_knowledge_records(
        scope,
        [
            {"record_id": first.id, "expected_version": updated.version},
            {"record_id": second.id, "expected_version": second.version},
        ],
    )
    assert all(value.archived_at is not None for value in archived)
    assert manager.list_knowledge_records(scope).items == [accepted]


def test_concurrent_decision_replacements_have_one_winner(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    proposal = manager.create_decision(
        {"title": "Original", "details": {"decision": "Initial", "rationale": "Reason"}}
    )
    original = manager.accept_decision(scope, proposal.id, proposal.version)
    options = [
        manager.create_decision(
            {
                "title": f"Option {index}",
                "details": {"decision": "Changed", "rationale": "Reviewed"},
            }
        )
        for index in range(2)
    ]
    gate = Barrier(2)

    def attempt(index: int) -> SupersessionResult | WorkManagerError:
        replacement = options[index]
        with open_work_manager(database) as connection:
            gate.wait(timeout=10)
            try:
                return connection.supersede_decision(
                    scope,
                    original.id,
                    replacement.id,
                    original.version,
                    replacement.version,
                    reason="Replace",
                )
            except WorkManagerError as error:
                return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    [success] = [result for result in results if isinstance(result, SupersessionResult)]
    [conflict] = [result for result in results if isinstance(result, WorkManagerError)]
    assert conflict.code is ErrorCode.VERSION_CONFLICT
    assert manager.get_decision_successors(scope, original.id).items == [
        success.relationship
    ]
    [loser] = [
        choice for choice in options if choice.id != success.replacement_decision.id
    ]
    assert manager.get_decision_status(scope, loser.id) is DecisionStatus.PROPOSED
    assert manager.get_decision(loser.workspace_id, loser.id) == loser
    assert (
        manager.get_current_decision(scope, original.id) == success.replacement_decision
    )


def test_database_protects_history_and_failed_supersession_rolls_back(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first = manager.create_decision(
        {"title": "Old", "details": {"decision": "Old", "rationale": "Reason"}}
    )
    accepted = manager.accept_decision(scope, first.id, first.version)
    second = manager.create_decision(
        {"title": "New", "details": {"decision": "New", "rationale": "Reason"}}
    )
    activity = manager.list_activity(scope).total
    other = manager.create_workspace({"name": "Separate workspace"})
    remote = manager.create_work_item({"title": "Other work", "workspace_id": other.id})
    local_actor = manager.get_workspace_defaults(other.id).system_actor_id
    engine = create_database_engine(database_url(database))
    try:
        with pytest.raises(IntegrityError, match="FOREIGN KEY"), engine.begin() as db:
            db.exec_driver_sql(
                """
                INSERT INTO intake_relationships (
                    id, workspace_id, source_id, target_id, kind, source_kind,
                    target_kind, created_by, created_at, updated_at, version
                ) VALUES (?, ?, ?, ?, 'informs', 'knowledge_record',
                    'work_item', ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)
                """,
                (
                    uuid4().hex,
                    other.id.hex,
                    accepted.id.hex,
                    remote.id.hex,
                    local_actor.hex,
                ),
            )
        for sql, error in (
            (
                "UPDATE knowledge_records SET body = 'rewrite' WHERE id = ?",
                "content is immutable",
            ),
            (
                "UPDATE decision_revisions SET snapshot = '{}' WHERE record_id = ?",
                "revisions are immutable",
            ),
            (
                "DELETE FROM decision_revisions WHERE record_id = ?",
                "revisions are immutable",
            ),
        ):
            with (
                pytest.raises(IntegrityError, match=error),
                engine.begin() as connection,
            ):
                connection.exec_driver_sql(sql, (accepted.id.hex,))
        with engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TRIGGER deny_supersession_for_test
                BEFORE INSERT ON activity_events
                WHEN NEW.event_type = 'decision.superseded'
                BEGIN SELECT RAISE(ABORT, 'test stops activity'); END
            """)
        with pytest.raises(WorkManagerError) as failed:
            manager.supersede_decision(
                scope,
                accepted.id,
                second.id,
                accepted.version,
                second.version,
                reason="Replace",
            )
        assert failed.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.get_decision(scope, accepted.id) == accepted
        assert manager.get_decision(scope, second.id) == second
        assert manager.get_decision_successors(scope, accepted.id).total == 0
        assert manager.list_activity(scope).total == activity
        assert (
            manager.get_accepted_decision_snapshot(
                scope, accepted.id
            ).revision.snapshot["title"]
            == "Old"
        )
    finally:
        engine.dispose()


def test_upgrade_and_restart_preserve_legacy_knowledge_and_relationships(
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    command.upgrade(config, "0001")
    scope, task, other, legacy, link, event = [uuid4() for _ in range(6)]
    at = "2025-12-01 10:00:00.000000"
    engine = create_database_engine(url)
    try:
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO workspaces VALUES (?, 'Existing', ?)", (scope.hex, at)
            )
            db.exec_driver_sql(
                """
                INSERT INTO work_items
                    (id, workspace_id, title, kind, status, created_at)
                VALUES (?, ?, ?, 'TASK', 'OPEN', ?)
            """,
                [
                    (task.hex, scope.hex, "Task", at),
                    (other.hex, scope.hex, "Other", at),
                ],
            )
            db.exec_driver_sql(
                """
                INSERT INTO knowledge_records
                    (id, workspace_id, work_item_id, kind, title, body, created_at)
                VALUES (?, ?, ?, 'DECISION', 'Legacy decision', 'Original Markdown', ?)
            """,
                (legacy.hex, scope.hex, task.hex, at),
            )
        command.upgrade(config, "0008")
        with engine.begin() as db:
            actor = UUID(
                db.exec_driver_sql(
                    "SELECT system_actor_id FROM workspace_defaults "
                    "WHERE workspace_id = ?",
                    (scope.hex,),
                ).scalar_one()
            )
            db.exec_driver_sql("INSERT INTO installation VALUES (1, ?)", (scope.hex,))
            db.exec_driver_sql(
                """
                INSERT INTO intake_relationships (
                    id, workspace_id, source_id, target_id, kind, created_by,
                    created_at, updated_at, version
                ) VALUES (?, ?, ?, ?, 'depends_on', ?, ?, ?, 1)
            """,
                (link.hex, scope.hex, task.hex, other.hex, actor.hex, at, at),
            )
            db.exec_driver_sql(
                """
                INSERT INTO activity_events (
                    id, workspace_id, target_kind, target_id, target_relationship_id,
                    event_type, actor_id, occurred_at, changes
                ) VALUES (?, ?, 'relationship', ?, ?, 'dependency.added', ?, ?, '{}')
            """,
                (event.hex, scope.hex, link.hex, link.hex, actor.hex, at),
            )
        with open_work_manager(database) as upgraded:
            assert upgraded.initialize_storage().defaults.system_actor_id == actor
            original = upgraded.get_decision(scope, legacy)
            assert original.created_by is None and original.scope.resource_id == task
            assert original.content == "Original Markdown"
            assert isinstance(original.details, DecisionDetails)
            assert original.details.status is DecisionStatus.PROPOSED
            assert upgraded.list_decision_revisions(scope, legacy).total == 0
            assert upgraded.get_relationship(scope, link).source.id == task
            assert upgraded.list_activity(scope).items[0].id == event
            assert not upgraded.get_dependency_readiness(scope, task).ready
            updated = upgraded.update_decision_draft(
                scope,
                legacy,
                {
                    "details": {
                        "decision": "New explicit choice",
                        "rationale": "Recorded now",
                    }
                },
                original.version,
            )
            accepted = upgraded.accept_decision(scope, legacy, updated.version)
            snapshot = upgraded.get_accepted_decision_snapshot(scope, legacy)
        with open_work_manager(database) as restarted:
            restarted.initialize_storage()
            assert restarted.get_decision(scope, legacy) == accepted
            assert restarted.get_accepted_decision_snapshot(scope, legacy) == snapshot
            assert (
                restarted.list_decision_history(scope, legacy).items[0].event_type
                is ActivityType.DECISION_ACCEPTED
            )
        with engine.begin() as db:
            assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            assert (
                db.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
                == "0015"
            )
    finally:
        engine.dispose()
