from dataclasses import replace
from uuid import UUID

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.outcomes.baseline import require_baseline
from work_manager.application.outcomes.records import (
    evidence_applicability,
    require_evidence,
)
from work_manager.application.ports import OutcomeStore
from work_manager.core.outcomes import (
    Assessment,
    AssessmentApplicability,
    CriterionAssessment,
    DiagnosticKind,
    OutcomeAssessment,
    OutcomeDiagnostic,
    VerificationSummary,
    WorkDefinitionBaseline,
)
from work_manager.core.verification import CriterionEvaluation, derive_verification
from work_manager.core.work import WorkItem


def require_assessment(
    repo: OutcomeStore,
    scope: UUID,
    identifier: UUID,
) -> Assessment:
    value = repo.get_assessment(scope, identifier)
    if value is None:
        raise WorkManagerError(
            ErrorCode.ASSESSMENT_NOT_FOUND, "Assessment was not found in this workspace"
        )
    return value


def assessment_applicability(
    repo: OutcomeStore,
    record: Assessment,
    baseline: WorkDefinitionBaseline,
    *,
    work_result_id: UUID | None = None,
    check_latest: bool = True,
) -> AssessmentApplicability:
    scope = baseline.workspace_id
    criterion_id = (
        record.criterion_id if isinstance(record, CriterionAssessment) else None
    )
    diagnostics: list[OutcomeDiagnostic] = []
    if (
        record.workspace_id != scope
        or record.work_item_id != baseline.work_item_id
        or record.definition_revision != baseline.definition_revision
    ):
        diagnostics.append(
            OutcomeDiagnostic(
                DiagnosticKind.DEFINITION_REVISION_CHANGED, criterion_id, record.id
            )
        )
    if isinstance(record, CriterionAssessment):
        matching = next(
            (
                value
                for value in baseline.criteria
                if value.criterion_id == record.criterion_id
            ),
            None,
        )
        if matching is None:
            diagnostics.append(
                OutcomeDiagnostic(
                    DiagnosticKind.CRITERION_REMOVED, criterion_id, record.id
                )
            )
        elif matching.criterion_revision != record.criterion_revision:
            diagnostics.append(
                OutcomeDiagnostic(
                    DiagnosticKind.CRITERION_REVISION_CHANGED, criterion_id, record.id
                )
            )
    if check_latest and record.definition_revision == baseline.definition_revision:
        latest = repo.latest_assessment(
            scope, baseline.work_item_id, baseline.definition_revision, criterion_id
        )
        if latest is None or latest.id != record.id:
            code = (
                DiagnosticKind.CRITERION_ASSESSMENT_REPLACED
                if criterion_id is not None
                else (DiagnosticKind.OUTCOME_ASSESSMENT_REPLACED)
            )
            diagnostics.append(OutcomeDiagnostic(code, criterion_id, record.id))

    if isinstance(record, OutcomeAssessment):
        work_result_id = record.work_result_id
        if work_result_id is not None and repo.work_result_superseded(
            scope, work_result_id
        ):
            diagnostics.append(
                OutcomeDiagnostic(
                    DiagnosticKind.WORK_RESULT_SUPERSEDED,
                    assessment_id=record.id,
                    work_result_id=work_result_id,
                )
            )
        for identifier in record.criterion_assessment_ids:
            selected = require_assessment(repo, scope, identifier)
            if not isinstance(selected, CriterionAssessment):
                raise WorkManagerError(
                    ErrorCode.PERSISTENCE_ERROR,
                    "Outcome references the wrong assessment type",
                )
            match = assessment_applicability(
                repo, selected, baseline, work_result_id=work_result_id
            )
            diagnostics.extend(match.diagnostics)

    for evidence_id, association_id in zip(
        record.evidence_ids, record.evidence_association_ids, strict=True
    ):
        evidence = require_evidence(repo, scope, evidence_id)
        link = evidence_applicability(
            repo,
            evidence,
            baseline,
            association_id=association_id,
            criterion_id=criterion_id,
            work_result_id=work_result_id,
        )
        diagnostics.extend(
            replace(reason, assessment_id=record.id) for reason in link.diagnostics
        )
    return AssessmentApplicability(record, tuple(dict.fromkeys(diagnostics)))


def evaluate_work(
    repo: OutcomeStore,
    item: WorkItem,
) -> tuple[WorkDefinitionBaseline, VerificationSummary]:
    baseline = require_baseline(repo, item, item.definition_revision)
    current = repo.latest_work_assessments(
        item.workspace_id, item.id, item.definition_revision
    )
    criterion_assessments = {
        value.criterion_id: value
        for value in current
        if isinstance(value, CriterionAssessment)
    }
    scope = [
        CriterionEvaluation(
            criterion.criterion_id,
            criterion.required,
            assessment_applicability(repo, assessment, baseline, check_latest=False)
            if (assessment := criterion_assessments.pop(criterion.criterion_id, None))
            is not None
            else None,
        )
        for criterion in baseline.criteria
    ]
    former_required: list[OutcomeDiagnostic] = []
    for record in criterion_assessments.values():
        previous = require_baseline(repo, item, record.definition_revision)
        if any(
            criterion.required and criterion.criterion_id == record.criterion_id
            for criterion in previous.criteria
        ):
            former_required.extend(
                assessment_applicability(
                    repo, record, baseline, check_latest=False
                ).diagnostics
            )
    overall = next(
        (value for value in current if isinstance(value, OutcomeAssessment)), None
    )
    summary = derive_verification(
        baseline,
        scope,
        assessment_applicability(repo, overall, baseline, check_latest=False)
        if overall is not None
        else None,
        historical_required=tuple(former_required),
    )
    return baseline, summary
