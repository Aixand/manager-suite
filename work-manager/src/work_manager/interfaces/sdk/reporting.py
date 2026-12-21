from uuid import UUID

from pydantic import BaseModel, TypeAdapter

from work_manager import schema
from work_manager.interfaces.client_transport import Transport, workspace_path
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

_DOCUMENT = TypeAdapter(schema.DocumentationExport)
_MARKDOWN = TypeAdapter(str)
_PROJECT = TypeAdapter(ProjectReport)
_CLASSIFIED = TypeAdapter(ClassifiedReport)
_OUTCOME = TypeAdapter(OutcomeReport)
_RESOURCE = TypeAdapter(ResourceReport)


class Reports:
    """Render structured documentation over the authenticated REST interface."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def project(
        self, workspace_id: UUID, report: ProjectReport, command: HandoverRequest
    ) -> schema.DocumentationExport:
        return self._get(workspace_id, _PROJECT.validate_python(report), command)

    def classified(
        self,
        workspace_id: UUID,
        report: ClassifiedReport,
        command: ClassifiedProjectReport,
    ) -> schema.DocumentationExport:
        return self._get(workspace_id, _CLASSIFIED.validate_python(report), command)

    def outcome(
        self, workspace_id: UUID, report: OutcomeReport, command: VerificationRequest
    ) -> schema.DocumentationExport:
        return self._get(workspace_id, _OUTCOME.validate_python(report), command)

    def resource(
        self, workspace_id: UUID, report: ResourceReport, command: ResourceReportRequest
    ) -> schema.DocumentationExport:
        return self._get(workspace_id, _RESOURCE.validate_python(report), command)

    def work_definition(
        self, workspace_id: UUID, command: WorkDefinitionReport
    ) -> schema.DocumentationExport:
        return self._get(workspace_id, "work-definition", command)

    def release(
        self, workspace_id: UUID, command: ReleaseReport
    ) -> schema.DocumentationExport:
        return self._get(workspace_id, "release", command)

    def adr(self, workspace_id: UUID, command: ADRReport) -> schema.DocumentationExport:
        return self._get(workspace_id, "adr", command)

    def adr_markdown(self, workspace_id: UUID, command: ADRMarkdownRequest) -> str:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/reports/adr/markdown",
            _MARKDOWN,
            document=command.model_dump(mode="json"),
        )

    def decisions(
        self, workspace_id: UUID, command: DecisionLog | None = None
    ) -> schema.DocumentationExport:
        return self._get(workspace_id, "decision-log", command or DecisionLog())

    def _get(
        self, workspace_id: UUID, report: str, command: BaseModel
    ) -> schema.DocumentationExport:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + f"/reports/{report}",
            _DOCUMENT,
            document=command.model_dump(mode="json"),
        )
