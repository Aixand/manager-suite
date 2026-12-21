from uuid import UUID

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.portability.codec import parse_package
from work_manager.application.portability.export import ExportConfiguration
from work_manager.application.portability.validation import ImportResult
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.interfaces.discovery import HISTORICAL_FAMILIES, HISTORY, query_access
from work_manager.interfaces.execution import AuthorizedApplication
from work_manager.interfaces.requests import (
    ExportRequest,
    ImportExecution,
    ImportPreview,
    ImportRequest,
)


def export_package(
    operation: AuthorizedApplication,
    workspace_id: UUID,
    command: ExportRequest,
    max_bytes: int,
) -> schema.PortabilityPackage:
    options: ExportConfiguration = {**command.options}
    selected = options.get("max_bytes", max_bytes)
    if selected > max_bytes:
        raise WorkManagerError(
            ErrorCode.EXPORT_LIMIT_EXCEEDED,
            "Export limit exceeds the configured maximum",
            {"limit": max_bytes},
        )
    options["max_bytes"] = selected
    default = (
        "full"
        if command.kind == "workspace" or "history" in options.get("include", [])
        else "current_state"
    )
    if (
        options.get("profile", default) != "definition"
        or options.get("visibility", "available") != "available"
        or (command.query is not None and query_access(command.query) == HISTORY)
        or any(target["kind"] in HISTORICAL_FAMILIES for target in command.targets)
    ):
        operation.require(Capability.HISTORY_READ)
    return export_from_scope(
        operation.manager, workspace_id, command, options, context=operation.context
    )


def export_from_scope(
    manager: WorkManager,
    workspace_id: UUID,
    command: ExportRequest,
    options: ExportConfiguration,
    *,
    context: CallerContext,
) -> schema.PortabilityPackage:
    identifier = command.identifier
    if (
        command.kind == "workspace"
        and identifier is None
        and not command.targets
        and command.query is None
    ):
        return manager.export_workspace(workspace_id, options, context=context)
    if (
        command.kind in {"work_item", "work_subtree", "project", "collection"}
        and identifier is not None
        and not command.targets
        and command.query is None
    ):
        methods = {
            "work_item": manager.export_work_item,
            "work_subtree": manager.export_work_subtree,
            "project": manager.export_project,
            "collection": manager.export_collection,
        }
        return methods[command.kind](workspace_id, identifier, options, context=context)
    if identifier is None and (
        (command.kind == "query" and command.query is not None and not command.targets)
        or (command.kind == "selection" and command.targets and command.query is None)
    ):
        refs = tuple(
            ResourceRef(ResourceKind(target["kind"]), target["id"])
            for target in command.targets
        )
        return manager.export_selected_resources(
            workspace_id, refs, options, query=command.query, context=context
        )
    raise WorkManagerError(
        ErrorCode.INVALID_EXPORT_CONFIGURATION,
        "Export target does not match the selected scope",
    )


def _validated_package(
    scope: UUID,
    command: ImportRequest,
    operation: AuthorizedApplication,
    max_bytes: int,
) -> schema.PortabilityPackage:
    if command.configuration["target_workspace_id"] != scope:
        raise WorkManagerError(
            ErrorCode.INVALID_IMPORT_CONFIGURATION,
            "Import target must be the authorized workspace",
        )
    package = parse_package(command.package, maximum_bytes=max_bytes)
    if package["manifest"]["profile"] != "definition":
        operation.require(Capability.HISTORY_READ)
    return package


def preview_import(
    operation: AuthorizedApplication,
    scope: UUID,
    command: ImportRequest,
    max_bytes: int,
) -> ImportPreview:
    package = _validated_package(scope, command, operation, max_bytes)
    plan = operation.manager.preview_import(
        package, command.configuration, context=operation.context
    )
    return ImportPreview(
        plan_id=plan.id,
        target_workspace_id=plan.target_workspace_id,
        target_generation=plan.target_generation,
        executable=plan.executable,
        validation=plan.validation,
        identity_mapping=plan.identity_mapping,
        conflicts=plan.conflicts,
    )


def apply_import(
    operation: AuthorizedApplication,
    scope: UUID,
    command: ImportExecution,
    max_bytes: int,
    key: str | None = None,
) -> ImportResult:
    package = _validated_package(scope, command, operation, max_bytes)
    return operation.manager.apply_import(
        package,
        command.configuration,
        command.plan_id,
        scope,
        command.target_generation,
        context=operation.context,
        idempotency_key=operation.idempotency_key(key),
    )
