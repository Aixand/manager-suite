from typing import NotRequired

from work_manager import schema
from work_manager.application.access import Capability, RequestContext
from work_manager.application.portability.validation import ImportResult
from work_manager.application.validation import IdempotencyKey
from work_manager.interfaces.mcp.registration import (
    Credential,
    Runtime,
    Scope,
    register_tool,
)
from work_manager.interfaces.portability import (
    apply_import,
    export_package,
    preview_import,
)
from work_manager.interfaces.requests import (
    ExportRequest,
    ImportExecution,
    ImportPreview,
    ImportRequest,
)

_EXPORT = frozenset({Capability.EXPORT})
_IMPORT = frozenset({Capability.IMPORT})


class ExportPackage(Scope):
    command: ExportRequest


class PreviewImport(Scope):
    command: ImportRequest


class ApplyImport(Scope):
    command: ImportExecution
    idempotency_key: NotRequired[IdempotencyKey]


def work_export(
    runtime: Runtime, token: Credential, context: RequestContext, data: ExportPackage
) -> schema.PortabilityPackage:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _EXPORT, context) as operation:
        return export_package(
            operation, workspace, data["command"], runtime.settings.maximum_export_bytes
        )


def work_preview_import(
    runtime: Runtime, token: Credential, context: RequestContext, data: PreviewImport
) -> ImportPreview:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _IMPORT, context) as operation:
        return preview_import(
            operation, workspace, data["command"], runtime.settings.maximum_import_bytes
        )


def work_import(
    runtime: Runtime, token: Credential, context: RequestContext, data: ApplyImport
) -> ImportResult:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(
        token, workspace, _IMPORT, context, write=True
    ) as operation:
        return apply_import(
            operation,
            workspace,
            data["command"],
            runtime.settings.maximum_import_bytes,
            data.get("idempotency_key"),
        )


PORTABILITY_TOOLS = (
    register_tool(
        work_export,
        ExportPackage,
        schema.PortabilityPackage,
        "Export an authorized workspace selection as a bounded JSON package.",
    ),
    register_tool(
        work_preview_import,
        PreviewImport,
        ImportPreview,
        "Validate a JSON package and preview its import into the selected workspace.",
    ),
    register_tool(
        work_import,
        ApplyImport,
        ImportResult,
        "Apply a validated package using its preview plan and target generation.",
        write=True,
    ),
)
