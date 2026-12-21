"""Release races using independent SQLite connections and synchronized starts."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import TypeVar

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import BulkOperationRequest
from work_manager.application.outcomes.validation import AssessCriterion
from work_manager.application.portability.validation import ImportResult
from work_manager.core.events import DomainEventType, EventConsumerPosition
from work_manager.core.outcomes import CriterionAssessment

Result = TypeVar("Result")


def race(database: Path, *operations: Callable[[WorkManager], Result]) -> list[Result]:
    barrier = Barrier(len(operations))

    def execute(operation: Callable[[WorkManager], Result]) -> Result:
        with open_work_manager(database) as manager:
            barrier.wait(timeout=15)
            return operation(manager)

    with ThreadPoolExecutor(len(operations)) as pool:
        return list(pool.map(execute, operations))


def test_concurrent_saved_view_updates_preserve_one_version(tmp_path: Path) -> None:
    database = tmp_path / "work.sqlite"
    with open_work_manager(database) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        view = manager.create_saved_view(
            scope,
            {
                "name": "Release",
                "filter": {"grammar_version": 1, "family": "work_item"},
            },
        )

    def rename(manager: WorkManager, title: str) -> str:
        try:
            updated = manager.update_saved_view(
                scope, view.id, {"name": title}, view.version
            )
        except WorkManagerError as failure:
            assert failure.code is ErrorCode.VERSION_CONFLICT
            return failure.code.value
        return updated.name

    results = race(
        database,
        lambda manager: rename(manager, "A"),
        lambda manager: rename(manager, "B"),
    )
    assert results.count(ErrorCode.VERSION_CONFLICT.value) == 1
    winner = next(
        result for result in results if result != ErrorCode.VERSION_CONFLICT.value
    )
    with open_work_manager(database) as manager:
        stored = manager.get_saved_view(scope, view.id)
        assert stored.version == 2 and stored.name == winner


def test_concurrent_atomic_bulk_mutations_have_one_winner(tmp_path: Path) -> None:
    database = tmp_path / "work.sqlite"
    with open_work_manager(database) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        target = manager.create_work_item({"title": "Concurrent mutation"})
    first: BulkOperationRequest = {
        "commands": [
            {
                "command_type": "update_work_item",
                "payload": {"description": "First revision"},
                "target_id": target.id,
                "expected_version": target.version,
            }
        ]
    }
    second: BulkOperationRequest = {
        "commands": [
            {
                "command_type": "update_work_item",
                "payload": {"description": "Second revision"},
                "target_id": target.id,
                "expected_version": target.version,
            }
        ]
    }
    results = race(
        database,
        lambda manager: manager.execute_bulk_operation(scope, first),
        lambda manager: manager.execute_bulk_operation(scope, second),
    )
    assert sorted(row.committed for row in results) == [False, True]
    with open_work_manager(database) as manager:
        updated = manager.get_work_item(scope, target.id)
        assert updated.version == target.version + 1
        events = manager.list_domain_events(
            scope, filters={"subject_ids": [target.id]}
        ).events
        assert len(events) == 2
        assert events[1].resource_version == updated.version
        assert manager.check_history_integrity(scope).valid


def test_concurrent_import_replay_commits_one_receipt(tmp_path: Path) -> None:
    with open_work_manager(tmp_path / "source.sqlite") as source:
        scope = source.initialize_storage().defaults.workspace_id
        original = source.create_work_item({"title": "Transfer me"})
        package = source.export_workspace(scope)
    database = tmp_path / "destination.sqlite"
    with open_work_manager(database) as manager:
        manager.initialize_storage()
        plan = manager.prepare_import_plan(
            package,
            {
                "mode": "preserve_identity",
                "target_workspace_id": None,
                "conflict_policy": "reject",
                "configuration_mappings": [],
            },
        )
        assert plan.executable

    def transfer(manager: WorkManager) -> ImportResult:
        return manager.execute_import(plan, idempotency_key="concurrent-transfer")

    left, right = race(database, transfer, transfer)
    assert left == right
    with open_work_manager(database) as manager:
        assert manager.get_work_item(scope, original.id) == original
        events = manager.list_domain_events(scope).events
        assert [event.event_type for event in events] == [
            DomainEventType.IMPORT_COMPLETED
        ]


def test_concurrent_acknowledgements_preserve_one_advance(tmp_path: Path) -> None:
    database = tmp_path / "work.sqlite"
    with open_work_manager(database) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        subscription = manager.create_event_subscription(scope, "Consumer")
        manager.create_work_item({"title": "One committed delivery"})
        batch = manager.poll_event_subscription(scope, subscription.id)
        acknowledgement = batch.acknowledgement
        assert acknowledgement is not None

    def acknowledge(manager: WorkManager) -> EventConsumerPosition:
        return manager.acknowledge_event_batch(scope, subscription.id, acknowledgement)

    left, right = race(database, acknowledge, acknowledge)
    assert left.version == right.version == 2
    assert left.subscription_id == right.subscription_id == subscription.id
    assert left.stream_generation == right.stream_generation
    with open_work_manager(database) as manager:
        assert manager.get_subscription_position(scope, subscription.id).version == 2
        assert manager.poll_event_subscription(scope, subscription.id).events == ()


def test_concurrent_assessment_replacements_have_one_winner(tmp_path: Path) -> None:
    database = tmp_path / "work.sqlite"
    with open_work_manager(database) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        work = manager.create_work_item({"title": "Reviewed work"})
        criterion = manager.create_acceptance_criterion(
            scope, work.id, {"title": "Requirements verified"}, work.version
        )
        definition = manager.get_work_item(scope, work.id).definition_revision
        draft: AssessCriterion = {
            "work_item_id": work.id,
            "definition_revision": definition,
            "criterion_id": criterion.id,
            "criterion_revision": criterion.criterion_revision,
            "result": "inconclusive",
            "rationale": "Initial assessment",
            "expected_assessment_id": None,
        }
        before = manager.assess_acceptance_criterion(draft)

    def review(manager: WorkManager, explanation: str) -> CriterionAssessment | None:
        try:
            return manager.assess_acceptance_criterion(
                {
                    **draft,
                    "expected_assessment_id": before.id,
                    "rationale": explanation,
                }
            )
        except WorkManagerError as conflict:
            assert conflict.code is ErrorCode.ASSESSMENT_CONFLICT
            return None

    candidates = race(
        database,
        lambda manager: review(manager, "First review"),
        lambda manager: review(manager, "Second review"),
    )
    [winner] = [record for record in candidates if record is not None]
    with open_work_manager(database) as manager:
        assert manager.get_current_criterion_assessment(scope, criterion.id) == winner
        assert manager.get_criterion_assessment(scope, before.id) == before
        assert manager.list_criterion_assessments(scope).total == 2
