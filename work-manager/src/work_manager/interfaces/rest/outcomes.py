from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.outcomes.outputs import (
    export_acceptance_criterion,
    export_acceptance_summary,
    export_assessment_applicability,
    export_criterion_assessment,
    export_evidence,
    export_evidence_applicability,
    export_evidence_association,
    export_outcome_acceptance,
    export_outcome_assessment,
    export_outcome_context,
    export_verification_summary,
    export_work_definition,
    export_work_definition_baseline,
    export_work_result,
)
from work_manager.application.outcomes.validation import (
    AssessCriterion,
    AssessOutcome,
    CriterionAssessmentQuery,
    CriterionQueryInput,
    EvidenceQueryInput,
    OutcomeAcceptanceInput,
    OutcomeAssessmentQuery,
    OutcomeContextQueryInput,
    RegisterEvidence,
    WorkResultInput,
)
from work_manager.application.outputs import export_work_item, page_document
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext, Version
from work_manager.core.outcomes import (
    AcceptanceCriterion,
    Assessment,
    Evidence,
    WorkResult,
)
from work_manager.interfaces.execution import (
    AuthorizedApplication,
    ensure_command_scope,
)
from work_manager.interfaces.knowledge import DecisionTransition
from work_manager.interfaces.outcomes import (
    AddCriterion,
    CaptureBaseline,
    ChangeCriterion,
    ChangeExpectedOutcome,
    CriterionCommand,
    OutcomeAction,
    OutcomePage,
    ReassociateEvidence,
    ReorderCriterion,
    WithdrawOutcome,
    decide_outcome,
)
from work_manager.interfaces.requests import BatchInput
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    HISTORY,
    IDEMPOTENCY_HEADER,
    READ,
    VERSION_HEADER,
    WRITE,
    Caller,
    expected_version,
    set_etag,
)

router = APIRouter(
    prefix="/workspaces/{workspace_id}", tags=["Outcomes"], responses=ERROR_RESPONSES
)
_WORK = "/work-items/{work_item_id}"
_CRITERIA = _WORK + "/criteria"
_CRITERION = "/criteria/{criterion_id}"
_EVIDENCE = "/evidence/{evidence_id}"
_RESULT = "/work-results/{result_id}"
_ACCEPTANCE = _WORK + "/outcome/acceptance"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_CRITERIA_PAGE = TypeAdapter(schema.CriterionPage)
_RESULTS_PAGE = TypeAdapter(OutcomePage[schema.WorkResult])
_EVIDENCE_PAGE = TypeAdapter(schema.EvidencePage)
_APPLICABLE_PAGE = TypeAdapter(schema.EvidenceApplicabilityPage)
_CRITERION_ASSESSMENTS = TypeAdapter(OutcomePage[schema.CriterionAssessment])
_OUTCOME_ASSESSMENTS = TypeAdapter(OutcomePage[schema.OutcomeAssessment])
_ACCEPTANCE_PAGE = TypeAdapter(schema.OutcomeAcceptancePage)
_BASELINES = TypeAdapter(OutcomePage[schema.WorkDefinitionBaseline])


def _require_visible_outcome_record(
    op: AuthorizedApplication,
    workspace_id: UUID,
    record: Assessment | Evidence | WorkResult,
) -> None:
    if isinstance(record, Evidence):
        missing = WorkManagerError(
            ErrorCode.EVIDENCE_NOT_FOUND, "Evidence was not found"
        )
    elif isinstance(record, WorkResult):
        missing = WorkManagerError(
            ErrorCode.WORK_RESULT_NOT_FOUND, "Work result was not found"
        )
    else:
        missing = WorkManagerError(
            ErrorCode.ASSESSMENT_NOT_FOUND, "Assessment was not found in this workspace"
        )
    try:
        work = op.manager.get_work_item(workspace_id, record.work_item_id)
    except WorkManagerError as exc:
        if exc.code is not ErrorCode.RESOURCE_NOT_FOUND:
            raise
        raise missing from exc
    if Capability.HISTORY_READ in op.grant.capabilities:
        return
    current = record.definition_revision == work.definition_revision
    if isinstance(record, Evidence):
        current = record.status == "active" and (
            current
            or op.manager.get_evidence_applicability(workspace_id, record.id).applicable
        )
    if not current:
        raise missing


@router.get(_WORK + "/definition", operation_id="get_work_definition")
def work_definition(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    include_archived: bool = False,
    include_deleted: bool = False,
) -> schema.WorkDefinitionView:
    with caller.workspace(
        workspace_id, HISTORY if include_archived or include_deleted else READ
    ) as op:
        return export_work_definition(
            op.manager.get_work_definition(
                workspace_id,
                work_item_id,
                {"limit": caller.page_size(limit), "offset": offset},
                include_archived=include_archived,
                include_deleted=include_deleted,
            )
        )


@router.post(
    _WORK + "/definition/actions/expected-outcome",
    operation_id="change_expected_outcome",
)
def change_expected_outcome(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangeExpectedOutcome,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        version = expected_version(request, if_match, command.expected_version)
        if command.expected_outcome is None:
            work = op.manager.clear_expected_outcome(
                workspace_id, work_item_id, version, op.context
            )
        else:
            work = op.manager.set_expected_outcome(
                workspace_id,
                work_item_id,
                command.expected_outcome,
                version,
                op.context,
            )
    set_etag(response, work.version)
    return export_work_item(work)


@router.get(
    _WORK + "/definition/baselines", operation_id="list_work_definition_baselines"
)
def list_baselines(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> OutcomePage[schema.WorkDefinitionBaseline]:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_work_definition_baselines(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _BASELINES.validate_python(
            page_document(page, export_work_definition_baseline)
        )


@router.get(
    _WORK + "/definition/baselines/{definition_revision}",
    operation_id="get_work_definition_baseline",
)
def get_baseline(
    workspace_id: UUID,
    work_item_id: UUID,
    definition_revision: Version,
    caller: Caller,
) -> schema.WorkDefinitionBaseline:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_work_definition_baseline(
            op.manager.get_work_definition_baseline(
                workspace_id,
                work_item_id,
                definition_revision,
            )
        )


@router.post(
    _WORK + "/definition/baselines", operation_id="capture_work_definition_baseline"
)
def capture_baseline(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CaptureBaseline,
    caller: Caller,
) -> schema.WorkDefinitionBaseline:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        op.manager.get_work_item(workspace_id, work_item_id)
        baseline = op.manager.capture_work_definition_baseline(
            workspace_id, work_item_id, command.expected_definition_revision, op.context
        )
        return export_work_definition_baseline(baseline)


@router.get(_CRITERIA, operation_id="list_acceptance_criteria")
def list_criteria(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    removed: bool = False,
    required: bool | None = None,
) -> schema.CriterionPage:
    query: CriterionQueryInput = {"limit": caller.page_size(limit), "offset": offset}
    if removed:
        query["removal_state"] = "any"
    if required is not None:
        query["required"] = required
    with caller.workspace(workspace_id, HISTORY if removed else READ) as op:
        if not removed:
            op.manager.get_work_item(workspace_id, work_item_id)
        page = op.manager.list_acceptance_criteria(workspace_id, work_item_id, query)
        return _CRITERIA_PAGE.validate_python(
            page_document(page, export_acceptance_criterion)
        )


@router.post(_CRITERIA, operation_id="create_acceptance_criterion", status_code=201)
def create_criterion(
    workspace_id: UUID,
    work_item_id: UUID,
    command: AddCriterion,
    caller: Caller,
    response: Response,
) -> schema.AcceptanceCriterion:
    """Add one criterion at the expected version of the work definition."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.create_acceptance_criterion(
            workspace_id,
            work_item_id,
            command.criterion,
            command.expected_definition_revision,
            op.context,
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/criteria/{result.id}"
    )
    set_etag(response, result.version)
    return export_acceptance_criterion(result)


@router.get(_CRITERION, operation_id="get_acceptance_criterion")
def get_criterion(
    workspace_id: UUID,
    criterion_id: UUID,
    caller: Caller,
    response: Response,
    include_removed: bool = False,
) -> schema.AcceptanceCriterion:
    with caller.workspace(workspace_id, HISTORY if include_removed else READ) as op:
        result = op.manager.get_acceptance_criterion(
            workspace_id, criterion_id, include_removed=include_removed
        )
        if not include_removed:
            op.manager.get_work_item(workspace_id, result.work_item_id)
    set_etag(response, result.version)
    return export_acceptance_criterion(result)


@router.patch(_CRITERION, operation_id="update_acceptance_criterion")
def update_criterion(
    workspace_id: UUID,
    criterion_id: UUID,
    command: ChangeCriterion,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.AcceptanceCriterion:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        version = expected_version(request, if_match, command.expected_version)
        result = op.manager.update_acceptance_criterion(
            workspace_id,
            criterion_id,
            command.patch,
            version,
            command.expected_definition_revision,
            op.context,
        )
    set_etag(response, result.version)
    return export_acceptance_criterion(result)


def _criterion_action(
    action: str,
    operation_id: str,
    mutate: Callable[
        [WorkManager, UUID, UUID, int, int, CallerContext], AcceptanceCriterion
    ],
) -> None:
    def change(
        workspace_id: UUID,
        criterion_id: UUID,
        command: CriterionCommand,
        caller: Caller,
        request: Request,
        response: Response,
        if_match: VERSION_HEADER = None,
    ) -> schema.AcceptanceCriterion:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(request, if_match, command.expected_version)
            result = mutate(
                op.manager,
                workspace_id,
                criterion_id,
                version,
                command.expected_definition_revision,
                op.context,
            )
        set_etag(response, result.version)
        return export_acceptance_criterion(result)

    router.add_api_route(
        _CRITERION + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=operation_id,
    )


_criterion_action(
    "remove", "remove_acceptance_criterion", WorkManager.remove_acceptance_criterion
)
_criterion_action(
    "restore", "restore_acceptance_criterion", WorkManager.restore_acceptance_criterion
)


@router.post(
    _CRITERION + "/actions/reorder", operation_id="reorder_acceptance_criterion"
)
def reorder_criterion(
    workspace_id: UUID,
    criterion_id: UUID,
    command: ReorderCriterion,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.AcceptanceCriterion:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        version = expected_version(request, if_match, command.expected_version)
        result = op.manager.reorder_acceptance_criterion(
            workspace_id,
            criterion_id,
            version,
            command.expected_definition_revision,
            op.context,
            before_id=command.before_id,
            after_id=command.after_id,
        )
    set_etag(response, result.version)
    return export_acceptance_criterion(result)


@router.post("/work-results", operation_id="record_work_result", status_code=201)
def record_result(
    workspace_id: UUID,
    command: WorkResultInput,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.record_work_result(
            command, op.context, idempotency_key=op.idempotency_key(key)
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-results/{result.id}"
    )
    return export_work_result(result)


@router.get(_RESULT, operation_id="get_work_result")
def get_result(
    workspace_id: UUID, result_id: UUID, caller: Caller
) -> schema.WorkResult:
    with caller.workspace(workspace_id, READ) as op:
        result = op.manager.get_work_result(workspace_id, result_id)
        _require_visible_outcome_record(op, workspace_id, result)
        return export_work_result(result)


@router.get(_WORK + "/results", operation_id="list_work_results")
def list_results(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    definition_revision: Version | None = None,
) -> OutcomePage[schema.WorkResult]:
    with caller.workspace(
        workspace_id, HISTORY if definition_revision is not None else READ
    ) as op:
        work = op.manager.get_work_item(workspace_id, work_item_id)
        page = op.manager.list_work_results(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
            definition_revision=definition_revision
            if definition_revision is not None
            else work.definition_revision,
        )
        return _RESULTS_PAGE.validate_python(page_document(page, export_work_result))


@router.get(_WORK + "/results/latest", operation_id="get_latest_work_result")
def latest_result(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    definition_revision: Version | None = None,
) -> schema.WorkResult | None:
    with caller.workspace(
        workspace_id, HISTORY if definition_revision is not None else READ
    ) as op:
        op.manager.get_work_item(workspace_id, work_item_id)
        result = op.manager.get_latest_work_result(
            workspace_id, work_item_id, definition_revision=definition_revision
        )
        return export_work_result(result) if result is not None else None


@router.post(
    _RESULT + "/actions/supersede",
    operation_id="supersede_work_result",
    status_code=201,
)
def supersede_result(
    workspace_id: UUID,
    result_id: UUID,
    command: WorkResultInput,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.supersede_work_result(
            workspace_id,
            result_id,
            command,
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-results/{result.id}"
    )
    return export_work_result(result)


@router.post("/evidence", operation_id="register_evidence", status_code=201)
def register_evidence(
    workspace_id: UUID,
    command: RegisterEvidence,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.Evidence:
    """Register evidence tied to an immutable work definition baseline."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.register_evidence(
            command, op.context, idempotency_key=op.idempotency_key(key)
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/evidence/{result.id}"
    )
    set_etag(response, result.version)
    return export_evidence(result)


@router.get(_EVIDENCE, operation_id="get_evidence")
def get_evidence(
    workspace_id: UUID, evidence_id: UUID, caller: Caller, response: Response
) -> schema.Evidence:
    with caller.workspace(workspace_id, READ) as op:
        result = op.manager.get_evidence(workspace_id, evidence_id)
        _require_visible_outcome_record(op, workspace_id, result)
    set_etag(response, result.version)
    return export_evidence(result)


@router.post("/evidence/batch", operation_id="bulk_register_evidence", status_code=201)
def register_evidence_batch(
    workspace_id: UUID,
    command: BatchInput[RegisterEvidence],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.Evidence]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        entries = op.manager.bulk_register_evidence(
            workspace_id,
            command["commands"],
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
        return [export_evidence(entry) for entry in entries]


@router.post(
    "/work-results/batch", operation_id="bulk_record_work_results", status_code=201
)
def record_results_batch(
    workspace_id: UUID,
    command: BatchInput[WorkResultInput],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.WorkResult]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        entries = op.manager.bulk_record_work_results(
            workspace_id,
            command["commands"],
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
        return [export_work_result(entry) for entry in entries]


@router.post(_WORK + "/evidence/query", operation_id="list_work_evidence")
def list_evidence(
    workspace_id: UUID,
    work_item_id: UUID,
    command: EvidenceQueryInput,
    caller: Caller,
) -> schema.EvidencePage:
    historical = (
        command.get("status", "active") != "active" or "definition_revision" in command
    )
    query: EvidenceQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY if historical else READ) as op:
        work = op.manager.get_work_item(workspace_id, work_item_id)
        if not historical:
            query["status"] = "active"
            query["definition_revision"] = work.definition_revision
        page = op.manager.list_work_evidence(workspace_id, work_item_id, query)
        return _EVIDENCE_PAGE.validate_python(page_document(page, export_evidence))


@router.post(
    _WORK + "/applicable-evidence/query", operation_id="list_applicable_evidence"
)
def applicable_evidence(
    workspace_id: UUID,
    work_item_id: UUID,
    command: EvidenceQueryInput,
    caller: Caller,
) -> schema.EvidenceApplicabilityPage:
    historical = (
        command.get("status", "active") != "active" or "definition_revision" in command
    )
    query: EvidenceQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY if historical else READ) as op:
        op.manager.get_work_item(workspace_id, work_item_id)
        page = op.manager.list_applicable_evidence(workspace_id, work_item_id, query)
        return _APPLICABLE_PAGE.validate_python(
            page_document(page, export_evidence_applicability)
        )


@router.post(
    _WORK + "/historical-evidence/query", operation_id="list_historical_evidence"
)
def historical_evidence(
    workspace_id: UUID, work_item_id: UUID, command: EvidenceQueryInput, caller: Caller
) -> schema.EvidencePage:
    query: EvidenceQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_historical_evidence(workspace_id, work_item_id, query)
        return _EVIDENCE_PAGE.validate_python(page_document(page, export_evidence))


@router.post(_EVIDENCE + "/actions/reassociate", operation_id="reassociate_evidence")
def reassociate(
    workspace_id: UUID,
    evidence_id: UUID,
    command: ReassociateEvidence,
    caller: Caller,
    request: Request,
    if_match: VERSION_HEADER = None,
) -> schema.EvidenceAssociation:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.reassociate_evidence(
            workspace_id,
            evidence_id,
            command.association,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
        return export_evidence_association(result)


def _evidence_action(
    action: str,
    method: Callable[[WorkManager, UUID, UUID, int, CallerContext], Evidence],
) -> None:
    def change(
        workspace_id: UUID,
        evidence_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: DecisionTransition | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.Evidence:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            context: CallerContext = {**op.context}
            if command is not None and command.reason is not None:
                context["reason"] = command.reason
            result = method(op.manager, workspace_id, evidence_id, version, context)
        set_etag(response, result.version)
        return export_evidence(result)

    router.add_api_route(
        _EVIDENCE + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_evidence",
    )


_evidence_action("withdraw", WorkManager.withdraw_evidence)
_evidence_action("invalidate", WorkManager.invalidate_evidence)


@router.post(
    "/criterion-assessments",
    operation_id="assess_acceptance_criterion",
    status_code=201,
)
def assess_criterion(
    workspace_id: UUID,
    command: AssessCriterion,
    caller: Caller,
    response: Response,
) -> schema.CriterionAssessment:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.assess_acceptance_criterion(command, op.context)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/criterion-assessments/{result.id}"
    )
    return export_criterion_assessment(result)


@router.post(
    "/outcome-assessments", operation_id="assess_work_outcome", status_code=201
)
def assess_outcome(
    workspace_id: UUID,
    command: AssessOutcome,
    caller: Caller,
    response: Response,
) -> schema.OutcomeAssessment:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.assess_work_outcome(command, op.context)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/outcome-assessments/{result.id}"
    )
    return export_outcome_assessment(result)


@router.post(
    "/criterion-assessments/batch",
    operation_id="bulk_assess_acceptance_criteria",
    status_code=201,
)
def assess_criteria_batch(
    workspace_id: UUID,
    command: BatchInput[AssessCriterion],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.CriterionAssessment]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        entries = op.manager.bulk_assess_acceptance_criteria(
            workspace_id,
            command["commands"],
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
        return [export_criterion_assessment(entry) for entry in entries]


@router.post(
    "/outcome-assessments/batch",
    operation_id="bulk_assess_work_outcomes",
    status_code=201,
)
def assess_outcomes_batch(
    workspace_id: UUID,
    command: BatchInput[AssessOutcome],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.OutcomeAssessment]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        entries = op.manager.bulk_assess_work_outcomes(
            workspace_id,
            command["commands"],
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
        return [export_outcome_assessment(entry) for entry in entries]


@router.get(
    "/criterion-assessments/{assessment_id}", operation_id="get_criterion_assessment"
)
def get_criterion_assessment(
    workspace_id: UUID,
    assessment_id: UUID,
    caller: Caller,
) -> schema.CriterionAssessment:
    with caller.workspace(workspace_id, READ) as op:
        result = op.manager.get_criterion_assessment(workspace_id, assessment_id)
        _require_visible_outcome_record(op, workspace_id, result)
        return export_criterion_assessment(result)


@router.get(
    "/outcome-assessments/{assessment_id}", operation_id="get_outcome_assessment"
)
def get_outcome_assessment(
    workspace_id: UUID,
    assessment_id: UUID,
    caller: Caller,
) -> schema.OutcomeAssessment:
    with caller.workspace(workspace_id, READ) as op:
        result = op.manager.get_outcome_assessment(workspace_id, assessment_id)
        _require_visible_outcome_record(op, workspace_id, result)
        return export_outcome_assessment(result)


@router.post("/criterion-assessments/query", operation_id="list_criterion_assessments")
def criterion_assessments(
    workspace_id: UUID,
    command: CriterionAssessmentQuery,
    caller: Caller,
) -> OutcomePage[schema.CriterionAssessment]:
    query: CriterionAssessmentQuery = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_criterion_assessments(workspace_id, query)
        return _CRITERION_ASSESSMENTS.validate_python(
            page_document(page, export_criterion_assessment)
        )


@router.get(_CRITERION + "/assessment", operation_id="get_current_criterion_assessment")
def current_criterion_assessment(
    workspace_id: UUID, criterion_id: UUID, caller: Caller
) -> schema.CriterionAssessment | None:
    with caller.workspace(workspace_id, READ) as op:
        criterion = op.manager.get_acceptance_criterion(workspace_id, criterion_id)
        op.manager.get_work_item(workspace_id, criterion.work_item_id)
        result = op.manager.get_current_criterion_assessment(workspace_id, criterion_id)
        return export_criterion_assessment(result) if result is not None else None


@router.get(
    _WORK + "/outcome/assessment", operation_id="get_current_outcome_assessment"
)
def current_outcome_assessment(
    workspace_id: UUID, work_item_id: UUID, caller: Caller
) -> schema.OutcomeAssessment | None:
    with caller.workspace(workspace_id, READ) as op:
        op.manager.get_work_item(workspace_id, work_item_id)
        result = op.manager.get_current_outcome_assessment(workspace_id, work_item_id)
        return export_outcome_assessment(result) if result is not None else None


@router.get(
    "/assessments/{assessment_id}/applicability",
    operation_id="get_assessment_applicability",
)
def assessment_applicability(
    workspace_id: UUID,
    assessment_id: UUID,
    caller: Caller,
    definition_revision: Version | None = None,
) -> schema.AssessmentApplicability:
    with caller.workspace(workspace_id, HISTORY) as op:
        result = op.manager.get_assessment_applicability(
            workspace_id, assessment_id, definition_revision=definition_revision
        )
        return export_assessment_applicability(result)


@router.post("/outcome-assessments/query", operation_id="list_outcome_assessments")
def outcome_assessments(
    workspace_id: UUID,
    command: OutcomeAssessmentQuery,
    caller: Caller,
) -> OutcomePage[schema.OutcomeAssessment]:
    query: OutcomeAssessmentQuery = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_outcome_assessments(workspace_id, query)
        return _OUTCOME_ASSESSMENTS.validate_python(
            page_document(page, export_outcome_assessment)
        )


def _acceptance_action(action: OutcomeAction, operation_id: str) -> None:
    def change(
        workspace_id: UUID,
        work_item_id: UUID,
        command: OutcomeAcceptanceInput,
        caller: Caller,
    ) -> schema.OutcomeAcceptance:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            return decide_outcome(
                op.manager, op.context, workspace_id, work_item_id, action, command
            )

    router.add_api_route(
        _ACCEPTANCE + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=operation_id,
    )


_acceptance_action("accept", "accept_work_outcome")
_acceptance_action("accept-with-exception", "accept_work_outcome_with_exception")
_acceptance_action("reject", "reject_work_outcome")


@router.post(
    _ACCEPTANCE + "/actions/withdraw", operation_id="withdraw_outcome_acceptance"
)
def withdraw_acceptance(
    workspace_id: UUID,
    work_item_id: UUID,
    command: WithdrawOutcome,
    caller: Caller,
) -> schema.OutcomeAcceptance:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        return export_outcome_acceptance(
            op.manager.withdraw_outcome_acceptance(
                workspace_id,
                work_item_id,
                command.expected_acceptance_id,
                op.context,
                reason=command.reason,
            )
        )


@router.get(_ACCEPTANCE, operation_id="get_current_outcome_acceptance")
def current_acceptance(
    workspace_id: UUID, work_item_id: UUID, caller: Caller
) -> schema.AcceptanceSummary:
    with caller.workspace(workspace_id, READ) as op:
        work = op.manager.get_work_item(workspace_id, work_item_id)
        summary = op.manager.get_current_outcome_acceptance(workspace_id, work_item_id)
        if (
            summary.record is not None
            and summary.record.definition_revision != work.definition_revision
            and Capability.HISTORY_READ not in op.grant.capabilities
        ):
            return {"state": summary.state.value, "record": None, "diagnostics": []}
        return export_acceptance_summary(summary)


@router.get(_ACCEPTANCE + "/history", operation_id="list_outcome_acceptance_history")
def acceptance_history(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.OutcomeAcceptancePage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_outcome_acceptance_history(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _ACCEPTANCE_PAGE.validate_python(
            page_document(page, export_outcome_acceptance)
        )


@router.get(_WORK + "/outcome/verification", operation_id="get_verification_summary")
def verification(
    workspace_id: UUID, work_item_id: UUID, caller: Caller
) -> schema.VerificationSummary:
    with caller.workspace(workspace_id, READ) as op:
        op.manager.get_work_item(workspace_id, work_item_id)
        return export_verification_summary(
            op.manager.get_verification_summary(workspace_id, work_item_id)
        )


@router.post(_WORK + "/outcome/context", operation_id="get_work_outcome_context")
def outcome_context(
    workspace_id: UUID,
    work_item_id: UUID,
    command: OutcomeContextQueryInput,
    caller: Caller,
) -> schema.OutcomeContext:
    query: OutcomeContextQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_outcome_context(
            op.manager.get_work_outcome_context(workspace_id, work_item_id, query)
        )
