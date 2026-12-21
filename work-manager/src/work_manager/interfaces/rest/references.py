from collections.abc import Callable
from typing import Annotated, Protocol, TypeVar
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.knowledge.outputs import export_knowledge_record
from work_manager.application.outputs import export_work_item, page_document
from work_manager.application.queries import Page
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    CallerContext,
    ExternalReferenceInput,
    Pagination,
)
from work_manager.core.documents import reference_documents
from work_manager.core.work import ExternalReference
from work_manager.interfaces.requests import ChangeReference, OffsetPage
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
    prefix="/workspaces/{workspace_id}",
    tags=["External references"],
    responses=ERROR_RESPONSES,
)
_WORK = "/work-items/{target_id}/references"
_KNOWLEDGE = "/knowledge/{target_id}/references"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_REFERENCES = TypeAdapter(OffsetPage[schema.ExternalReference])
_T = TypeVar("_T", covariant=True)
_Document = TypeVar("_Document")


class ReferenceReader(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        workspace: UUID,
        target: UUID,
        page: Pagination,
        /,
        *,
        include_archived: bool,
        include_deleted: bool,
    ) -> Page[ExternalReference]: ...


class VersionedResource(Protocol):
    @property
    def version(self) -> int: ...


class ReferenceChange(Protocol[_T]):
    def __call__(
        self,
        manager: WorkManager,
        workspace: UUID,
        target: UUID,
        reference: ExternalReferenceInput,
        version: int,
        context: CallerContext,
        /,
        *,
        reason: str | None,
    ) -> _T: ...


def _read_references(path: str, operation_id: str, read: ReferenceReader) -> None:
    def get(
        workspace_id: UUID,
        target_id: UUID,
        caller: Caller,
        limit: _Limit = None,
        offset: _Offset = 0,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> OffsetPage[schema.ExternalReference]:
        required = HISTORY if include_archived or include_deleted else READ
        with caller.workspace(workspace_id, required) as op:
            page = read(
                op.manager,
                workspace_id,
                target_id,
                {"limit": caller.page_size(limit), "offset": offset},
                include_archived=include_archived,
                include_deleted=include_deleted,
            )
            return _REFERENCES.validate_python(
                page_document(page, lambda ref: reference_documents((ref,))[0])
            )

    router.add_api_route(path, get, methods=["GET"], operation_id=operation_id)


_Resource = TypeVar("_Resource", bound=VersionedResource)


def _change_reference(
    path: str,
    operation_id: str,
    change: ReferenceChange[_Resource],
    serialize: Callable[[_Resource], _Document],
    result_type: object,
) -> None:
    def execute(
        workspace_id: UUID,
        target_id: UUID,
        command: ChangeReference,
        caller: Caller,
        request: Request,
        response: Response,
        if_match: VERSION_HEADER = None,
    ) -> _Document:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            resource = change(
                op.manager,
                workspace_id,
                target_id,
                command.reference,
                expected_version(request, if_match, command.expected_version),
                op.context,
                reason=command.reason,
            )
        set_etag(response, resource.version)
        return serialize(resource)

    router.add_api_route(
        path,
        execute,
        methods=["POST"],
        response_model=result_type,
        operation_id=operation_id,
    )


_read_references(_WORK, "list_work_references", WorkManager.list_work_references)
_read_references(
    _KNOWLEDGE, "list_knowledge_references", WorkManager.list_knowledge_references
)
_change_reference(
    _WORK + "/actions/add",
    "add_work_reference",
    WorkManager.add_work_reference,
    export_work_item,
    schema.WorkItem,
)
_change_reference(
    _WORK + "/actions/remove",
    "remove_work_reference",
    WorkManager.remove_work_reference,
    export_work_item,
    schema.WorkItem,
)
_change_reference(
    _KNOWLEDGE + "/actions/add",
    "add_knowledge_reference",
    WorkManager.add_knowledge_reference,
    export_knowledge_record,
    schema.KnowledgeRecord,
)
_change_reference(
    _KNOWLEDGE + "/actions/remove",
    "remove_knowledge_reference",
    WorkManager.remove_knowledge_reference,
    export_knowledge_record,
    schema.KnowledgeRecord,
)
