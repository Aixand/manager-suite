from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import TypeVar
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    AcceptanceCriterion,
    AcceptanceState,
    AssessCriterion,
    AssessOutcome,
    CriterionAssessment,
    Evidence,
    OutcomeAcceptance,
    RegisterEvidence,
    VerificationStatus,
    WorkDefinitionBaseline,
)
from work_manager.config import database_url
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.persistence.database import create_database_engine

T = TypeVar("T")


def race(
    database: Path,
    first: Callable[[WorkManager], T],
    second: Callable[[WorkManager], T],
) -> list[T | WorkManagerError]:
    barrier = Barrier(2)

    def run(callback: Callable[[WorkManager], T]) -> T | WorkManagerError:
        with open_work_manager(database) as service:
            barrier.wait(timeout=10)
            try:
                return callback(service)
            except WorkManagerError as error:
                return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(run, (first, second), timeout=20))


def batch_failure(failure: WorkManagerError, code: ErrorCode) -> None:
    assert (
        failure.code is ErrorCode.BATCH_OPERATION_FAILED and failure.details is not None
    )
    assert failure.details["index"] == 1 and failure.details["error_code"] == code.value


def test_batch_validation_idempotency_and_rollback(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "A"})
    other = manager.create_work_item({"title": "B"})
    first = manager.create_acceptance_criterion(scope, work.id, {"title": "First"}, 1)
    second = manager.create_acceptance_criterion(scope, work.id, {"title": "Second"}, 2)
    operator = manager.create_actor({"key": "qa", "name": "QA", "kind": "human"})
    result_input = {
        "work_item_id": work.id,
        "definition_revision": 3,
        "summary": "Delivered",
    }
    with pytest.raises(WorkManagerError) as bad_results:
        manager.bulk_record_work_results(
            scope,
            [
                {
                    "work_item_id": work.id,
                    "definition_revision": 3,
                    "summary": "Delivered",
                },
                {
                    "work_item_id": other.id,
                    "definition_revision": 4,
                    "summary": "Wrong revision",
                },
            ],
        )
    batch_failure(bad_results.value, ErrorCode.BASELINE_NOT_FOUND)
    assert manager.list_work_results(scope, work.id).total == 0
    results = manager.bulk_record_work_results(
        scope,
        [
            {"work_item_id": work.id, "definition_revision": 3, "summary": "Delivered"},
            {"work_item_id": other.id, "definition_revision": 1, "summary": "Other"},
        ],
        idempotency_key="results",
    )
    assert (
        manager.bulk_record_work_results(
            scope,
            [
                {
                    "work_item_id": work.id,
                    "definition_revision": 3,
                    "summary": "Delivered",
                },
                {
                    "work_item_id": other.id,
                    "definition_revision": 1,
                    "summary": "Other",
                },
            ],
            idempotency_key="results",
        )
        == results
    )
    assert results[0].summary == result_input["summary"]

    valid: RegisterEvidence = {
        "work_item_id": work.id,
        "definition_revision": 3,
        "kind": "test_result",
        "title": "Actual",
        "summary": "Works",
        "criterion_ids": [first.id, second.id],
    }
    time_before = manager.list_activity(scope).total
    with pytest.raises(WorkManagerError) as bad_evidence:
        manager.bulk_register_evidence(
            scope, [valid, {**valid, "definition_revision": 1}]
        )
    batch_failure(bad_evidence.value, ErrorCode.CRITERION_NOT_IN_BASELINE)
    assert manager.list_work_evidence(scope, work.id).total == 0
    assert manager.list_activity(scope).total == time_before
    evidence_batch: list[RegisterEvidence] = [
        valid,
        {
            "work_item_id": other.id,
            "definition_revision": 1,
            "kind": "observation",
            "title": "Other",
            "summary": "Observed",
        },
    ]
    evidence = manager.bulk_register_evidence(
        scope, evidence_batch, {"actor_id": operator.id}, idempotency_key="evidence"
    )
    assert (
        manager.bulk_register_evidence(
            scope,
            evidence_batch,
            {"actor_id": operator.id},
            idempotency_key="evidence",
        )
        == evidence
    )
    assert all(value.recorded_by == operator.id for value in evidence)
    criterion: AssessCriterion = {
        "work_item_id": work.id,
        "definition_revision": 3,
        "criterion_id": first.id,
        "criterion_revision": first.criterion_revision,
        "result": "satisfied",
        "rationale": "Applicable report",
        "evidence_ids": [evidence[0].id],
        "expected_assessment_id": None,
    }
    with pytest.raises(WorkManagerError) as duplicate:
        manager.bulk_assess_acceptance_criteria(scope, [criterion, criterion])
    batch_failure(duplicate.value, ErrorCode.ASSESSMENT_CONFLICT)
    with pytest.raises(WorkManagerError) as bad_claims:
        manager.bulk_assess_acceptance_criteria(
            scope,
            [
                criterion,
                {
                    **criterion,
                    "criterion_id": second.id,
                    "evidence_ids": [evidence[1].id],
                },
            ],
        )
    batch_failure(bad_claims.value, ErrorCode.EVIDENCE_NOT_APPLICABLE)
    assert manager.list_criterion_assessments(scope).total == 0
    batch: list[AssessCriterion] = [criterion, {**criterion, "criterion_id": second.id}]
    claims = manager.bulk_assess_acceptance_criteria(
        scope, batch, idempotency_key="criteria"
    )
    assert (
        manager.bulk_assess_acceptance_criteria(
            scope, batch, idempotency_key="criteria"
        )
        == claims
    )
    outcomes: list[AssessOutcome] = [
        {
            "work_item_id": work.id,
            "definition_revision": 3,
            "result": "achieved",
            "rationale": "Checks passed",
            "expected_assessment_id": None,
        },
        {
            "work_item_id": other.id,
            "definition_revision": 1,
            "result": "achieved",
            "rationale": "Observed",
            "expected_assessment_id": None,
            "evidence_ids": [evidence[1].id],
        },
    ]
    with pytest.raises(WorkManagerError) as bad_outcomes:
        manager.bulk_assess_work_outcomes(
            scope, [outcomes[0], {**outcomes[1], "evidence_ids": []}]
        )
    batch_failure(bad_outcomes.value, ErrorCode.ASSESSMENT_EVIDENCE_REQUIRED)
    assert manager.list_outcome_assessments(scope).total == 0
    recorded = manager.bulk_assess_work_outcomes(
        scope, outcomes, idempotency_key="outcomes"
    )
    assert (
        manager.bulk_assess_work_outcomes(scope, outcomes, idempotency_key="outcomes")
        == recorded
    )
    assert (
        manager.get_work_verification_status(scope, work.id)
        is VerificationStatus.VERIFIED
    )


def test_competing_baseline_capture_and_criterion_edits(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Concurrent"})
    results = race(
        database,
        lambda service: service.capture_work_definition_baseline(scope, item.id, 1),
        lambda service: service.capture_work_definition_baseline(scope, item.id, 1),
    )
    assert all(isinstance(value, WorkDefinitionBaseline) for value in results)
    assert results[0] == results[1]
    assert manager.list_work_definition_baselines(scope, item.id).total == 1
    competing = race(
        database,
        lambda service: service.create_acceptance_criterion(
            scope, item.id, {"title": "First"}, 1
        ),
        lambda service: service.create_acceptance_criterion(
            scope, item.id, {"title": "Second"}, 1
        ),
    )
    assert (
        len([value for value in competing if isinstance(value, AcceptanceCriterion)])
        == 1
    )
    [failed] = [value for value in competing if isinstance(value, WorkManagerError)]
    assert failed.code is ErrorCode.DEFINITION_REVISION_MISMATCH
    assert manager.get_work_item(scope, item.id).definition_revision == 2
    assert manager.list_work_definition_baselines(scope, item.id).total == 2
    assert len(manager.get_work_definition_baseline(scope, item.id, 2).criteria) == 1


def test_concurrent_assessment_and_acceptance_invalidation(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Concurrent assessments"})
    criterion = manager.create_acceptance_criterion(scope, work.id, {"title": "A"}, 1)
    evidence = manager.register_evidence(
        {
            "work_item_id": work.id,
            "definition_revision": 2,
            "kind": "test_result",
            "title": "Artifact",
            "summary": "Works",
            "criterion_ids": [criterion.id],
        }
    )
    command_data: AssessCriterion = {
        "work_item_id": work.id,
        "definition_revision": 2,
        "criterion_id": criterion.id,
        "criterion_revision": criterion.criterion_revision,
        "result": "satisfied",
        "evidence_ids": [evidence.id],
        "rationale": "Recorded observation",
        "expected_assessment_id": None,
    }
    records = race(
        database,
        lambda service: service.assess_acceptance_criterion(command_data),
        lambda service: service.assess_acceptance_criterion(command_data),
    )
    [recorded] = [value for value in records if isinstance(value, CriterionAssessment)]
    [failed] = [value for value in records if isinstance(value, WorkManagerError)]
    assert failed.code is ErrorCode.ASSESSMENT_CONFLICT
    assert manager.get_current_criterion_assessment(scope, criterion.id) == recorded
    assert manager.list_criterion_assessments(scope).total == 1
    assessment = manager.assess_work_outcome(
        {
            "work_item_id": work.id,
            "definition_revision": 2,
            "result": "achieved",
            "rationale": "Recorded evaluation",
            "expected_assessment_id": None,
        }
    )
    outcomes = race(
        database,
        lambda service: service.accept_work_outcome(
            scope,
            work.id,
            {
                "definition_revision": 2,
                "outcome_assessment_id": assessment.id,
                "expected_acceptance_id": None,
            },
        ),
        lambda service: service.invalidate_evidence(
            scope, evidence.id, evidence.version, reason="Contaminated evidence"
        ),
    )
    assert isinstance(outcomes[1], Evidence)
    assert (
        manager.get_work_verification_status(scope, work.id) is VerificationStatus.STALE
    )
    if isinstance(outcomes[0], OutcomeAcceptance):
        assert (
            manager.get_current_outcome_acceptance(scope, work.id).state
            is AcceptanceState.STALE
        )
        assert manager.list_outcome_acceptance_history(scope, work.id).items == [
            outcomes[0]
        ]
    else:
        assert isinstance(outcomes[0], WorkManagerError)
        assert outcomes[0].code is ErrorCode.OUTCOME_NOT_VERIFIED
        assert manager.list_outcome_acceptance_history(scope, work.id).total == 0


def test_immutable_storage_and_activity_failure_rollback(
    manager: WorkManager, database: Path
) -> None:
    defaults = manager.initialize_storage().defaults
    scope = defaults.workspace_id
    item = manager.create_work_item({"title": "Target"})
    first = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Criterion"}, 1
    )
    stable = manager.get_work_item(scope, item.id)
    evidence = manager.register_evidence(
        {
            "work_item_id": item.id,
            "definition_revision": 2,
            "kind": "observation",
            "title": "Original",
            "summary": "Observation",
            "criterion_ids": [first.id],
        }
    )
    positive = manager.assess_acceptance_criterion(
        {
            "work_item_id": item.id,
            "definition_revision": 2,
            "criterion_id": first.id,
            "criterion_revision": 1,
            "result": "satisfied",
            "rationale": "Observed",
            "evidence_ids": [evidence.id],
            "expected_assessment_id": None,
        }
    )
    manager.assess_work_outcome(
        {
            "work_item_id": item.id,
            "definition_revision": 2,
            "result": "achieved",
            "rationale": "Satisfied",
            "expected_assessment_id": None,
        }
    )
    accepted = manager.accept_work_outcome(
        scope,
        item.id,
        {
            "definition_revision": 2,
            "expected_acceptance_id": None,
        },
    )
    outstanding = manager.list_activity(scope).total
    engine = create_database_engine(database_url(database))
    try:
        for statement, args in (
            (
                "UPDATE work_definition_baselines SET title = 'edited' "
                "WHERE work_item_id = ?",
                (item.id.hex,),
            ),
            (
                "UPDATE baseline_criteria SET title = 'edited' WHERE criterion_id = ?",
                (first.id.hex,),
            ),
            ("UPDATE evidence SET title = 'edited' WHERE id = ?", (evidence.id.hex,)),
            ("DELETE FROM outcome_evaluations WHERE id = ?", (positive.id.hex,)),
            (
                "UPDATE outcome_acceptances SET reason = 'edited' WHERE id = ?",
                (accepted.id.hex,),
            ),
        ):
            with pytest.raises(IntegrityError, match="immutable"), engine.begin() as db:
                db.exec_driver_sql(statement, args)
        with engine.begin() as db:
            db.exec_driver_sql("""
                CREATE TRIGGER deny_outcome_activity BEFORE INSERT ON activity_events
                WHEN NEW.event_type = 'acceptance_criterion.updated'
                BEGIN SELECT RAISE(ABORT, 'test stops activity'); END
            """)
        with pytest.raises(WorkManagerError) as failure:
            manager.update_acceptance_criterion(
                scope,
                first.id,
                {"title": "Rollback"},
                first.version,
                stable.definition_revision,
            )
        assert failure.value.code is ErrorCode.PERSISTENCE_ERROR
        assert manager.get_work_item(scope, item.id) == stable
        assert manager.get_acceptance_criterion(scope, first.id) == first
        assert manager.list_work_definition_baselines(scope, item.id).total == 2
        assert manager.list_activity(scope).total == outstanding
        assert manager.get_current_outcome_acceptance(scope, item.id).record == accepted
    finally:
        engine.dispose()


def test_migration_captures_only_known_definition_and_restart(
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = database_url(database)
    monkeypatch.setenv("WORK_MANAGER_DATABASE_URL", url.render_as_string())
    config = Config()
    config.set_main_option("script_location", "work_manager.persistence:migrations")
    command.upgrade(config, "0001")
    scope, item, activity = uuid4(), uuid4(), uuid4()
    legacy_at = "2025-07-10 12:00:00.000000"
    engine = create_database_engine(url)
    try:
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO workspaces VALUES (?, 'Existing', ?)",
                (scope.hex, legacy_at),
            )
            db.exec_driver_sql(
                """
                INSERT INTO work_items
                    (id, workspace_id, title, kind, status, description, created_at)
                VALUES (?, ?, 'Completed before outcomes',
                        'TASK', 'COMPLETED', 'Body', ?)
            """,
                (item.hex, scope.hex, legacy_at),
            )
        command.upgrade(config, "0009")
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO installation VALUES (1, ?)", (scope.hex,))
            actor = db.exec_driver_sql(
                "SELECT system_actor_id FROM workspace_defaults WHERE workspace_id = ?",
                (scope.hex,),
            ).scalar_one()
            db.exec_driver_sql(
                """
                UPDATE work_items SET definition_revision=7, version=8,
                    expected_outcome='Original definition'
                WHERE id = ?
            """,
                (item.hex,),
            )
            db.exec_driver_sql(
                """
                INSERT INTO activity_events
                    (id, workspace_id, target_kind, target_id, target_work_item_id,
                     actor_id, occurred_at, event_type, changes)
                VALUES (?, ?, 'work_item', ?, ?, ?, ?, 'work_item.completed', '{}')
            """,
                (activity.hex, scope.hex, item.hex, item.hex, actor, legacy_at),
            )
        with open_work_manager(database) as upgraded:
            assert not upgraded.initialize_storage().created
            assert upgraded.list_completed_unverified_work(scope).items[0].id == item
            [baseline] = upgraded.list_work_definition_baselines(scope, item).items
            assert baseline.definition_revision == 7 and baseline.captured_by is None
            assert baseline.definition.expected_outcome == "Original definition"
            assert baseline.criteria == () and baseline.definition.description == "Body"
            assert upgraded.list_activity(scope).items[0].id == activity
            assert upgraded.list_activity(scope).items[0].operation_id is None
            ref = ResourceRef(ResourceKind.WORK_ITEM, item)
            known = upgraded.get_resource_at_version(scope, ref, 8)
            assert (
                known.coverage.earliest_available_version == 8
                and not known.coverage.complete
            )
            assert known.revision.recorded_by is None
            assert upgraded.list_work_definition_revisions(scope, item).total == 1
            with pytest.raises(WorkManagerError) as gap:
                upgraded.get_resource_as_of(
                    scope, ref, known.coverage.created_at or known.revision.recorded_at
                )
            assert gap.value.code is ErrorCode.HISTORICAL_STATE_UNAVAILABLE
            assert gap.value.details is not None
            assert gap.value.details["reason"] == "history_unavailable"
            qualified = upgraded.check_history_integrity(scope)
            assert qualified.valid and qualified.incomplete_resource_count > 0
            with pytest.raises(WorkManagerError) as unknown:
                upgraded.get_work_definition_baseline(scope, item, 6)
            assert unknown.value.code is ErrorCode.BASELINE_NOT_FOUND
            evidence = upgraded.register_evidence(
                {
                    "work_item_id": item,
                    "definition_revision": 7,
                    "kind": "observation",
                    "title": "Late review",
                    "summary": "Looked good",
                }
            )
            outcome = upgraded.assess_work_outcome(
                {
                    "work_item_id": item,
                    "definition_revision": 7,
                    "result": "achieved",
                    "rationale": "Recorded result",
                    "evidence_ids": [evidence.id],
                    "expected_assessment_id": None,
                }
            )
            accepted = upgraded.accept_work_outcome(
                scope,
                item,
                {
                    "definition_revision": 7,
                    "expected_acceptance_id": None,
                },
            )
        with open_work_manager(database) as restarted:
            assert not restarted.initialize_storage().created
            assert restarted.get_outcome_assessment(scope, outcome.id) == outcome
            assert (
                restarted.get_current_outcome_acceptance(scope, item).record == accepted
            )
            assert restarted.get_work_definition_baseline(scope, item) == baseline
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
