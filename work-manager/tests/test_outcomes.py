from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

from work_manager import ErrorCode, WorkManager, WorkManagerError, schema
from work_manager.application import (
    AcceptanceDecision,
    AcceptanceState,
    AssessCriterion,
    AssessOutcome,
    DiagnosticKind,
    EvidenceState,
    OutcomeWorkQueryInput,
    RegisterEvidence,
    VerificationStatus,
    export_evidence,
    export_evidence_invalidation_impact,
    export_outcome_context,
    export_verification_change_impact,
    export_work_definition,
)
from work_manager.core.shared import ActivityType

AT = datetime(2027, 8, 5, 12, tzinfo=UTC)


@contextmanager
def rejects(code: ErrorCode) -> Generator[None, None, None]:
    with pytest.raises(WorkManagerError) as failure:
        yield
    assert failure.value.code is code


def test_material_definition_history_and_criterion_versions(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.quick_capture({"content": "Original capture"})
    assert item.expected_outcome is None
    first = manager.get_work_definition_baseline(scope, item.id)
    assert first.definition.expected_outcome is None and first.criteria == ()
    set_outcome = manager.set_expected_outcome(
        scope, item.id, "## Faster checks\n", item.version
    )
    assert set_outcome.definition_revision == 2
    assert set_outcome.provenance.original_content == item.provenance.original_content
    required = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Pass all checks"}, 2
    )
    optional = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Extra checks", "required": False}, 3
    )
    assert manager.get_work_item(scope, item.id).definition_revision == 4
    assert manager.get_work_item(scope, item.id).version == set_outcome.version + 2
    ranked = manager.reorder_acceptance_criterion(
        scope, optional.id, optional.version, 4, before_id=required.id
    )
    assert (
        ranked.version == optional.version + 1
        and ranked.criterion_revision == optional.criterion_revision
    )
    assert manager.list_acceptance_criteria(scope, item.id).items == [ranked, required]
    metadata = manager.update_acceptance_criterion(
        scope,
        required.id,
        {"metadata": {"tag": "core"}},
        required.version,
        4,
    )
    assert (
        metadata.version == required.version + 1
        and metadata.criterion_revision == required.criterion_revision
    )
    assert manager.get_work_item(scope, item.id).definition_revision == 4
    before = manager.list_activity(scope).total
    assert (
        manager.update_acceptance_criterion(scope, metadata.id, {}, metadata.version, 4)
        == metadata
    )
    assert manager.list_activity(scope).total == before

    with rejects(ErrorCode.DEFINITION_REVISION_MISMATCH):
        manager.update_acceptance_criterion(
            scope, metadata.id, {"title": "Wrong"}, metadata.version, 3
        )
    improved = manager.update_acceptance_criterion(
        scope,
        metadata.id,
        {"description": "Checks pass under load"},
        metadata.version,
        4,
    )
    assert improved.id == required.id and improved.criterion_revision == 2
    assert manager.get_work_item(scope, item.id).definition_revision == 5
    removed = manager.remove_acceptance_criterion(
        scope, improved.id, improved.version, 5
    )
    assert removed.removed_at is not None and removed.criterion_revision == 3
    assert manager.list_acceptance_criteria(scope, item.id).items == [ranked]
    assert manager.list_acceptance_criteria(
        scope, item.id, {"removal_state": "only"}
    ).items == [removed]
    with rejects(ErrorCode.ACCEPTANCE_CRITERION_NOT_FOUND):
        manager.get_acceptance_criterion(scope, removed.id)
    restored = manager.restore_acceptance_criterion(
        scope, removed.id, removed.version, 6
    )
    assert restored.id == improved.id and restored.criterion_revision == 4
    assert (
        manager.get_work_definition_baseline(scope, item.id, 6).criteria[0].criterion_id
        == optional.id
    )
    assert manager.get_work_definition_baseline(scope, item.id, 1) == first
    older = manager.get_work_definition_baseline(scope, item.id, 3)
    assert (
        older.criteria[0].description == ""
        and older.criteria[0].criterion_revision == 1
    )
    assert manager.list_work_definition_baselines(scope, item.id).total == 7
    assert (
        export_work_definition(manager.get_work_definition(scope, item.id))[
            "definition_revision"
        ]
        == 7
    )

    current = manager.get_work_item(scope, item.id)
    done = manager.complete_work_item(scope, item.id, current.version)
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.remove_acceptance_criterion(
            scope, restored.id, restored.version, done.definition_revision
        )
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.clear_expected_outcome(scope, item.id, done.version)
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.NOT_ASSESSED
    )
    reopened = manager.reopen_work_item(
        scope, item.id, done.version, reason="New requirement"
    )
    assert reopened.definition_revision == done.definition_revision
    cleared = manager.clear_expected_outcome(scope, item.id, reopened.version)
    assert cleared.expected_outcome is None and cleared.definition_revision == 8
    assert (
        manager.get_work_definition_baseline(
            scope, item.id, 7
        ).definition.expected_outcome
        == "## Faster checks\n"
    )


def test_recorded_results_and_explicit_evidence_associations(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Work"})
    criterion = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Criterion"}, 1
    )
    result = manager.record_work_result(
        {
            "work_item_id": item.id,
            "definition_revision": 2,
            "summary": "Partial",
            "limitations": ["One test pending"],
        },
        idempotency_key="result",
    )
    assert manager.get_latest_work_result(scope, item.id) == result
    entry: RegisterEvidence = {
        "work_item_id": item.id,
        "definition_revision": 2,
        "kind": "test_result",
        "title": "Report",
        "claim": "contradictory",
        "criterion_ids": [criterion.id],
        "observed_at": AT,
        "work_result_id": result.id,
        "references": [
            {
                "uri": "file:///unavailable/report.xml",
                "kind": "file",
                "content_hash": "sha256:example",
            }
        ],
    }
    failure = manager.register_evidence(entry, idempotency_key="report")
    assert manager.register_evidence(entry, idempotency_key="report") == failure
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.NOT_ASSESSED
    )
    assert manager.get_evidence_applicability(
        scope, failure.id, criterion_id=criterion.id
    ).applicable
    assert manager.list_criterion_evidence(scope, criterion.id).items == [failure]
    assert manager.list_evidence(
        scope, {"recorded_by": failure.recorded_by, "observed_from": AT}
    ).items == [failure]
    assert (
        manager.list_evidence(scope, {"observed_from": AT + timedelta(seconds=1)}).total
        == 0
    )
    assert (
        export_evidence(failure)["references"][0].get("content_hash")
        == "sha256:example"
    )
    with rejects(ErrorCode.BASELINE_NOT_FOUND):
        manager.register_evidence({**entry, "definition_revision": 91})
    with rejects(ErrorCode.CRITERION_NOT_IN_BASELINE):
        manager.register_evidence({**entry, "definition_revision": 1})
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.register_evidence(
            cast(RegisterEvidence, {**entry, "kind": "unsupported"})
        )
    with rejects(ErrorCode.INVALID_EXTERNAL_REFERENCE):
        manager.register_evidence(
            {
                **entry,
                "references": [{"uri": "https://username:password@example.org/file"}],
            }
        )
    remote = manager.create_workspace({"name": "Elsewhere"})
    with rejects(ErrorCode.EVIDENCE_NOT_FOUND):
        manager.get_evidence(remote.id, failure.id)

    initial = manager.get_work_item(scope, item.id)
    updated = manager.set_expected_outcome(
        scope, item.id, "New target", initial.version
    )
    assert manager.list_applicable_evidence(scope, item.id).total == 0
    assert manager.list_historical_evidence(scope, item.id).items == [failure]
    assert (
        manager.register_evidence(
            {**entry, "title": "Another historical report"}
        ).definition_revision
        == 2
    )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.reassociate_evidence(
            scope, failure.id, {"definition_revision": 3}, failure.version
        )
    new = manager.reassociate_evidence(
        scope,
        failure.id,
        {
            "definition_revision": 3,
            "criterion_ids": [criterion.id],
            "reason": "Reviewed for new target",
        },
        failure.version,
    )
    current = manager.list_applicable_evidence(scope, item.id).items
    assert (
        current[0].association == new and current[0].evidence.definition_revision == 2
    )
    assert failure in manager.list_historical_evidence(scope, item.id).items
    context = manager.get_work_outcome_context(scope, item.id)
    assert context.applicable_evidence.total == 1
    assert context.historical_evidence.total == 1
    assert failure not in context.historical_evidence.items
    assert manager.get_evidence(scope, failure.id) == failure
    withdrawn = manager.withdraw_evidence(
        scope, failure.id, failure.version, reason="Obsolete report"
    )
    assert withdrawn.status is EvidenceState.WITHDRAWN
    assert manager.list_applicable_evidence(scope, item.id).total == 0
    assert not manager.get_evidence_applicability(scope, failure.id).applicable
    invalid = manager.invalidate_evidence(
        scope, withdrawn.id, withdrawn.version, reason="Invalid fixture"
    )
    assert (
        invalid.version == failure.version + 2
        and invalid.status is EvidenceState.INVALIDATED
    )
    with rejects(ErrorCode.EVIDENCE_NOT_APPLICABLE):
        manager.reassociate_evidence(
            scope,
            invalid.id,
            {"definition_revision": 3, "reason": "Invalid"},
            invalid.version,
        )
    corrected = manager.register_evidence(
        {
            "work_item_id": item.id,
            "definition_revision": 3,
            "kind": "inspection",
            "title": "Corrected",
            "summary": "Fresh observation",
            "replaces_evidence_id": invalid.id,
        }
    )
    assert corrected.replaces_evidence_id == invalid.id and corrected.id != invalid.id
    replacement = manager.supersede_work_result(
        scope,
        result.id,
        {
            "work_item_id": item.id,
            "definition_revision": 3,
            "summary": "Replacement",
        },
        reason="New result",
    )
    assert replacement.supersedes_id == result.id
    assert manager.get_latest_work_result(scope, item.id) == replacement
    assert manager.get_work_result(scope, result.id) == result
    assert manager.list_work_results(scope, item.id).total == 2
    assert manager.get_work_item(scope, item.id) == updated


def test_assessment_verification_precedence_and_replacement(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Outcome"})
    first = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Required"}, 1
    )
    optional = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Optional", "required": False}, 2
    )
    result = manager.record_work_result(
        {"work_item_id": item.id, "definition_revision": 3, "summary": "Implementation"}
    )
    cmd: AssessCriterion = {
        "work_item_id": item.id,
        "definition_revision": 3,
        "criterion_id": first.id,
        "criterion_revision": first.criterion_revision,
        "result": "satisfied",
        "rationale": "Reviewed",
        "expected_assessment_id": None,
    }
    overall: AssessOutcome = {
        "work_item_id": item.id,
        "definition_revision": 3,
        "result": "achieved",
        "rationale": "Reviewed",
        "expected_assessment_id": None,
        "work_result_id": result.id,
    }
    with rejects(ErrorCode.REQUIRED_CRITERIA_UNSATISFIED):
        manager.assess_work_outcome(overall)
    with rejects(ErrorCode.REQUIRED_CRITERION_NOT_APPLICABLE):
        manager.assess_acceptance_criterion({**cmd, "result": "not_applicable"})
    with rejects(ErrorCode.ASSESSMENT_EVIDENCE_REQUIRED):
        manager.assess_acceptance_criterion(cmd)
    contrary = manager.register_evidence(
        {
            "work_item_id": item.id,
            "definition_revision": 3,
            "criterion_ids": [first.id],
            "kind": "test_result",
            "claim": "contradictory",
            "title": "Fail",
            "content": "Negative outcome",
        }
    )
    with rejects(ErrorCode.ASSESSMENT_EVIDENCE_REQUIRED):
        manager.assess_acceptance_criterion({**cmd, "evidence_ids": [contrary.id]})
    uncertain = manager.assess_acceptance_criterion({**cmd, "result": "inconclusive"})
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.INCONCLUSIVE
    )
    negative = manager.assess_acceptance_criterion(
        {
            **cmd,
            "result": "unsatisfied",
            "evidence_ids": [contrary.id],
            "expected_assessment_id": uncertain.id,
        }
    )
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.FAILED
    )
    with rejects(ErrorCode.ASSESSMENT_CONFLICT):
        manager.assess_acceptance_criterion(
            {**cmd, "result": "inconclusive", "expected_assessment_id": uncertain.id}
        )
    optional_cmd: AssessCriterion = {
        **cmd,
        "criterion_id": optional.id,
        "criterion_revision": optional.criterion_revision,
    }
    waived = manager.assess_acceptance_criterion(
        {**optional_cmd, "result": "not_applicable"}
    )
    incomplete_optional = manager.assess_acceptance_criterion(
        {
            **optional_cmd,
            "result": "unsatisfied",
            "expected_assessment_id": waived.id,
        }
    )
    supporting = manager.register_evidence(
        {
            "work_item_id": item.id,
            "definition_revision": 3,
            "criterion_ids": [first.id, optional.id],
            "kind": "attestation",
            "title": "Attester",
            "summary": "Works",
            "work_result_id": result.id,
        }
    )
    assert manager.list_criterion_evidence(scope, optional.id).items == [supporting]
    success = manager.assess_acceptance_criterion(
        {
            **cmd,
            "evidence_ids": [supporting.id],
            "expected_assessment_id": negative.id,
        }
    )
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.PARTIAL
    )
    achieved = manager.assess_work_outcome(overall)
    assert set(achieved.criterion_assessment_ids) == {
        success.id,
        incomplete_optional.id,
    }
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.VERIFIED
    )
    verified_summary = manager.get_verification_summary(scope, item.id)
    assert verified_summary.satisfied_required_count == 1
    assert DiagnosticKind.CRITERION_UNSATISFIED in {
        note.kind for note in verified_summary.diagnostics
    }
    assert (
        manager.list_criterion_assessments(scope, {"criterion_id": first.id}).total == 3
    )
    assert manager.get_criterion_assessment(scope, uncertain.id) == uncertain
    assert manager.get_current_criterion_assessment(scope, first.id) == success
    accepted = manager.accept_work_outcome(
        scope,
        item.id,
        {
            "definition_revision": 3,
            "expected_acceptance_id": None,
            "outcome_assessment_id": achieved.id,
        },
    )
    assert manager.get_current_outcome_acceptance(scope, item.id).record == accepted
    corrected = manager.assess_acceptance_criterion(
        {
            **cmd,
            "result": "unsatisfied",
            "expected_assessment_id": success.id,
        }
    )
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.FAILED
    )
    assert (
        manager.get_current_outcome_acceptance(scope, item.id).state
        is AcceptanceState.STALE
    )
    assert corrected.id != success.id
    assert DiagnosticKind.CRITERION_ASSESSMENT_REPLACED in {
        value.kind
        for value in manager.get_assessment_applicability(
            scope, achieved.id
        ).diagnostics
    }
    assert manager.get_outcome_assessment(scope, achieved.id) == achieved
    assert manager.list_work_requiring_reassessment(scope).total == 1
    assert manager.list_stale_assessments(scope, work_item_id=item.id).total >= 3


def test_acceptance_exceptions_and_lifecycle_independence(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    parent = manager.create_work_item({"title": "Project"})
    child = manager.create_child_work_item(scope, parent.id, {"title": "Child"})
    prerequisite = manager.create_work_item({"title": "Prerequisite"})
    manager.add_dependency(scope, child.id, prerequisite.id)
    child_result = manager.record_work_result(
        {"work_item_id": child.id, "definition_revision": 1, "summary": "Delivered"}
    )
    child_evidence = manager.register_evidence(
        {
            "work_item_id": child.id,
            "definition_revision": 1,
            "kind": "artifact",
            "title": "Artifact",
            "summary": "Recorded",
            "work_result_id": child_result.id,
        }
    )
    child_assessment = manager.assess_work_outcome(
        {
            "work_item_id": child.id,
            "definition_revision": 1,
            "result": "achieved",
            "rationale": "Confirmed",
            "work_result_id": child_result.id,
            "evidence_ids": [child_evidence.id],
            "expected_assessment_id": None,
        }
    )
    assert manager.list_verified_work(
        scope, {"lifecycle_category": "pending", "dependency_inconsistent": True}
    ).items == [child]
    assert (
        manager.get_child_verification_summary(scope, parent.id).by_verification[
            VerificationStatus.VERIFIED
        ]
        == 1
    )
    assert (
        manager.get_descendant_verification_summary(
            scope, parent.id
        ).parent_verification
        is VerificationStatus.NOT_ASSESSED
    )
    assert manager.get_project_outcome_summary(scope, parent.id).total == 2
    collection = manager.create_collection({"name": "Review scope", "kind": "release"})
    manager.add_collection_member(scope, collection.id, parent.id)
    manager.add_collection_member(scope, collection.id, child.id)
    filters: OutcomeWorkQueryInput = {
        "ancestor_id": parent.id,
        "collection_id": collection.id,
        "type_key": "task",
        "lifecycle_category": "pending",
        "verification_status": "verified",
        "evidence_kind": "artifact",
        "missing_criteria": True,
        "missing_evidence": False,
    }
    assert manager.list_work_requiring_acceptance(scope, filters).items == [child]
    assert manager.get_workspace_outcome_summary(scope, filters).total == 1
    collection_summary = manager.get_collection_outcome_summary(scope, collection.id)
    assert collection_summary.total == 2
    assert collection_summary.by_verification[VerificationStatus.VERIFIED] == 1
    assert (
        manager.get_work_verification_status(scope, parent.id)
        is VerificationStatus.NOT_ASSESSED
    )
    assert not manager.get_dependency_readiness(scope, child.id).ready

    parent_evidence = manager.register_evidence(
        {
            "work_item_id": parent.id,
            "definition_revision": 1,
            "kind": "review",
            "title": "Parent evaluation input",
            "summary": "Child fixture",
            "supporting_evidence_ids": [child_evidence.id],
            "supporting_result_ids": [child_result.id],
        }
    )
    assert parent_evidence.supporting_evidence_ids == (child_evidence.id,)
    assert (
        manager.get_work_verification_status(scope, parent.id)
        is VerificationStatus.NOT_ASSESSED
    )
    with rejects(ErrorCode.OUTCOME_NOT_VERIFIED):
        manager.accept_work_outcome(
            scope, parent.id, {"definition_revision": 1, "expected_acceptance_id": None}
        )
    with rejects(ErrorCode.ACCEPTANCE_EXCEPTION_REASON_REQUIRED):
        manager.accept_work_outcome_with_exception(
            scope, parent.id, {"definition_revision": 1, "expected_acceptance_id": None}
        )
    exception = manager.accept_work_outcome_with_exception(
        scope,
        parent.id,
        {
            "definition_revision": 1,
            "expected_acceptance_id": None,
            "reason": "Accept limited scope",
        },
    )
    assert (
        exception.exception is not None
        and exception.exception.status is VerificationStatus.NOT_ASSESSED
    )
    assert manager.list_unverified_work(
        scope, {"has_acceptance_exception": True}
    ).items == [parent]
    assert manager.get_work_item(scope, parent.id) == parent
    with rejects(ErrorCode.INVALID_OUTCOME_ACCEPTANCE):
        manager.withdraw_outcome_acceptance(scope, parent.id, exception.id)
    withdrawn = manager.withdraw_outcome_acceptance(
        scope, parent.id, exception.id, reason="Changed requirements"
    )
    assert withdrawn.decision is AcceptanceDecision.WITHDRAWN
    assert (
        manager.get_current_outcome_acceptance(scope, parent.id).state
        is AcceptanceState.STALE
    )
    with rejects(ErrorCode.INVALID_OUTCOME_ACCEPTANCE):
        manager.reject_work_outcome(
            scope,
            parent.id,
            {"definition_revision": 1, "expected_acceptance_id": withdrawn.id},
        )
    rejected = manager.reject_work_outcome(
        scope,
        parent.id,
        {
            "definition_revision": 1,
            "expected_acceptance_id": withdrawn.id,
            "reason": "Unmet outcome",
        },
    )
    assert manager.list_rejected_outcomes(scope).items == [parent]
    assert manager.list_outcome_acceptance_history(scope, parent.id).items == [
        rejected,
        withdrawn,
        exception,
    ]

    provider = manager.complete_work_item(scope, prerequisite.id, prerequisite.version)
    assert manager.get_dependency_readiness(scope, child.id).ready
    done = manager.complete_work_item(scope, parent.id, parent.version)
    assert {
        value.id for value in manager.list_completed_unverified_work(scope).items
    } == {done.id, provider.id}
    assert manager.list_rejected_outcomes(
        scope, {"lifecycle_category": "completed"}
    ).items == [done]
    late = manager.register_evidence(
        {
            "work_item_id": parent.id,
            "definition_revision": 1,
            "kind": "measurement",
            "title": "Measured later",
            "summary": "Pass",
        }
    )
    assert late.definition_revision == done.definition_revision
    assert manager.get_work_item(scope, parent.id) == done
    assert (
        manager.get_outcome_assessment(scope, child_assessment.id) == child_assessment
    )
    assert export_outcome_context(
        manager.get_work_outcome_context(scope, parent.id, {"limit": 1})
    )["truncated"]


def test_exception_preserves_unresolved_criteria(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Limited validation"})
    criterion = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Run integration tests"}, 1
    )
    command: AssessOutcome = {
        "work_item_id": item.id,
        "definition_revision": 2,
        "result": "partially_achieved",
        "rationale": "Unit checks passed. Integration checks are outstanding.",
        "expected_assessment_id": None,
    }
    assessment = manager.assess_work_outcome(command)
    before = manager.get_verification_summary(scope, item.id)
    assert before.status is VerificationStatus.PARTIAL
    assert before.unassessed_required_count == 1
    assert any(
        diagnostic.kind is DiagnosticKind.CRITERION_UNASSESSED
        and diagnostic.criterion_id == criterion.id
        for diagnostic in before.diagnostics
    )
    accepted = manager.accept_work_outcome_with_exception(
        scope,
        item.id,
        {
            "definition_revision": 2,
            "expected_acceptance_id": None,
            "reason": "Release the internal preview before integration checks.",
        },
    )
    assert accepted.exception == before
    assert manager.get_verification_summary(scope, item.id) == before
    context = manager.get_work_outcome_context(scope, item.id, {"limit": 1})
    assert context.outcome_assessment == assessment
    assert context.stale_outcome_assessment is None
    refused = manager.assess_work_outcome(
        {
            **command,
            "result": "not_achieved",
            "rationale": "Integration failed",
            "expected_assessment_id": assessment.id,
        }
    )
    assert refused.previous_assessment_id == assessment.id
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.FAILED
    )
    assert (
        manager.get_current_outcome_acceptance(scope, item.id).state
        is AcceptanceState.STALE
    )
    assert manager.list_outcome_acceptance_history(scope, item.id).items == [accepted]


def test_staleness_follows_evidence_result_and_definition(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "A"})
    result = manager.record_work_result(
        {"work_item_id": item.id, "definition_revision": 1, "summary": "Delivered"}
    )
    evidence = manager.register_evidence(
        {
            "work_item_id": item.id,
            "definition_revision": 1,
            "kind": "review",
            "title": "Reviewed",
            "summary": "Looks good",
            "work_result_id": result.id,
        }
    )
    command: AssessOutcome = {
        "work_item_id": item.id,
        "definition_revision": 1,
        "result": "achieved",
        "rationale": "Observed",
        "work_result_id": result.id,
        "evidence_ids": [evidence.id],
        "expected_assessment_id": None,
    }
    assessed = manager.assess_work_outcome(command)
    accepted = manager.accept_work_outcome(
        scope,
        item.id,
        {
            "definition_revision": 1,
            "expected_acceptance_id": None,
            "outcome_assessment_id": assessed.id,
        },
    )
    invalidated = manager.invalidate_evidence(
        scope, evidence.id, evidence.version, reason="Incorrect specimen"
    )
    assert invalidated.status is EvidenceState.INVALIDATED
    impact = manager.get_evidence_invalidation_impact(scope, evidence.id)
    assert impact.acceptances.items == [accepted]
    assert impact.verification.status is VerificationStatus.STALE
    assert DiagnosticKind.EVIDENCE_INVALIDATED in {
        diagnostic.kind for diagnostic in impact.assessments.items[0].diagnostics
    }
    assert export_evidence_invalidation_impact(impact)["acceptance"]["state"] == "stale"
    assert manager.list_stale_verification(scope).items == [item]

    replacement_evidence = manager.register_evidence(
        {
            "work_item_id": item.id,
            "definition_revision": 1,
            "kind": "review",
            "title": "Correct",
            "content": "Right specimen",
            "replaces_evidence_id": evidence.id,
            "work_result_id": result.id,
        }
    )
    reassessed = manager.assess_work_outcome(
        {
            **command,
            "expected_assessment_id": assessed.id,
            "evidence_ids": [replacement_evidence.id],
        }
    )
    assert (
        manager.get_work_verification_status(scope, item.id)
        is VerificationStatus.VERIFIED
    )
    current = manager.get_current_outcome_acceptance(scope, item.id)
    assert current.state is AcceptanceState.STALE and current.record == accepted
    assert DiagnosticKind.OUTCOME_ASSESSMENT_REPLACED in {
        note.kind for note in current.diagnostics
    }
    manager.supersede_work_result(
        scope,
        result.id,
        {
            "work_item_id": item.id,
            "definition_revision": 1,
            "summary": "Replaced",
        },
        reason="Different implementation",
    )
    assert DiagnosticKind.WORK_RESULT_SUPERSEDED in {
        note.kind
        for note in manager.get_assessment_applicability(
            scope, reassessed.id
        ).diagnostics
    }
    context = manager.get_work_outcome_context(scope, item.id, {"limit": 1})
    assert context.outcome_assessment is None
    assert context.stale_outcome_assessment is not None
    assert context.stale_outcome_assessment.assessment == reassessed
    assert len(context.stale_outcome_assessment.diagnostics) == 1
    assert context.truncated
    updated = manager.set_expected_outcome(
        scope, item.id, "Changed definition", item.version
    )
    delta = manager.get_verification_change_impact(scope, item.id)
    assert updated.definition_revision == delta.definition_revision == 2
    assert delta.verification.status is VerificationStatus.STALE
    assert DiagnosticKind.DEFINITION_REVISION_CHANGED in {
        issue.kind for issue in delta.verification.diagnostics
    }
    assert export_verification_change_impact(delta)["stale_assessments"]["total"] == 2
    assert manager.list_stale_acceptance(scope).items == [updated]
    assert manager.list_outcome_acceptance_history(scope, item.id).items == [accepted]
    assert (
        manager.list_outcome_assessments(scope, {"definition_revision": 1}).total == 2
    )
    events = manager.list_activity(
        scope, {"target_kind": "outcome_acceptance", "target_id": accepted.id}
    )
    assert (
        events.total == 1
        and events.items[0].event_type is ActivityType.OUTCOME_ACCEPTED
    )
    assert schema.work_manager_export_adapter.validate_python(
        {
            "schema_version": "0.1.0",
            "workspaces": [],
            "actors": [],
            "work_items": [],
            "evidence": [export_evidence(invalidated)],
        }
    ).get("evidence")
