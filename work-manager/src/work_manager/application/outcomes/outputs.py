from typing import TypeVar

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.outcomes.definitions import WorkDefinitionView
from work_manager.application.outcomes.views import (
    EvidenceInvalidationImpact,
    OutcomeContext,
    OutcomeScopeSummary,
    VerificationChangeImpact,
)
from work_manager.application.outputs import export_work_item, page_document
from work_manager.application.validation import validate
from work_manager.core.outcome_documents import outcome_document, outcome_input_document
from work_manager.core.outcomes import (
    AcceptanceCriterion,
    AcceptanceSummary,
    Assessment,
    AssessmentApplicability,
    CriterionAssessment,
    Evidence,
    EvidenceApplicability,
    EvidenceAssociation,
    OutcomeAcceptance,
    OutcomeAssessment,
    VerificationSummary,
    WorkDefinitionBaseline,
    WorkResult,
)

_CRITERION = TypeAdapter(schema.AcceptanceCriterion)
_BASELINE = TypeAdapter(schema.WorkDefinitionBaseline)
_RESULT = TypeAdapter(schema.WorkResult)
_EVIDENCE = TypeAdapter(schema.Evidence)
_ASSOCIATION = TypeAdapter(schema.EvidenceAssociation)
_CRITERION_ASSESSMENT = TypeAdapter(schema.CriterionAssessment)
_OUTCOME_ASSESSMENT = TypeAdapter(schema.OutcomeAssessment)
_ACCEPTANCE = TypeAdapter(schema.OutcomeAcceptance)
_VERIFICATION = TypeAdapter(schema.VerificationSummary)
_APPLICABLE_EVIDENCE = TypeAdapter(schema.EvidenceApplicability)
_APPLICABLE_ASSESSMENT = TypeAdapter(schema.AssessmentApplicability)
_ACCEPTANCE_SUMMARY = TypeAdapter(schema.AcceptanceSummary)
_CONTEXT = TypeAdapter(schema.OutcomeContext)
_SUMMARY = TypeAdapter(schema.OutcomeScopeSummary)
_IMPACT = TypeAdapter(schema.VerificationChangeImpact)
_INVALIDATION = TypeAdapter(schema.EvidenceInvalidationImpact)
_DEFINITION = TypeAdapter(schema.WorkDefinitionView)
T = TypeVar("T")


def export_acceptance_criterion(
    value: AcceptanceCriterion,
) -> schema.AcceptanceCriterion:
    return validate(_CRITERION, outcome_document(value))


def export_work_definition_baseline(
    value: WorkDefinitionBaseline,
) -> schema.WorkDefinitionBaseline:
    return validate(_BASELINE, outcome_document(value))


def export_work_result(value: WorkResult) -> schema.WorkResult:
    return validate(_RESULT, outcome_document(value))


def export_evidence(value: Evidence) -> schema.Evidence:
    return validate(_EVIDENCE, outcome_document(value))


def export_evidence_association(
    value: EvidenceAssociation,
) -> schema.EvidenceAssociation:
    return validate(_ASSOCIATION, outcome_document(value))


def export_criterion_assessment(
    value: CriterionAssessment,
) -> schema.CriterionAssessment:
    return validate(_CRITERION_ASSESSMENT, outcome_document(value))


def export_outcome_assessment(value: OutcomeAssessment) -> schema.OutcomeAssessment:
    return validate(_OUTCOME_ASSESSMENT, outcome_document(value))


def _assessment(
    value: Assessment,
) -> schema.CriterionAssessment | schema.OutcomeAssessment:
    if isinstance(value, CriterionAssessment):
        return export_criterion_assessment(value)
    return export_outcome_assessment(value)


def export_outcome_acceptance(value: OutcomeAcceptance) -> schema.OutcomeAcceptance:
    return validate(_ACCEPTANCE, outcome_document(value))


def export_verification_summary(
    value: VerificationSummary,
) -> schema.VerificationSummary:
    return validate(_VERIFICATION, outcome_document(value))


def export_evidence_applicability(
    value: EvidenceApplicability,
) -> schema.EvidenceApplicability:
    return validate(
        _APPLICABLE_EVIDENCE,
        {
            "evidence": export_evidence(value.evidence),
            "applicable": value.applicable,
            "association": export_evidence_association(value.association)
            if value.association is not None
            else None,
            "diagnostics": [
                outcome_input_document(diagnostic) for diagnostic in value.diagnostics
            ],
        },
    )


def export_assessment_applicability(
    value: AssessmentApplicability,
) -> schema.AssessmentApplicability:
    return validate(
        _APPLICABLE_ASSESSMENT,
        {
            "assessment": _assessment(value.assessment),
            "applicable": value.applicable,
            "diagnostics": [
                outcome_input_document(diagnostic) for diagnostic in value.diagnostics
            ],
        },
    )


def export_acceptance_summary(value: AcceptanceSummary) -> schema.AcceptanceSummary:
    return validate(_ACCEPTANCE_SUMMARY, outcome_input_document(value))


def export_work_definition(value: WorkDefinitionView) -> schema.WorkDefinitionView:
    return validate(
        _DEFINITION,
        {
            "work_item_id": str(value.work_item_id),
            "definition_revision": value.definition_revision,
            "definition": outcome_input_document(value.definition),
            "criteria": page_document(value.criteria, export_acceptance_criterion),
        },
    )


def export_outcome_context(value: OutcomeContext) -> schema.OutcomeContext:
    current_result, outcome, stale = (
        value.current_result,
        value.outcome_assessment,
        value.stale_outcome_assessment,
    )
    return validate(
        _CONTEXT,
        {
            "work_item": export_work_item(value.work_item),
            "current_baseline": export_work_definition_baseline(value.current_baseline),
            "baseline_criteria_total": value.baseline_criteria_total,
            "expected_outcome": value.expected_outcome,
            "criteria": page_document(value.criteria, export_acceptance_criterion),
            "current_result": export_work_result(current_result)
            if current_result is not None
            else None,
            "applicable_evidence": page_document(
                value.applicable_evidence, export_evidence_applicability
            ),
            "historical_evidence": page_document(
                value.historical_evidence, export_evidence
            ),
            "criterion_assessments": page_document(
                value.criterion_assessments, export_assessment_applicability
            ),
            "outcome_assessment": export_outcome_assessment(outcome)
            if outcome is not None
            else None,
            "stale_outcome_assessment": export_assessment_applicability(stale)
            if stale is not None
            else None,
            "verification": export_verification_summary(value.verification),
            "acceptance": export_acceptance_summary(value.acceptance),
            "diagnostics": [
                outcome_input_document(diagnostic) for diagnostic in value.diagnostics
            ],
            "dependency_inconsistent": value.dependency_inconsistent,
            "truncated": value.truncated,
        },
    )


def export_outcome_scope_summary(
    value: OutcomeScopeSummary,
) -> schema.OutcomeScopeSummary:
    return validate(_SUMMARY, outcome_input_document(value))


def export_verification_change_impact(
    value: VerificationChangeImpact,
) -> schema.VerificationChangeImpact:
    return validate(
        _IMPACT,
        {
            "work_item_id": str(value.work_item_id),
            "definition_revision": value.definition_revision,
            "verification": export_verification_summary(value.verification),
            "acceptance": export_acceptance_summary(value.acceptance),
            "stale_assessments": page_document(
                value.stale_assessments, export_assessment_applicability
            ),
        },
    )


def export_evidence_invalidation_impact(
    value: EvidenceInvalidationImpact,
) -> schema.EvidenceInvalidationImpact:
    return validate(
        _INVALIDATION,
        {
            "evidence": export_evidence(value.evidence),
            "assessments": page_document(
                value.assessments, export_assessment_applicability
            ),
            "acceptances": page_document(value.acceptances, export_outcome_acceptance),
            "verification": export_verification_summary(value.verification),
            "acceptance": export_acceptance_summary(value.acceptance),
        },
    )
