from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.discovery.labels import CreateLabel, LabelPatch
from work_manager.application.discovery.outputs import export_label, export_label_link
from work_manager.application.outputs import page_document
from work_manager.application.relationships.validation import RelationshipEndpoint
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext
from work_manager.core.labels import Label
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.interfaces.requests import (
    DetachLabel,
    OffsetPage,
    PatchInput,
    VersionInput,
)
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    HISTORY,
    READ,
    VERSION_HEADER,
    WRITE,
    Caller,
    expected_version,
    set_etag,
)

router = APIRouter(
    prefix="/workspaces/{workspace_id}", tags=["Labels"], responses=ERROR_RESPONSES
)
_LABEL = "/labels/{label_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_LABELS = TypeAdapter(OffsetPage[schema.Label])
_TARGETS = TypeAdapter(OffsetPage[schema.ResourceRef])


def _label_target(target: RelationshipEndpoint) -> ResourceRef:
    return ResourceRef(ResourceKind(target["kind"]), target["id"])


@router.get("/labels", operation_id="list_labels")
def list_labels(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    include_archived: bool = False,
) -> OffsetPage[schema.Label]:
    with caller.workspace(workspace_id, HISTORY if include_archived else READ) as op:
        page = op.manager.list_labels(
            workspace_id,
            {
                "limit": caller.page_size(limit),
                "offset": offset,
                "include_archived": include_archived,
            },
        )
        return _LABELS.validate_python(page_document(page, export_label))


@router.post("/labels", operation_id="create_label", status_code=201)
def create_label(
    workspace_id: UUID, command: CreateLabel, caller: Caller, response: Response
) -> schema.Label:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.create_label(workspace_id, command, op.context)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/labels/{result.id}"
    )
    set_etag(response, result.version)
    return export_label(result)


@router.get(_LABEL, operation_id="get_label")
def get_label(
    workspace_id: UUID,
    label_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
) -> schema.Label:
    with caller.workspace(workspace_id, HISTORY if include_archived else READ) as op:
        result = op.manager.get_label(
            workspace_id, label_id, include_archived=include_archived
        )
    set_etag(response, result.version)
    return export_label(result)


@router.patch(_LABEL, operation_id="update_label")
def update_label(
    workspace_id: UUID,
    label_id: UUID,
    command: PatchInput[LabelPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Label:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.update_label(
            workspace_id,
            label_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_label(result)


def _availability(
    action: str, mutate: Callable[[WorkManager, UUID, UUID, int, CallerContext], Label]
) -> None:
    def change(
        workspace_id: UUID,
        label_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.Label:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = mutate(op.manager, workspace_id, label_id, version, op.context)
        set_etag(response, result.version)
        return export_label(result)

    router.add_api_route(
        _LABEL + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_label",
    )


_availability("archive", WorkManager.archive_label)
_availability("restore", WorkManager.restore_label)


@router.post(_LABEL + "/actions/attach", operation_id="attach_label")
def attach_label(
    workspace_id: UUID,
    label_id: UUID,
    target: Annotated[RelationshipEndpoint, Body()],
    caller: Caller,
    response: Response,
) -> schema.LabelLink:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.attach_label(
            workspace_id, label_id, _label_target(target), op.context
        )
    set_etag(response, result.version)
    return export_label_link(result)


@router.post(_LABEL + "/actions/detach", operation_id="detach_label")
def detach_label(
    workspace_id: UUID,
    label_id: UUID,
    command: DetachLabel,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.LabelLink:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.detach_label(
            workspace_id,
            label_id,
            _label_target(command.target),
            op.context,
            expected_version=expected_version(
                request, if_match, command.expected_version
            ),
        )
    set_etag(response, result.version)
    return export_label_link(result)


@router.get(_LABEL + "/targets", operation_id="list_labeled_resources")
def list_targets(
    workspace_id: UUID,
    label_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    historical: bool = False,
) -> OffsetPage[schema.ResourceRef]:
    with caller.workspace(workspace_id, HISTORY if historical else READ) as op:
        page = op.manager.list_labeled_resources(
            workspace_id,
            label_id,
            {"limit": caller.page_size(limit), "offset": offset},
            historical=historical,
        )
        return _TARGETS.validate_python(page_document(page, structured_document))


@router.post("/resource-labels/query", operation_id="list_resource_labels")
def resource_labels(
    workspace_id: UUID,
    target: Annotated[RelationshipEndpoint, Body()],
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    historical: bool = False,
) -> OffsetPage[schema.Label]:
    with caller.workspace(workspace_id, HISTORY if historical else READ) as op:
        page = op.manager.list_resource_labels(
            workspace_id,
            _label_target(target),
            {"limit": caller.page_size(limit), "offset": offset},
            historical=historical,
        )
        return _LABELS.validate_python(page_document(page, export_label))
