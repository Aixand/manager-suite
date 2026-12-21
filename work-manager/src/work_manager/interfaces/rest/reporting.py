from typing import Protocol
from uuid import UUID

from fastapi import APIRouter
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.discovery.context_models import ContextOptions
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext, Pagination
from work_manager.application.visibility import VisibilityInput
from work_manager.core.documentation import DocumentationExport
from work_manager.core.outcome_documents import structured_document
from work_manager.interfaces.discovery import context_access
from work_manager.interfaces.reporting import (
    ADRMarkdownRequest,
    ADRReport,
    ClassifiedProjectReport,
    ClassifiedReport,
    DecisionLog,
    OutcomeReport,
    ProjectReport,
    ReleaseReport,
    ResourceReport,
    ResourceReportRequest,
    WorkDefinitionReport,
)
from work_manager.interfaces.requests import HandoverRequest, VerificationRequest
from work_manager.interfaces.rest.boundary import ERROR_RESPONSES, HISTORY, READ, Caller

router = APIRouter(
    prefix="/workspaces/{workspace_id}/reports",
    tags=["Reports"],
    responses=ERROR_RESPONSES,
)
_DOCUMENT = TypeAdapter(schema.DocumentationExport)
_MARKDOWN = TypeAdapter(str)


def _report(
    document: DocumentationExport, caller: Caller
) -> schema.DocumentationExport:
    result = _DOCUMENT.validate_python(structured_document(document))
    _check_report_size(len(_DOCUMENT.dump_json(result)), caller)
    return result


def _check_report_size(size: int, caller: Caller) -> None:
    maximum = caller.settings.maximum_export_bytes
    if size > maximum:
        raise WorkManagerError(
            ErrorCode.EXPORT_LIMIT_EXCEEDED,
            "The report exceeds the configured byte budget",
            {"limit": maximum},
        )


def _project_options(caller: Caller, command: HandoverRequest) -> ContextOptions:
    options: ContextOptions = {"profile": "handover", **command.options}
    budget = options.get("budget", {})
    maximum = caller.settings.maximum_context_bytes
    selected = budget.get("maximum_serialized_bytes", maximum)
    if selected > maximum:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "Context byte limit exceeds the server maximum",
            {"limit": maximum},
        )
    options["budget"] = {**budget, "maximum_serialized_bytes": selected}
    return options


def _project_access(
    command: HandoverRequest, options: ContextOptions
) -> frozenset[Capability]:
    return context_access(
        {**options, "subject": {"kind": "work_item", "id": command.project_id}}
    )


class ProjectReader(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        scope: UUID,
        identifier: UUID,
        options: ContextOptions,
        /,
        *,
        context: CallerContext,
    ) -> DocumentationExport: ...


class ClassifiedReader(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        scope: UUID,
        identifier: UUID,
        label: UUID,
        options: ContextOptions,
        /,
        *,
        context: CallerContext,
    ) -> DocumentationExport: ...


class WorkReportReader(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        scope: UUID,
        identifier: UUID,
        /,
        *,
        limit: int,
        visibility: VisibilityInput,
        context: CallerContext,
    ) -> DocumentationExport: ...


class ResourceReader(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        scope: UUID,
        identifier: UUID,
        /,
        *,
        visibility: VisibilityInput,
        context: CallerContext,
    ) -> DocumentationExport: ...


def _project_report(
    report: ProjectReport, operation_id: str, render: ProjectReader
) -> None:
    def get(
        workspace_id: UUID, command: HandoverRequest, caller: Caller
    ) -> schema.DocumentationExport:
        options = _project_options(caller, command)
        required = (
            HISTORY if report == "change-log" else _project_access(command, options)
        )
        with caller.workspace(workspace_id, required) as op:
            value = render(
                op.manager,
                workspace_id,
                command.project_id,
                options,
                context=op.context,
            )
            return _report(value, caller)

    router.add_api_route(f"/{report}", get, methods=["POST"], operation_id=operation_id)


def _classified_report(
    report: ClassifiedReport, operation_id: str, render: ClassifiedReader
) -> None:
    def get(
        workspace_id: UUID, command: ClassifiedProjectReport, caller: Caller
    ) -> schema.DocumentationExport:
        options = _project_options(caller, command)
        with caller.workspace(workspace_id, _project_access(command, options)) as op:
            value = render(
                op.manager,
                workspace_id,
                command.project_id,
                command.label_id,
                options,
                context=op.context,
            )
            return _report(value, caller)

    router.add_api_route(f"/{report}", get, methods=["POST"], operation_id=operation_id)


def _work_report(
    report: OutcomeReport, operation_id: str, render: WorkReportReader
) -> None:
    def get(
        workspace_id: UUID, command: VerificationRequest, caller: Caller
    ) -> schema.DocumentationExport:
        # These documents include recorded earlier assessments, acceptance or activity.
        with caller.workspace(workspace_id, HISTORY) as op:
            value = render(
                op.manager,
                workspace_id,
                command.work_item_id,
                visibility=command.visibility,
                limit=caller.page_size(command.limit),
                context=op.context,
            )
            return _report(value, caller)

    router.add_api_route(f"/{report}", get, methods=["POST"], operation_id=operation_id)


def _resource_report(
    report: ResourceReport, operation_id: str, render: ResourceReader
) -> None:
    def get(
        workspace_id: UUID, command: ResourceReportRequest, caller: Caller
    ) -> schema.DocumentationExport:
        required = READ if command.visibility == "available" else HISTORY
        with caller.workspace(workspace_id, required) as op:
            value = render(
                op.manager,
                workspace_id,
                command.identifier,
                visibility=command.visibility,
                context=op.context,
            )
            return _report(value, caller)

    router.add_api_route(f"/{report}", get, methods=["POST"], operation_id=operation_id)


_project_report(
    "handover", "render_project_handover", WorkManager.render_project_handover
)
_project_report(
    "overview", "render_project_overview", WorkManager.render_project_overview
)
_project_report(
    "status", "render_project_status_report", WorkManager.render_project_status_report
)
_project_report("change-log", "render_change_log", WorkManager.render_change_log)
_classified_report(
    "known-issues", "render_known_issues_report", WorkManager.render_known_issues_report
)
_classified_report(
    "technical-debt",
    "render_technical_debt_report",
    WorkManager.render_technical_debt_report,
)
_work_report(
    "verification", "export_verification_report", WorkManager.export_verification_report
)
_work_report(
    "traceability", "export_traceability_matrix", WorkManager.export_traceability_matrix
)
_work_report(
    "evidence-register",
    "export_evidence_register",
    WorkManager.export_evidence_register,
)
_work_report(
    "acceptance", "export_acceptance_report", WorkManager.export_acceptance_report
)
_work_report("outcome", "render_outcome_markdown", WorkManager.render_outcome_markdown)
_work_report("work-trace", "export_work_trace", WorkManager.export_work_trace)
_resource_report(
    "work", "render_work_item_markdown", WorkManager.render_work_item_markdown
)
_resource_report(
    "knowledge",
    "render_knowledge_record_markdown",
    WorkManager.render_knowledge_record_markdown,
)
_resource_report(
    "work-result",
    "render_work_result_markdown",
    WorkManager.render_work_result_markdown,
)


@router.post("/work-definition", operation_id="render_work_definition_markdown")
def work_definition(
    workspace_id: UUID, command: WorkDefinitionReport, caller: Caller
) -> schema.DocumentationExport:
    required = (
        READ
        if command.visibility == "available" and command.definition_revision is None
        else HISTORY
    )
    with caller.workspace(workspace_id, required) as op:
        value = op.manager.render_work_definition_markdown(
            workspace_id,
            command.work_item_id,
            visibility=command.visibility,
            definition_revision=command.definition_revision,
            context=op.context,
        )
        return _report(value, caller)


@router.post("/release", operation_id="render_release_summary")
def release(
    workspace_id: UUID, command: ReleaseReport, caller: Caller
) -> schema.DocumentationExport:
    required = READ if command.visibility == "available" else HISTORY
    with caller.workspace(workspace_id, required) as op:
        value = op.manager.render_release_summary(
            workspace_id,
            command.collection_id,
            visibility=command.visibility,
            limit=caller.page_size(command.limit),
            context=op.context,
        )
        return _report(value, caller)


@router.post("/adr", operation_id="export_adr")
def adr(
    workspace_id: UUID, command: ADRReport, caller: Caller
) -> schema.DocumentationExport:
    required = (
        READ
        if command.visibility == "available" and not command.include_history
        else HISTORY
    )
    with caller.workspace(workspace_id, required) as op:
        value = op.manager.export_adr(
            workspace_id,
            command.decision_id,
            visibility=command.visibility,
            include_history=command.include_history,
            limit=caller.page_size(command.limit),
            context=op.context,
        )
        return _report(value, caller)


@router.post("/decision-log", operation_id="export_decision_log")
def decision_log(
    workspace_id: UUID, command: DecisionLog, caller: Caller
) -> schema.DocumentationExport:
    with caller.workspace(workspace_id, HISTORY) as op:
        value = op.manager.export_decision_log(
            workspace_id,
            project_id=command.project_id,
            selection=command.selection,
            limit=caller.page_size(command.limit),
            context=op.context,
        )
        return _report(value, caller)


@router.post("/adr/markdown", operation_id="render_adr_markdown")
def adr_markdown(
    workspace_id: UUID, command: ADRMarkdownRequest, caller: Caller
) -> str:
    """Render an ADR with related-work pagination and workspace history access."""
    requested = command.related_work_page or {}
    page: Pagination = {
        **requested,
        "limit": caller.page_size(requested.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        markdown = op.manager.render_adr_markdown(
            workspace_id,
            command.decision_id,
            include_archived=command.include_archived,
            related_work_page=page,
        )
        _check_report_size(len(_MARKDOWN.dump_json(markdown)), caller)
        return markdown
