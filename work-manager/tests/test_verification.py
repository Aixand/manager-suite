from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

from hypothesis import given
from hypothesis import strategies as st

from work_manager.core.outcomes import (
    AssessmentApplicability,
    BaselineCriterion,
    CriterionAssessment,
    CriterionResult,
    DiagnosticKind,
    OutcomeAssessment,
    OutcomeDiagnostic,
    OutcomeResult,
    VerificationStatus,
    WorkDefinition,
    WorkDefinitionBaseline,
)
from work_manager.core.verification import CriterionEvaluation, derive_verification

AT = datetime(2026, 12, 1, tzinfo=UTC)
WORKSPACE = UUID(int=1)
WORK = UUID(int=2)
ACTOR = UUID(int=3)
REQUIRED_RESULTS = (
    CriterionResult.SATISFIED,
    CriterionResult.UNSATISFIED,
    CriterionResult.INCONCLUSIVE,
)


@st.composite
def criterion_cases(
    draw: st.DrawFn,
) -> tuple[bool, CriterionResult | None, bool]:
    required = draw(st.booleans())
    results = REQUIRED_RESULTS if required else tuple(CriterionResult)
    result = draw(st.none() | st.sampled_from(results))
    return required, result, result is not None and draw(st.booleans())


@given(
    st.lists(criterion_cases(), max_size=12),
    st.none() | st.sampled_from(OutcomeResult),
    st.booleans(),
    st.booleans(),
)
def test_verification_precedence_and_diagnostics(
    cases: list[tuple[bool, CriterionResult | None, bool]],
    outcome_result: OutcomeResult | None,
    stale_outcome: bool,
    removed_required: bool,
) -> None:
    criteria: list[CriterionEvaluation] = []
    snapshots: list[BaselineCriterion] = []
    expected_diagnostics: set[OutcomeDiagnostic] = set()
    for index, (required, result, stale) in enumerate(cases, start=1):
        criterion_id = UUID(int=100 + index)
        assessment_id = UUID(int=200 + index)
        snapshots.append(BaselineCriterion(criterion_id, 1, str(index), "", required))
        evaluation = None
        if result is None:
            if required:
                expected_diagnostics.add(
                    OutcomeDiagnostic(DiagnosticKind.CRITERION_UNASSESSED, criterion_id)
                )
        else:
            assessment = CriterionAssessment(
                id=assessment_id,
                workspace_id=WORKSPACE,
                work_item_id=WORK,
                definition_revision=1 if stale else 2,
                rationale="Observed",
                assessed_by=ACTOR,
                assessed_at=AT,
                sequence=index,
                criterion_id=criterion_id,
                criterion_revision=1,
                result=result,
            )
            kind = (
                DiagnosticKind.DEFINITION_REVISION_CHANGED
                if stale
                else {
                    CriterionResult.UNSATISFIED: DiagnosticKind.CRITERION_UNSATISFIED,
                    CriterionResult.INCONCLUSIVE: DiagnosticKind.CRITERION_INCONCLUSIVE,
                }.get(result)
            )
            diagnostics: tuple[OutcomeDiagnostic, ...] = ()
            if kind is not None:
                diagnostic = OutcomeDiagnostic(kind, criterion_id, assessment_id)
                expected_diagnostics.add(diagnostic)
                if stale:
                    diagnostics = (diagnostic,)
            evaluation = AssessmentApplicability(assessment, diagnostics)
        criteria.append(CriterionEvaluation(criterion_id, required, evaluation))

    baseline = WorkDefinitionBaseline(
        WORKSPACE,
        WORK,
        2,
        WorkDefinition("Work", "", None, None, UUID(int=4), ()),
        tuple(snapshots),
        AT,
        ACTOR,
    )
    historical: tuple[OutcomeDiagnostic, ...] = ()
    if removed_required:
        historical = (
            OutcomeDiagnostic(DiagnosticKind.CRITERION_REMOVED, UUID(int=900)),
        )
        expected_diagnostics.update(historical)
    outcome = None
    current_outcome = None if stale_outcome else outcome_result
    if outcome_result is None:
        expected_diagnostics.add(OutcomeDiagnostic(DiagnosticKind.OUTCOME_UNASSESSED))
    else:
        assessment_id = UUID(int=999)
        assessment = OutcomeAssessment(
            id=assessment_id,
            workspace_id=WORKSPACE,
            work_item_id=WORK,
            definition_revision=1 if stale_outcome else 2,
            rationale="Observed",
            assessed_by=ACTOR,
            assessed_at=AT,
            sequence=1,
            result=outcome_result,
        )
        kind = (
            DiagnosticKind.DEFINITION_REVISION_CHANGED
            if stale_outcome
            else {
                OutcomeResult.NOT_ACHIEVED: DiagnosticKind.OUTCOME_NOT_ACHIEVED,
                OutcomeResult.INCONCLUSIVE: DiagnosticKind.OUTCOME_INCONCLUSIVE,
                OutcomeResult.PARTIALLY_ACHIEVED: (
                    DiagnosticKind.OUTCOME_PARTIALLY_ACHIEVED
                ),
            }.get(outcome_result)
        )
        diagnostics = ()
        if kind is not None:
            diagnostic = OutcomeDiagnostic(kind, assessment_id=assessment_id)
            expected_diagnostics.add(diagnostic)
            if stale_outcome:
                diagnostics = (diagnostic,)
        outcome = AssessmentApplicability(assessment, diagnostics)
    report = derive_verification(
        baseline, criteria, outcome, historical_required=historical
    )
    required_cases = [(result, stale) for required, result, stale in cases if required]
    current_required = [result for result, stale in required_cases if not stale]
    current_results = [result for _, result, stale in cases if not stale]
    conditions = [
        (
            VerificationStatus.FAILED,
            (
                CriterionResult.UNSATISFIED in current_required
                or current_outcome is OutcomeResult.NOT_ACHIEVED
            ),
        ),
        (
            VerificationStatus.VERIFIED,
            (
                current_outcome is OutcomeResult.ACHIEVED
                and all(
                    result is CriterionResult.SATISFIED and not stale
                    for result, stale in required_cases
                )
            ),
        ),
        (
            VerificationStatus.STALE,
            (
                any(stale for _, stale in required_cases)
                or removed_required
                or (outcome_result is not None and stale_outcome)
            ),
        ),
        (
            VerificationStatus.INCONCLUSIVE,
            (
                CriterionResult.INCONCLUSIVE in current_results
                or current_outcome is OutcomeResult.INCONCLUSIVE
            ),
        ),
        (
            VerificationStatus.PARTIAL,
            (
                any(result is not None for result in current_results)
                or current_outcome is not None
            ),
        ),
        (VerificationStatus.NOT_ASSESSED, True),
    ]
    assert report.status is next(status for status, applies in conditions if applies)
    assert report.required_criteria_count == len(required_cases)
    assert report.optional_criteria_count == len(cases) - len(required_cases)
    assert report.satisfied_required_count == current_required.count(
        CriterionResult.SATISFIED
    )
    assert report.unsatisfied_required_count == current_required.count(
        CriterionResult.UNSATISFIED
    )
    assert report.inconclusive_required_count == current_required.count(
        CriterionResult.INCONCLUSIVE
    )
    assert report.unassessed_required_count == current_required.count(None)
    assert report.stale_required_count == sum(stale for _, stale in required_cases)
    assert set(report.diagnostics) == expected_diagnostics
    reversed_report = derive_verification(
        baseline, list(reversed(criteria)), outcome, historical_required=historical
    )
    assert set(reversed_report.diagnostics) == expected_diagnostics
    assert replace(reversed_report, diagnostics=report.diagnostics) == report
