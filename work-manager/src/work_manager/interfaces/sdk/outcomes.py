from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.outcomes.validation import (
    AssessCriterion,
    AssessOutcome,
    EvidenceQueryInput,
    OutcomeAcceptanceInput,
    OutcomeContextQueryInput,
    OutcomeWorkQueryInput,
    RegisterEvidence,
    WorkResultInput,
)
from work_manager.interfaces.client_transport import (
    Transport,
    query_params,
    request_document,
    resource_path,
    workspace_path,
)
from work_manager.interfaces.outcomes import (
    AddCriterion,
    ChangeCriterion,
    OutcomeAction,
    OutcomeSummaryScope,
    OutcomeWorkView,
    ReassociateEvidence,
    WithdrawOutcome,
)

_CRITERION = TypeAdapter(schema.AcceptanceCriterion)
_RESULT = TypeAdapter(schema.WorkResult)
_EVIDENCE = TypeAdapter(schema.Evidence)
_EVIDENCE_PAGE = TypeAdapter(schema.EvidencePage)
_ASSOCIATION = TypeAdapter(schema.EvidenceAssociation)
_CRITERION_ASSESSMENT = TypeAdapter(schema.CriterionAssessment)
_OUTCOME_ASSESSMENT = TypeAdapter(schema.OutcomeAssessment)
_ACCEPTANCE = TypeAdapter(schema.OutcomeAcceptance)
_SUMMARY = TypeAdapter(schema.AcceptanceSummary)
_VERIFICATION = TypeAdapter(schema.VerificationSummary)
_CONTEXT = TypeAdapter(schema.OutcomeContext)
_RECORD = TypeAdapter(WorkResultInput)
_REGISTER = TypeAdapter(RegisterEvidence)
_ASSESS_CRITERION = TypeAdapter(AssessCriterion)
_ASSESS_OUTCOME = TypeAdapter(AssessOutcome)
_DECIDE = TypeAdapter(OutcomeAcceptanceInput)
_EVIDENCE_QUERY = TypeAdapter(EvidenceQueryInput)
_CONTEXT_QUERY = TypeAdapter(OutcomeContextQueryInput)
_WORK_QUERY = TypeAdapter(OutcomeWorkQueryInput)
_WORK_ITEMS = TypeAdapter(schema.WorkItemPage)
_SCOPE_SUMMARY = TypeAdapter(schema.OutcomeScopeSummary)
_WORK_VIEW = TypeAdapter(OutcomeWorkView)
_SCOPE = TypeAdapter(OutcomeSummaryScope)
_VERIFICATION_IMPACT = TypeAdapter(schema.VerificationChangeImpact)
_EVIDENCE_IMPACT = TypeAdapter(schema.EvidenceInvalidationImpact)
_STALE_ASSESSMENTS = TypeAdapter(schema.AssessmentApplicabilityPage)


class Outcomes:
    """Immutable evidence, versioned work definitions, and outcome decisions."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def create_criterion(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: AddCriterion,
        *,
        correlation_id: str | None = None,
    ) -> schema.AcceptanceCriterion:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id) + "/criteria",
            _CRITERION,
            document=command.model_dump(mode="json", exclude_unset=True),
            correlation_id=correlation_id,
        )

    def update_criterion(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
        command: ChangeCriterion,
        *,
        correlation_id: str | None = None,
    ) -> schema.AcceptanceCriterion:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "criteria", criterion_id),
            _CRITERION,
            document=command.model_dump(mode="json", exclude_unset=True),
            correlation_id=correlation_id,
        )

    def record_result(
        self,
        workspace_id: UUID,
        command: WorkResultInput,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkResult:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/work-results",
            _RESULT,
            document=request_document(_RECORD, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def register_evidence(
        self,
        workspace_id: UUID,
        command: RegisterEvidence,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.Evidence:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/evidence",
            _EVIDENCE,
            document=request_document(_REGISTER, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def get_evidence(self, workspace_id: UUID, evidence_id: UUID) -> schema.Evidence:
        return self._transport.send(
            "GET", resource_path(workspace_id, "evidence", evidence_id), _EVIDENCE
        )

    def list_evidence(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: EvidenceQueryInput | None = None,
    ) -> schema.EvidencePage:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id) + "/evidence/query",
            _EVIDENCE_PAGE,
            document=request_document(_EVIDENCE_QUERY, {} if query is None else query),
        )

    def reassociate_evidence(
        self,
        workspace_id: UUID,
        evidence_id: UUID,
        command: ReassociateEvidence,
        *,
        correlation_id: str | None = None,
    ) -> schema.EvidenceAssociation:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "evidence", evidence_id)
            + "/actions/reassociate",
            _ASSOCIATION,
            document=command.model_dump(mode="json", exclude_unset=True),
            correlation_id=correlation_id,
        )

    def assess_criterion(
        self,
        workspace_id: UUID,
        command: AssessCriterion,
        *,
        correlation_id: str | None = None,
    ) -> schema.CriterionAssessment:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/criterion-assessments",
            _CRITERION_ASSESSMENT,
            document=request_document(_ASSESS_CRITERION, command),
            correlation_id=correlation_id,
        )

    def assess_outcome(
        self,
        workspace_id: UUID,
        command: AssessOutcome,
        *,
        correlation_id: str | None = None,
    ) -> schema.OutcomeAssessment:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/outcome-assessments",
            _OUTCOME_ASSESSMENT,
            document=request_document(_ASSESS_OUTCOME, command),
            correlation_id=correlation_id,
        )

    def decide(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        action: OutcomeAction,
        command: OutcomeAcceptanceInput,
        *,
        correlation_id: str | None = None,
    ) -> schema.OutcomeAcceptance:
        if action not in ("accept", "accept-with-exception", "reject"):
            raise ValueError("Unknown outcome action")
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + f"/outcome/acceptance/actions/{action}",
            _ACCEPTANCE,
            document=request_document(_DECIDE, command),
            correlation_id=correlation_id,
        )

    def withdraw(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: WithdrawOutcome,
        *,
        correlation_id: str | None = None,
    ) -> schema.OutcomeAcceptance:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/outcome/acceptance/actions/withdraw",
            _ACCEPTANCE,
            document=command.model_dump(mode="json", exclude_unset=True),
            correlation_id=correlation_id,
        )

    def current_acceptance(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> schema.AcceptanceSummary:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/outcome/acceptance",
            _SUMMARY,
        )

    def verification(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> schema.VerificationSummary:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/outcome/verification",
            _VERIFICATION,
        )

    def context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OutcomeContextQueryInput | None = None,
    ) -> schema.OutcomeContext:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/outcome/context",
            _CONTEXT,
            document=request_document(_CONTEXT_QUERY, {} if query is None else query),
        )

    def work_view(
        self,
        workspace_id: UUID,
        view: OutcomeWorkView,
        query: OutcomeWorkQueryInput | None = None,
    ) -> schema.WorkItemPage:
        selected = _WORK_VIEW.validate_python(view)
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + f"/outcomes/work/{selected}/query",
            _WORK_ITEMS,
            document=request_document(_WORK_QUERY, query or {}),
        )

    def workspace_summary(
        self, workspace_id: UUID, query: OutcomeWorkQueryInput | None = None
    ) -> schema.OutcomeScopeSummary:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/outcomes/summary",
            _SCOPE_SUMMARY,
            document=request_document(_WORK_QUERY, query or {}),
        )

    def work_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        scope: OutcomeSummaryScope,
        query: OutcomeWorkQueryInput | None = None,
    ) -> schema.OutcomeScopeSummary:
        selected = _SCOPE.validate_python(scope)
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + f"/outcome/summary/{selected}",
            _SCOPE_SUMMARY,
            document=request_document(_WORK_QUERY, query or {}),
        )

    def collection_summary(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> schema.OutcomeScopeSummary:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "collections", collection_id)
            + "/outcome/summary",
            _SCOPE_SUMMARY,
            document=request_document(_WORK_QUERY, query or {}),
        )

    def verification_impact(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> schema.VerificationChangeImpact:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/outcome/verification/impact",
            _VERIFICATION_IMPACT,
            params=query_params({"limit": limit, "offset": offset}),
        )

    def evidence_invalidation_impact(
        self,
        workspace_id: UUID,
        evidence_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> schema.EvidenceInvalidationImpact:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "evidence", evidence_id)
            + "/invalidation-impact",
            _EVIDENCE_IMPACT,
            params=query_params({"limit": limit, "offset": offset}),
        )

    def stale_assessments(
        self,
        workspace_id: UUID,
        *,
        work_item_id: UUID | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> schema.AssessmentApplicabilityPage:
        return self._transport.send(
            "GET",
            workspace_path(workspace_id) + "/outcomes/stale-assessments",
            _STALE_ASSESSMENTS,
            params=query_params(
                {"work_item_id": work_item_id, "limit": limit, "offset": offset}
            ),
        )
