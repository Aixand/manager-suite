from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.history.outputs import export_revision
from work_manager.application.outputs import page_document
from work_manager.application.productivity_outputs import (
    export_template_context,
    export_template_instantiation,
    export_template_plan,
    export_work_template,
)
from work_manager.application.service import WorkManager
from work_manager.application.templates.cloning import (
    CloneInput,
    CreateTemplateFromWork,
    DuplicationInput,
    TemplateExtractionInput,
)
from work_manager.application.templates.models import (
    CreateWorkTemplate,
    TemplateInstantiationInput,
    WorkTemplate,
    WorkTemplatePatch,
)
from work_manager.application.validation import CallerContext
from work_manager.interfaces.productivity import (
    ClonePreviewDocument,
    export_clone_preview,
)
from work_manager.interfaces.requests import OffsetPage, PatchInput, VersionInput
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
    prefix="/workspaces/{workspace_id}",
    tags=["Templates and cloning"],
    responses=ERROR_RESPONSES,
)
_TEMPLATES = "/templates"
_TEMPLATE = _TEMPLATES + "/{template_id}"
_WORK = "/work-items/{work_item_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_TEMPLATE_PAGE = TypeAdapter(OffsetPage[schema.WorkTemplate])
_INSTANTIATIONS = TypeAdapter(schema.TemplateInstantiationPage)
_REVISIONS = TypeAdapter(schema.ProductivityRevisionPage)


class TemplateStateChange(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        scope: UUID,
        template: UUID,
        version: int,
        /,
        *,
        idempotency_key: str | None,
        context: CallerContext,
    ) -> WorkTemplate: ...


@router.get(_TEMPLATES, operation_id="list_work_templates")
def list_templates(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    include_inactive: bool = False,
) -> OffsetPage[schema.WorkTemplate]:
    with caller.workspace(workspace_id, HISTORY if include_inactive else READ) as op:
        page = op.manager.list_work_templates(
            workspace_id,
            {
                "limit": caller.page_size(limit),
                "offset": offset,
                "include_inactive": include_inactive,
            },
        )
        return _TEMPLATE_PAGE.validate_python(page_document(page, export_work_template))


@router.post(_TEMPLATES, operation_id="create_work_template", status_code=201)
def create_template(
    workspace_id: UUID,
    command: CreateWorkTemplate,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkTemplate:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.create_work_template(
            workspace_id,
            command,
            idempotency_key=op.idempotency_key(key),
            context=op.context,
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/templates/{result.id}"
    )
    set_etag(response, result.version)
    return export_work_template(result)


@router.get(_TEMPLATE, operation_id="get_work_template")
def get_template(
    workspace_id: UUID,
    template_id: UUID,
    caller: Caller,
    response: Response,
    include_inactive: bool = False,
) -> schema.WorkTemplate:
    with caller.workspace(workspace_id, HISTORY if include_inactive else READ) as op:
        result = op.manager.get_work_template(
            workspace_id, template_id, include_inactive=include_inactive
        )
    set_etag(response, result.version)
    return export_work_template(result)


@router.patch(_TEMPLATE, operation_id="update_work_template")
def update_template(
    workspace_id: UUID,
    template_id: UUID,
    command: PatchInput[WorkTemplatePatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkTemplate:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.update_work_template(
            workspace_id,
            template_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            idempotency_key=op.idempotency_key(key),
            context=op.context,
        )
    set_etag(response, result.version)
    return export_work_template(result)


def _template_action(action: str, method: TemplateStateChange) -> None:
    def change(
        workspace_id: UUID,
        template_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
        key: IDEMPOTENCY_HEADER = None,
    ) -> schema.WorkTemplate:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = method(
                op.manager,
                workspace_id,
                template_id,
                version,
                idempotency_key=op.idempotency_key(key),
                context=op.context,
            )
        set_etag(response, result.version)
        return export_work_template(result)

    router.add_api_route(
        _TEMPLATE + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_work_template",
    )


_template_action("deactivate", WorkManager.deactivate_work_template)
_template_action("reactivate", WorkManager.reactivate_work_template)


@router.post(
    _TEMPLATE + "/instantiations/preview", operation_id="preview_template_instantiation"
)
def preview_instantiation(
    workspace_id: UUID,
    template_id: UUID,
    command: TemplateInstantiationInput,
    caller: Caller,
) -> schema.TemplatePlan:
    """Compile a bounded template plan at a validated placement."""
    with caller.workspace(workspace_id, READ) as op:
        return export_template_plan(
            op.manager.preview_template_instantiation(
                workspace_id,
                template_id,
                command,
                context=op.context,
            )
        )


@router.post(
    _TEMPLATE + "/instantiations",
    operation_id="instantiate_work_template",
    status_code=201,
)
def instantiate(
    workspace_id: UUID,
    template_id: UUID,
    command: TemplateInstantiationInput,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.TemplateInstantiation:
    """Create the complete template tree in one application operation."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.instantiate_work_template(
            workspace_id,
            template_id,
            command,
            idempotency_key=op.idempotency_key(key),
            context=op.context,
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.root_id}"
    )
    return export_template_instantiation(result)


@router.get(_TEMPLATE + "/revisions", operation_id="list_template_revisions")
def template_revisions(
    workspace_id: UUID,
    template_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.ProductivityRevisionPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_template_revisions(
            workspace_id,
            template_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _REVISIONS.validate_python(page_document(page, export_revision))


@router.get(_TEMPLATE + "/instantiations", operation_id="list_template_instantiations")
def template_instantiations(
    workspace_id: UUID,
    template_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.TemplateInstantiationPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_template_instantiations(
            workspace_id,
            template_id,
            {"limit": caller.page_size(limit), "offset": offset},
            context=op.context,
        )
        return _INSTANTIATIONS.validate_python(
            page_document(page, export_template_instantiation)
        )


@router.get(_TEMPLATE + "/context", operation_id="get_template_context")
def template_context(
    workspace_id: UUID,
    template_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.TemplateContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_template_context(
            op.manager.get_template_context(
                workspace_id,
                template_id,
                {"limit": caller.page_size(limit, default=20), "offset": offset},
                context=op.context,
            )
        )


@router.post(_WORK + "/clone/preview", operation_id="preview_work_subtree_clone")
def preview_clone(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CloneInput,
    caller: Caller,
) -> ClonePreviewDocument:
    with caller.workspace(workspace_id, READ) as op:
        return export_clone_preview(
            op.manager.preview_work_subtree_clone(
                workspace_id, work_item_id, command, context=op.context
            )
        )


@router.post(_WORK + "/clone", operation_id="clone_work_subtree", status_code=201)
def clone(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CloneInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.TemplateInstantiation:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        source_version = expected_version(
            request, if_match, command.get("source_version")
        )
        result = op.manager.clone_work_subtree(
            workspace_id,
            work_item_id,
            {**command, "source_version": source_version},
            idempotency_key=op.idempotency_key(key),
            context=op.context,
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.root_id}"
    )
    return export_template_instantiation(result)


@router.post(_WORK + "/duplicate/preview", operation_id="preview_work_duplication")
def preview_duplicate(
    workspace_id: UUID,
    work_item_id: UUID,
    command: DuplicationInput,
    caller: Caller,
) -> ClonePreviewDocument:
    with caller.workspace(workspace_id, READ) as op:
        return export_clone_preview(
            op.manager.preview_work_duplication(
                workspace_id, work_item_id, command, context=op.context
            )
        )


@router.post(_WORK + "/duplicate", operation_id="duplicate_work_item", status_code=201)
def duplicate_work(
    workspace_id: UUID,
    work_item_id: UUID,
    command: DuplicationInput,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.TemplateInstantiation:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        source_version = expected_version(
            request, if_match, command.get("source_version")
        )
        result = op.manager.duplicate_work_item(
            workspace_id,
            work_item_id,
            {**command, "source_version": source_version},
            idempotency_key=op.idempotency_key(key),
            context=op.context,
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.root_id}"
    )
    return export_template_instantiation(result)


@router.post(_WORK + "/template/preview", operation_id="preview_template_from_work")
def preview_extraction(
    workspace_id: UUID,
    work_item_id: UUID,
    command: TemplateExtractionInput,
    caller: Caller,
) -> ClonePreviewDocument:
    with caller.workspace(workspace_id, READ) as op:
        return export_clone_preview(
            op.manager.preview_template_from_work(
                workspace_id, work_item_id, command, context=op.context
            )
        )


@router.post(
    _WORK + "/template", operation_id="create_template_from_work", status_code=201
)
def extract_template(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CreateTemplateFromWork,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkTemplate:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        source_version = expected_version(
            request, if_match, command.get("source_version")
        )
        result = op.manager.create_template_from_work(
            workspace_id,
            work_item_id,
            {**command, "source_version": source_version},
            idempotency_key=op.idempotency_key(key),
            context=op.context,
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/templates/{result.id}"
    )
    set_etag(response, result.version)
    return export_work_template(result)
