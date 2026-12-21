"""Typed bindings for documentation operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.documentation.projects import ProjectDocumentation
from work_manager.application.documentation.resources import ResourceDocumentation
from work_manager.application.documentation.traceability import (
    TraceabilityDocumentation,
)
from work_manager.delegation import Methods


def _projects(ctx: ServiceContext) -> ProjectDocumentation:
    return ProjectDocumentation(ctx.storage)


projects = Methods(_projects)
render_project_overview = projects(ProjectDocumentation.render_project_overview)
render_project_handover = projects(ProjectDocumentation.render_project_handover)
render_project_status_report = projects(
    ProjectDocumentation.render_project_status_report
)
render_change_log = projects(ProjectDocumentation.render_change_log)
render_known_issues_report = projects(ProjectDocumentation.render_known_issues_report)
render_technical_debt_report = projects(
    ProjectDocumentation.render_technical_debt_report
)
render_release_summary = projects(ProjectDocumentation.render_release_summary)


def _traceability(ctx: ServiceContext) -> TraceabilityDocumentation:
    return TraceabilityDocumentation(ctx.storage)


traceability = Methods(_traceability)
export_work_trace = traceability(TraceabilityDocumentation.export_work_trace)
export_traceability_matrix = traceability(
    TraceabilityDocumentation.export_traceability_matrix
)
export_evidence_register = traceability(
    TraceabilityDocumentation.export_evidence_register
)
export_verification_report = traceability(
    TraceabilityDocumentation.export_verification_report
)
export_acceptance_report = traceability(
    TraceabilityDocumentation.export_acceptance_report
)
render_outcome_markdown = traceability(
    TraceabilityDocumentation.render_outcome_markdown
)


def _resources(ctx: ServiceContext) -> ResourceDocumentation:
    return ResourceDocumentation(ctx.storage)


resources = Methods(_resources)
render_work_item_markdown = resources(ResourceDocumentation.render_work_item_markdown)
render_knowledge_record_markdown = resources(
    ResourceDocumentation.render_knowledge_record_markdown
)
render_work_result_markdown = resources(
    ResourceDocumentation.render_work_result_markdown
)
render_work_definition_markdown = resources(
    ResourceDocumentation.render_work_definition_markdown
)
export_adr = resources(ResourceDocumentation.export_adr)
export_decision_log = resources(ResourceDocumentation.export_decision_log)
export_project_decisions = resources(ResourceDocumentation.export_project_decisions)
export_workspace_decisions = resources(ResourceDocumentation.export_workspace_decisions)
