from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.outputs import page_document
from work_manager.application.productivity_outputs import (
    export_due_recurrences,
    export_recurrence,
    export_recurrence_context,
    export_recurrence_occurrence,
)
from work_manager.application.recurrences.models import (
    CreateRecurrence,
    RecurrenceDefinition,
    RecurrencePatch,
    RecurrenceQuery,
    RecurrenceState,
    RecurrenceWindow,
)
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext, Timestamp
from work_manager.core.outcome_documents import structured_document
from work_manager.interfaces.productivity import (
    OccurrenceCatchUp,
    SettleOccurrence,
    SkipOccurrence,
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
    prefix="/workspaces/{workspace_id}/recurrences",
    tags=["Recurrence"],
    responses=ERROR_RESPONSES,
)
_RECURRENCE = "/{recurrence_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_PAGE = TypeAdapter(OffsetPage[schema.RecurrenceDefinition])
_OCCURRENCE_PAGE = TypeAdapter(schema.RecurrenceOccurrencePage)
_BATCH_RESULT = TypeAdapter(schema.RecurrenceBatchResult)


class RecurrenceStateChange(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        workspace: UUID,
        recurrence: UUID,
        version: int,
        /,
        *,
        context: CallerContext,
    ) -> RecurrenceDefinition: ...


@router.get("", operation_id="list_recurrences")
def list_recurrences(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    state: RecurrenceState | None = None,
    include_inactive: bool = False,
) -> OffsetPage[schema.RecurrenceDefinition]:
    query: RecurrenceQuery = {
        "limit": caller.page_size(limit),
        "offset": offset,
        "include_inactive": include_inactive,
    }
    if state is not None:
        query["state"] = state
    access = HISTORY if include_inactive or state == "retired" else READ
    with caller.workspace(workspace_id, access) as op:
        page = op.manager.list_recurrences(workspace_id, query)
        return _PAGE.validate_python(page_document(page, export_recurrence))


@router.post("", operation_id="create_recurrence", status_code=201)
def create_recurrence(
    workspace_id: UUID,
    command: CreateRecurrence,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.RecurrenceDefinition:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.create_recurrence(
            workspace_id,
            command,
            idempotency_key=op.idempotency_key(key),
            context=op.context,
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/recurrences/{result.id}"
    )
    set_etag(response, result.version)
    return export_recurrence(result)


@router.get("/due", operation_id="list_due_recurrences")
def due(
    workspace_id: UUID,
    caller: Caller,
    as_of: Timestamp | None = None,
    limit: _Limit = None,
) -> schema.DueRecurrences:
    with caller.workspace(workspace_id, READ) as op:
        return export_due_recurrences(
            op.manager.list_due_recurrences(
                workspace_id,
                as_of=as_of,
                limit=caller.page_size(limit),
                context=op.context,
            )
        )


@router.post("/due/materialize", operation_id="materialize_due_occurrences")
def materialize_due(
    workspace_id: UUID,
    command: OccurrenceCatchUp,
    caller: Caller,
) -> schema.RecurrenceBatchResult:
    """Materialize bounded due occurrences and return each outcome."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.materialize_due_occurrences(
            workspace_id,
            as_of=command.get("as_of"),
            limit=caller.page_size(command.get("limit"), default=10),
            context=op.context,
        )
        return _BATCH_RESULT.validate_python(structured_document(result))


@router.get(_RECURRENCE, operation_id="get_recurrence")
def get_recurrence(
    workspace_id: UUID,
    recurrence_id: UUID,
    caller: Caller,
    response: Response,
) -> schema.RecurrenceDefinition:
    with caller.workspace(workspace_id, READ) as op:
        result = op.manager.get_recurrence(workspace_id, recurrence_id)
        if result.state == "retired":
            op.require(Capability.HISTORY_READ)
    set_etag(response, result.version)
    return export_recurrence(result)


@router.patch(_RECURRENCE, operation_id="update_recurrence")
def update_recurrence(
    workspace_id: UUID,
    recurrence_id: UUID,
    command: PatchInput[RecurrencePatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.RecurrenceDefinition:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.update_recurrence(
            workspace_id,
            recurrence_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            context=op.context,
        )
    set_etag(response, result.version)
    return export_recurrence(result)


def _state_change(action: str, method: RecurrenceStateChange) -> None:
    def change(
        workspace_id: UUID,
        recurrence_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.RecurrenceDefinition:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = method(
                op.manager, workspace_id, recurrence_id, version, context=op.context
            )
        set_etag(response, result.version)
        return export_recurrence(result)

    router.add_api_route(
        _RECURRENCE + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_recurrence",
    )


_state_change("pause", WorkManager.pause_recurrence)
_state_change("resume", WorkManager.resume_recurrence)
_state_change("retire", WorkManager.retire_recurrence)


@router.post(
    _RECURRENCE + "/occurrences/preview", operation_id="preview_recurrence_occurrences"
)
def preview(
    workspace_id: UUID,
    recurrence_id: UUID,
    command: RecurrenceWindow,
    caller: Caller,
) -> schema.DueRecurrences:
    query: RecurrenceWindow = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, READ) as op:
        recurrence = op.manager.get_recurrence(workspace_id, recurrence_id)
        if recurrence.state == "retired":
            op.require(Capability.HISTORY_READ)
        return export_due_recurrences(
            op.manager.preview_recurrence_occurrences(
                workspace_id,
                recurrence_id,
                query,
                context=op.context,
            )
        )


@router.post(
    _RECURRENCE + "/occurrences/materialize",
    operation_id="materialize_recurrence_occurrence",
)
def materialize(
    workspace_id: UUID,
    recurrence_id: UUID,
    command: SettleOccurrence,
    caller: Caller,
) -> schema.RecurrenceOccurrence:
    """Create the work for a scheduled occurrence or return its existing receipt."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        return export_recurrence_occurrence(
            op.manager.materialize_recurrence_occurrence(
                workspace_id,
                recurrence_id,
                command["scheduled_for"],
                as_of=command.get("as_of"),
                context=op.context,
            )
        )


@router.post(
    _RECURRENCE + "/occurrences/skip", operation_id="skip_recurrence_occurrence"
)
def skip(
    workspace_id: UUID,
    recurrence_id: UUID,
    command: SkipOccurrence,
    caller: Caller,
) -> schema.RecurrenceOccurrence:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        return export_recurrence_occurrence(
            op.manager.skip_recurrence_occurrence(
                workspace_id,
                recurrence_id,
                command["scheduled_for"],
                command["reason"],
                context=op.context,
            )
        )


@router.get(_RECURRENCE + "/occurrences", operation_id="list_recurrence_occurrences")
def list_occurrences(
    workspace_id: UUID,
    recurrence_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.RecurrenceOccurrencePage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_recurrence_occurrences(
            workspace_id,
            recurrence_id,
            {"limit": caller.page_size(limit), "offset": offset},
            context=op.context,
        )
        return _OCCURRENCE_PAGE.validate_python(
            page_document(page, export_recurrence_occurrence)
        )


@router.get(_RECURRENCE + "/context", operation_id="get_recurrence_context")
def context(
    workspace_id: UUID,
    recurrence_id: UUID,
    caller: Caller,
    as_of: Timestamp | None = None,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.RecurrenceContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_recurrence_context(
            op.manager.get_recurrence_context(
                workspace_id,
                recurrence_id,
                {"limit": caller.page_size(limit, default=20), "offset": offset},
                as_of=as_of,
                context=op.context,
            )
        )
