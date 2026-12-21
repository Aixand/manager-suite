from collections import Counter
from dataclasses import replace
from typing import NamedTuple
from uuid import UUID

from work_manager.core.outcomes import (
    AssessmentApplicability,
    CriterionAssessment,
    CriterionResult,
    DiagnosticKind,
    OutcomeAssessment,
    OutcomeDiagnostic,
    OutcomeResult,
    VerificationStatus,
    VerificationSummary,
    WorkDefinitionBaseline,
)


class CriterionEvaluation(NamedTuple):
    criterion_id: UUID
    required: bool
    evaluation: AssessmentApplicability | None


def derive_verification(
    baseline: WorkDefinitionBaseline,
    criteria: list[CriterionEvaluation],
    outcome: AssessmentApplicability | None,
    *,
    historical_required: tuple[OutcomeDiagnostic, ...] = (),
) -> VerificationSummary:
    counts: Counter[CriterionResult | str] = Counter()
    required = 0
    evaluated = False
    inconclusive = False
    diagnostics: list[OutcomeDiagnostic] = list(historical_required)
    for criterion_id, is_required, evaluation in criteria:
        required += is_required
        if evaluation is None:
            if is_required:
                counts["unassessed"] += 1
                diagnostics.append(
                    OutcomeDiagnostic(DiagnosticKind.CRITERION_UNASSESSED, criterion_id)
                )
            continue
        assessment = evaluation.assessment
        if not isinstance(assessment, CriterionAssessment):
            raise TypeError("Expected a criterion assessment")
        if not evaluation.applicable:
            diagnostics.extend(evaluation.diagnostics)
            if is_required:
                counts["stale"] += 1
            continue
        evaluated = True
        inconclusive |= assessment.result is CriterionResult.INCONCLUSIVE
        if is_required:
            counts[assessment.result] += 1
        problem = {
            CriterionResult.UNSATISFIED: DiagnosticKind.CRITERION_UNSATISFIED,
            CriterionResult.INCONCLUSIVE: DiagnosticKind.CRITERION_INCONCLUSIVE,
        }.get(assessment.result)
        if problem is not None:
            diagnostics.append(OutcomeDiagnostic(problem, criterion_id, assessment.id))

    result: OutcomeResult | None = None
    outcome_id: UUID | None = None
    if outcome is None:
        diagnostics.append(OutcomeDiagnostic(DiagnosticKind.OUTCOME_UNASSESSED))
    else:
        assessment = outcome.assessment
        if not isinstance(assessment, OutcomeAssessment):
            raise TypeError("Expected an outcome assessment")
        if outcome.applicable:
            outcome_id = assessment.id
            evaluated = True
            result = assessment.result
            diagnostic = {
                OutcomeResult.NOT_ACHIEVED: DiagnosticKind.OUTCOME_NOT_ACHIEVED,
                OutcomeResult.INCONCLUSIVE: DiagnosticKind.OUTCOME_INCONCLUSIVE,
                OutcomeResult.PARTIALLY_ACHIEVED: (
                    DiagnosticKind.OUTCOME_PARTIALLY_ACHIEVED
                ),
            }.get(result)
            if diagnostic is not None:
                diagnostics.append(
                    OutcomeDiagnostic(diagnostic, assessment_id=outcome_id)
                )
        else:
            diagnostics.extend(outcome.diagnostics)

    if counts[CriterionResult.UNSATISFIED] or result is OutcomeResult.NOT_ACHIEVED:
        status = VerificationStatus.FAILED
    elif (
        result is OutcomeResult.ACHIEVED
        and counts[CriterionResult.SATISFIED] == required
    ):
        status = VerificationStatus.VERIFIED
    elif (
        counts["stale"]
        or historical_required
        or (outcome is not None and not outcome.applicable)
    ):
        status = VerificationStatus.STALE
    elif inconclusive or result is OutcomeResult.INCONCLUSIVE:
        status = VerificationStatus.INCONCLUSIVE
    elif evaluated:
        status = VerificationStatus.PARTIAL
    else:
        status = VerificationStatus.NOT_ASSESSED
    return VerificationSummary(
        baseline.work_item_id,
        baseline.definition_revision,
        status,
        required,
        counts[CriterionResult.SATISFIED],
        counts[CriterionResult.UNSATISFIED],
        counts[CriterionResult.INCONCLUSIVE],
        counts["unassessed"],
        counts["stale"],
        len(criteria) - required,
        outcome_id,
        tuple(dict.fromkeys(diagnostics)),
    )


def limit_diagnostics(
    value: VerificationSummary, limit: int = 200
) -> VerificationSummary:
    if len(value.diagnostics) <= limit:
        return value
    return replace(
        value, diagnostics=value.diagnostics[:limit], diagnostics_truncated=True
    )
