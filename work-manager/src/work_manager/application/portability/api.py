"""Typed bindings for portability operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.portability.export import PortabilityExportOperations
from work_manager.application.portability.importing import PortabilityImportOperations
from work_manager.application.portability.validation import (
    PortabilityValidationOperations,
)
from work_manager.delegation import Methods


def _importing(ctx: ServiceContext) -> PortabilityImportOperations:
    return PortabilityImportOperations(ctx.storage)


importing = Methods(_importing)
execute_import = importing(PortabilityImportOperations.execute_import)
apply_import = importing(PortabilityImportOperations.apply_import)
get_import_result = importing(PortabilityImportOperations.get_import_result)


def _validation(ctx: ServiceContext) -> PortabilityValidationOperations:
    return PortabilityValidationOperations(ctx.storage)


validation = Methods(_validation)
inspect_import_package = validation(
    PortabilityValidationOperations.inspect_import_package
)
validate_import_package = validation(
    PortabilityValidationOperations.validate_import_package
)
prepare_import_plan = validation(PortabilityValidationOperations.prepare_import_plan)
preview_import = validation(PortabilityValidationOperations.preview_import)


def _export(ctx: ServiceContext) -> PortabilityExportOperations:
    return PortabilityExportOperations(ctx.storage)


export = Methods(_export)
export_workspace = export(PortabilityExportOperations.export_workspace)
preview_workspace_export = export(PortabilityExportOperations.preview_workspace_export)
export_work_item = export(PortabilityExportOperations.export_work_item)
export_work_subtree = export(PortabilityExportOperations.export_work_subtree)
export_project = export(PortabilityExportOperations.export_project)
export_collection = export(PortabilityExportOperations.export_collection)
export_selected_resources = export(
    PortabilityExportOperations.export_selected_resources
)
preview_selective_export = export(PortabilityExportOperations.preview_selective_export)
