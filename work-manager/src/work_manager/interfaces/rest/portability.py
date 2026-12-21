import json
from uuid import UUID

from fastapi import APIRouter, Response

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.portability.codec import PackageInspection
from work_manager.application.portability.validation import (
    ImportResult,
    ImportValidationResult,
)
from work_manager.interfaces.portability import apply_import
from work_manager.interfaces.portability import export_package as build_export_package
from work_manager.interfaces.portability import preview_import as build_import_preview
from work_manager.interfaces.requests import (
    ExportRequest,
    ImportExecution,
    ImportPackageCheck,
    ImportPreview,
    ImportRequest,
)
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    IDEMPOTENCY_HEADER,
    Caller,
)

router = APIRouter(prefix="/workspaces/{workspace_id}", responses=ERROR_RESPONSES)
_EXPORT = frozenset({Capability.EXPORT})
_IMPORT = frozenset({Capability.IMPORT})


def _uploaded_document(command: ImportPackageCheck, maximum_bytes: int) -> str:
    try:
        document = json.dumps(command.package, allow_nan=False, separators=(",", ":"))
    except (ValueError, RecursionError) as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_PORTABILITY_PACKAGE,
            "Package contains invalid JSON values",
        ) from exc
    if len(document) > maximum_bytes:
        raise WorkManagerError(
            ErrorCode.PACKAGE_LIMIT_EXCEEDED,
            "Package byte limit was exceeded",
            {"limit": maximum_bytes},
        )
    return document


@router.post(
    "/imports/inspect", operation_id="inspect_import_package", tags=["Portability"]
)
def inspect_import_package(
    workspace_id: UUID, command: ImportPackageCheck, caller: Caller
) -> PackageInspection:
    """Read the uploaded package manifest and verify its integrity."""
    with caller.workspace(workspace_id, _IMPORT) as op:
        return op.manager.inspect_import_package(
            _uploaded_document(command, caller.settings.maximum_import_bytes)
        )


@router.post(
    "/imports/validate", operation_id="validate_import_package", tags=["Portability"]
)
def validate_import_package(
    workspace_id: UUID, command: ImportPackageCheck, caller: Caller
) -> ImportValidationResult:
    """Validate the uploaded package independently of target configuration."""
    with caller.workspace(workspace_id, _IMPORT) as op:
        return op.manager.validate_import_package(
            _uploaded_document(command, caller.settings.maximum_import_bytes)
        )


@router.post("/exports", operation_id="export_workspace_package", tags=["Portability"])
def export_package(
    workspace_id: UUID,
    command: ExportRequest,
    caller: Caller,
    response: Response,
    download: bool = False,
) -> schema.PortabilityPackage:
    """Export a complete, bounded portability package with its canonical manifest."""
    with caller.workspace(workspace_id, _EXPORT) as operation:
        package = build_export_package(
            operation, workspace_id, command, caller.settings.maximum_export_bytes
        )
    if download:
        response.headers["Content-Disposition"] = (
            f'attachment; filename="work-manager-{UUID(package["package_id"])}.json"'
        )
    return package


@router.post(
    "/exports/preview", operation_id="preview_workspace_package", tags=["Portability"]
)
def preview_export(
    workspace_id: UUID,
    command: ExportRequest,
    caller: Caller,
) -> schema.ExportManifest:
    """Check the export scope and report its manifest without downloading records."""
    with caller.workspace(workspace_id, _EXPORT) as operation:
        return build_export_package(
            operation, workspace_id, command, caller.settings.maximum_export_bytes
        )["manifest"]


@router.post("/imports/preview", operation_id="preview_import", tags=["Portability"])
def preview_import(
    workspace_id: UUID,
    command: ImportRequest,
    caller: Caller,
) -> ImportPreview:
    """Validate an uploaded package and check its target without persisting changes."""
    with caller.workspace(workspace_id, _IMPORT) as operation:
        return build_import_preview(
            operation, workspace_id, command, caller.settings.maximum_import_bytes
        )


@router.post("/imports/execute", operation_id="execute_import", tags=["Portability"])
def execute_import(
    workspace_id: UUID,
    command: ImportExecution,
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> ImportResult:
    """Revalidate the package and apply it at the previewed target generation."""
    with caller.workspace(workspace_id, _IMPORT, write=True) as operation:
        return apply_import(
            operation, workspace_id, command, caller.settings.maximum_import_bytes, key
        )


@router.get(
    "/imports/{operation_id}", operation_id="get_import_result", tags=["Portability"]
)
def import_result(
    workspace_id: UUID, operation_id: UUID, caller: Caller
) -> ImportResult:
    with caller.workspace(
        workspace_id, _IMPORT | {Capability.HISTORY_READ}
    ) as operation:
        return operation.manager.get_import_result(
            workspace_id, operation_id, context=operation.context
        )
