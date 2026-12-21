from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.outcomes.outputs import (
    export_assessment_applicability,
    export_evidence_invalidation_impact,
    export_outcome_scope_summary,
    export_verification_change_impact,
)
from work_manager.application.outcomes.validation import OutcomeWorkQueryInput
from work_manager.application.outcomes.views import OutcomeScopeSummary
from work_manager.application.outputs import export_work_item_page, page_document
from work_manager.application.queries import Page
from work_manager.application.service import WorkManager
from work_manager.core.work import WorkItem
from work_manager.interfaces.outcomes import OutcomeSummaryScope, OutcomeWorkView
from work_manager.interfaces.planning import work_query_access
from work_manager.interfaces.rest.boundary import ERROR_RESPONSES, HISTORY, Caller

router = APIRouter(
    prefix="/workspaces/{workspace_id}", tags=["Outcomes"], responses=ERROR_RESPONSES
)
_WORK = "/work-items/{work_item_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_ASSESSMENTS = TypeAdapter(schema.AssessmentApplicabilityPage)


def _access(query: OutcomeWorkQueryInput) -> frozenset[Capability]:
    if (
        query.get("evidence_state", "active") != "active"
        or "definition_revision" in query
    ):
        return HISTORY
    return work_query_access(query)


@router.get(
    _WORK + "/outcome/verification/impact",
    operation_id="get_verification_change_impact",
)
def verification_impact(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.VerificationChangeImpact:
    with caller.workspace(workspace_id, HISTORY) as op:
        value = op.manager.get_verification_change_impact(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return export_verification_change_impact(value)


@router.get(
    "/evidence/{evidence_id}/invalidation-impact",
    operation_id="get_evidence_invalidation_impact",
)
def evidence_impact(
    workspace_id: UUID,
    evidence_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.EvidenceInvalidationImpact:
    with caller.workspace(workspace_id, HISTORY) as op:
        value = op.manager.get_evidence_invalidation_impact(
            workspace_id,
            evidence_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return export_evidence_invalidation_impact(value)


@router.get("/outcomes/stale-assessments", operation_id="list_stale_assessments")
def stale_assessments(
    workspace_id: UUID,
    caller: Caller,
    work_item_id: UUID | None = None,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.AssessmentApplicabilityPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_stale_assessments(
            workspace_id,
            {"limit": caller.page_size(limit), "offset": offset},
            work_item_id=work_item_id,
        )
        return _ASSESSMENTS.validate_python(
            page_document(page, export_assessment_applicability)
        )


def _add_work_view(
    view: OutcomeWorkView,
    operation_id: str,
    read: Callable[[WorkManager, UUID, OutcomeWorkQueryInput], Page[WorkItem]],
) -> None:
    def get(
        workspace_id: UUID, command: OutcomeWorkQueryInput, caller: Caller
    ) -> schema.WorkItemPage:
        query: OutcomeWorkQueryInput = {
            **command,
            "limit": caller.page_size(command.get("limit")),
        }
        with caller.workspace(workspace_id, _access(query)) as op:
            return export_work_item_page(read(op.manager, workspace_id, query))

    router.add_api_route(
        f"/outcomes/work/{view}/query", get, methods=["POST"], operation_id=operation_id
    )


_add_work_view("verified", "list_verified_work", WorkManager.list_verified_work)
_add_work_view("unverified", "list_unverified_work", WorkManager.list_unverified_work)
_add_work_view(
    "stale-verification", "list_stale_verification", WorkManager.list_stale_verification
)
_add_work_view(
    "stale-acceptance", "list_stale_acceptance", WorkManager.list_stale_acceptance
)
_add_work_view("rejected", "list_rejected_outcomes", WorkManager.list_rejected_outcomes)
_add_work_view(
    "requires-reassessment",
    "list_work_requiring_reassessment",
    WorkManager.list_work_requiring_reassessment,
)
_add_work_view(
    "requires-verification",
    "list_work_requiring_verification",
    WorkManager.list_work_requiring_verification,
)
_add_work_view(
    "requires-acceptance",
    "list_work_requiring_acceptance",
    WorkManager.list_work_requiring_acceptance,
)
_add_work_view(
    "completed-unverified",
    "list_completed_unverified_work",
    WorkManager.list_completed_unverified_work,
)


@router.post("/outcomes/summary", operation_id="get_workspace_outcome_summary")
def workspace_summary(
    workspace_id: UUID, command: OutcomeWorkQueryInput, caller: Caller
) -> schema.OutcomeScopeSummary:
    with caller.workspace(workspace_id, _access(command)) as op:
        return export_outcome_scope_summary(
            op.manager.get_workspace_outcome_summary(workspace_id, command)
        )


@router.post(
    "/collections/{collection_id}/outcome/summary",
    operation_id="get_collection_outcome_summary",
)
def collection_summary(
    workspace_id: UUID,
    collection_id: UUID,
    command: OutcomeWorkQueryInput,
    caller: Caller,
) -> schema.OutcomeScopeSummary:
    with caller.workspace(workspace_id, _access(command)) as op:
        op.manager.get_collection(
            workspace_id,
            collection_id,
            include_archived=command.get("archive_state", "active") != "active",
            include_deleted=command.get("deletion_state", "active") != "active",
        )
        return export_outcome_scope_summary(
            op.manager.get_collection_outcome_summary(
                workspace_id, collection_id, command
            )
        )


def _add_scoped_summary(
    scope: OutcomeSummaryScope,
    operation_id: str,
    read: Callable[
        [WorkManager, UUID, UUID, OutcomeWorkQueryInput], OutcomeScopeSummary
    ],
) -> None:
    def get(
        workspace_id: UUID,
        work_item_id: UUID,
        command: OutcomeWorkQueryInput,
        caller: Caller,
    ) -> schema.OutcomeScopeSummary:
        with caller.workspace(workspace_id, _access(command)) as op:
            op.manager.get_work_item(
                workspace_id,
                work_item_id,
                include_archived=command.get("archive_state", "active") != "active",
                include_deleted=command.get("deletion_state", "active") != "active",
            )
            return export_outcome_scope_summary(
                read(op.manager, workspace_id, work_item_id, command)
            )

    router.add_api_route(
        _WORK + f"/outcome/summary/{scope}",
        get,
        methods=["POST"],
        operation_id=operation_id,
    )


_add_scoped_summary(
    "children",
    "get_child_verification_summary",
    WorkManager.get_child_verification_summary,
)
_add_scoped_summary(
    "descendants",
    "get_descendant_verification_summary",
    WorkManager.get_descendant_verification_summary,
)
_add_scoped_summary(
    "project", "get_project_outcome_summary", WorkManager.get_project_outcome_summary
)
