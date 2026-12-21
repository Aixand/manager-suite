from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.batching import batch_command, ensure_batch_scope
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.validation import (
    BulkCaptureEntry,
    DiscoveredWork,
    FollowUpWork,
    RefinementPatch,
)
from work_manager.application.organization.validation import OrganizationPageInput
from work_manager.application.outputs import (
    export_activity,
    export_organization_context,
    export_relationship,
    export_work_item,
    export_work_item_page,
    page_document,
)
from work_manager.application.queries import Page
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    CallerContext,
    CreateWorkItem,
    VisibilityInput,
    WorkItemQueryInput,
)
from work_manager.core.outcome_documents import structured_document
from work_manager.core.work import WorkItem
from work_manager.interfaces.execution import ensure_command_scope
from work_manager.interfaces.intake import (
    BulkTriage,
    ChangeDisposition,
    ChangeMaturity,
    ChangeTriage,
    DecomposeWork,
    DeferredReview,
    DeferWork,
    IntakeBatch,
    LinkWork,
    ResumeDeferredWork,
    UnselectWork,
)
from work_manager.interfaces.planning import work_query_access
from work_manager.interfaces.requests import BatchInput, PatchInput, VersionInput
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
    prefix="/workspaces/{workspace_id}", tags=["Work intake"], responses=ERROR_RESPONSES
)
_WORK = "/work-items/{work_item_id}"
_PAGE = TypeAdapter(schema.WorkItemPage)
_SUMMARY = TypeAdapter(schema.IntakeSummary)
_CONTEXT = TypeAdapter(schema.IntakeContext)
_RELATIONSHIPS = TypeAdapter(schema.RelationshipPage)
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]


@router.post("/work-items/query", operation_id="query_work_items")
def query_work_items(
    workspace_id: UUID, command: WorkItemQueryInput, caller: Caller
) -> schema.WorkItemPage:
    """Filter work by lifecycle, assignment, planning, and intake fields."""
    query: WorkItemQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        page = op.manager.list_work_items(workspace_id, query)
        return _PAGE.validate_python(page_document(page, export_work_item))


@router.post("/intake/summary", operation_id="get_intake_summary")
def intake_summary(
    workspace_id: UUID, command: WorkItemQueryInput, caller: Caller
) -> schema.IntakeSummary:
    with caller.workspace(workspace_id, work_query_access(command)) as op:
        return _SUMMARY.validate_python(
            structured_document(op.manager.get_intake_summary(workspace_id, command))
        )


def _intake_queue(
    name: str,
    query_queue: Callable[[WorkManager, UUID, WorkItemQueryInput], Page[WorkItem]],
) -> None:
    def queue(
        workspace_id: UUID, command: WorkItemQueryInput, caller: Caller
    ) -> schema.WorkItemPage:
        query: WorkItemQueryInput = {
            **command,
            "limit": caller.page_size(command.get("limit")),
        }
        with caller.workspace(workspace_id, work_query_access(query)) as op:
            return export_work_item_page(query_queue(op.manager, workspace_id, query))

    router.add_api_route(
        f"/intake/queues/{name}/query",
        queue,
        methods=["POST"],
        operation_id=query_queue.__name__,
    )


_intake_queue("inbox", WorkManager.list_inbox)
_intake_queue("backlog", WorkManager.list_backlog)
_intake_queue("deferred", WorkManager.list_deferred_work)
_intake_queue("selected", WorkManager.list_selected_work)
_intake_queue("discovered", WorkManager.list_discovered_work)
_intake_queue("follow-up", WorkManager.list_follow_up_work)


@router.post(
    "/intake/queues/deferred/due/query",
    operation_id="list_deferred_work_due_for_review",
)
def due_for_review(
    workspace_id: UUID, command: DeferredReview, caller: Caller
) -> schema.WorkItemPage:
    query: WorkItemQueryInput = {
        **command.query,
        "limit": caller.page_size(command.query.get("limit")),
    }
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        return export_work_item_page(
            op.manager.list_deferred_work_due_for_review(
                workspace_id, query, as_of=command.as_of
            )
        )


@router.post("/intake/capture/batch", operation_id="bulk_capture", status_code=201)
def capture_batch(
    workspace_id: UUID,
    command: BatchInput[BulkCaptureEntry],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.BulkResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        for index, entry in enumerate(command["commands"]):
            with batch_command(index):
                data = entry["command"] if "kind" in entry else entry
                ensure_batch_scope(workspace_id, data.get("workspace_id"))
        captured = op.manager.bulk_capture(
            command["commands"], op.context, idempotency_key=op.idempotency_key(key)
        )
        return {"items": [export_work_item(item) for item in captured.items]}


@router.post("/intake/batch", operation_id="execute_intake_batch")
def intake_batch(
    workspace_id: UUID,
    command: Annotated[IntakeBatch, Body(discriminator="action")],
    caller: Caller,
) -> schema.BulkResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        if isinstance(command, BulkTriage):
            result = op.manager.bulk_triage(workspace_id, command.commands, op.context)
        else:
            result = op.manager.bulk_set_disposition(
                workspace_id, command.commands, op.context
            )
        return {"items": [export_work_item(item) for item in result.items]}


@router.get(_WORK + "/duplicate-target", operation_id="get_duplicate_target")
def duplicate_target(
    workspace_id: UUID, work_item_id: UUID, caller: Caller, historical: bool = False
) -> schema.WorkItem | None:
    with caller.workspace(workspace_id, HISTORY if historical else READ) as op:
        op.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=historical,
            include_deleted=historical,
        )
        item = op.manager.get_duplicate_target(workspace_id, work_item_id)
        if item is None:
            return None
        if not historical:
            try:
                op.manager.get_work_item(workspace_id, item.id)
            except WorkManagerError as error:
                if error.code is not ErrorCode.RESOURCE_NOT_FOUND:
                    raise
                return None
        return export_work_item(item)


@router.post(_WORK + "/duplicates/query", operation_id="list_duplicates")
def duplicates(
    workspace_id: UUID, work_item_id: UUID, command: WorkItemQueryInput, caller: Caller
) -> schema.WorkItemPage:
    query: WorkItemQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        op.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=query.get("archive_state", "active") != "active",
            include_deleted=query.get("deletion_state", "active") != "active",
        )
        return export_work_item_page(
            op.manager.list_duplicates(workspace_id, work_item_id, query)
        )


@router.get(_WORK + "/duplicates/history", operation_id="list_duplicate_history")
def duplicate_history(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.RelationshipPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_duplicate_history(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _RELATIONSHIPS.validate_python(page_document(page, export_relationship))


@router.get(_WORK + "/intake/context", operation_id="get_intake_context")
def intake_context(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    archive_state: VisibilityInput = "active",
    deletion_state: VisibilityInput = "active",
) -> schema.IntakeContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        query: OrganizationPageInput = {
            "limit": caller.page_size(limit),
            "offset": offset,
            "archive_state": archive_state,
            "deletion_state": deletion_state,
        }
        value = op.manager.get_intake_context(workspace_id, work_item_id, query)
        organization = export_organization_context(value.organization)
        return _CONTEXT.validate_python(
            {
                "organization": organization,
                "original_content": value.original_content,
                "provenance": organization["item"]["provenance"],
                "source_work_item": export_work_item(value.source_work_item)
                if value.source_work_item
                else None,
                "duplicate_target": export_work_item(value.duplicate_target)
                if value.duplicate_target
                else None,
                "superseded_by": export_relationship(value.superseded_by)
                if value.superseded_by
                else None,
                "supersedes": page_document(value.supersedes, export_relationship),
                "deferral": organization["item"].get("deferral"),
                "activity": page_document(value.activity, export_activity),
            }
        )


@router.post(
    _WORK + "/children", operation_id="create_child_work_item", status_code=201
)
def create_child(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CreateWorkItem,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.create_child_work_item(
            workspace_id,
            work_item_id,
            command,
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.id}"
    )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(
    "/work-items/discovered", operation_id="capture_discovered_work", status_code=201
)
def capture_discovered(
    workspace_id: UUID,
    command: DiscoveredWork,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.capture_discovered_work(
            command,
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.id}"
    )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(
    "/work-items/follow-ups", operation_id="create_follow_up_work", status_code=201
)
def follow_up(
    workspace_id: UUID,
    command: FollowUpWork,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.create_follow_up_work(
            command,
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{result.id}"
    )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_WORK + "/actions/decompose", operation_id="decompose_work_item")
def decompose(
    workspace_id: UUID,
    work_item_id: UUID,
    command: DecomposeWork,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.DecompositionResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.decompose_work_item(
            workspace_id,
            work_item_id,
            command.children,
            expected_version(request, if_match, command.expected_version),
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
    set_etag(response, result.parent.version)
    return {
        "parent": export_work_item(result.parent),
        "children": [export_work_item(item) for item in result.children],
    }


@router.post(_WORK + "/actions/refine", operation_id="refine_work_item")
def refine(
    workspace_id: UUID,
    work_item_id: UUID,
    command: PatchInput[RefinementPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.refine_work_item(
            workspace_id,
            work_item_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_WORK + "/actions/triage", operation_id="triage_work_item")
def triage(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangeTriage,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.triage_work_item(
            workspace_id,
            work_item_id,
            command.command,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_WORK + "/actions/set-disposition", operation_id="set_work_disposition")
def set_disposition(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangeDisposition,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.set_work_disposition(
            workspace_id,
            work_item_id,
            command.disposition,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_WORK + "/actions/unselect", operation_id="unselect_work_item")
def unselect(
    workspace_id: UUID,
    work_item_id: UUID,
    command: UnselectWork,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.unselect_work_item(
            workspace_id,
            work_item_id,
            expected_version(request, if_match, command.expected_version),
            op.context,
            destination=command.destination,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_WORK + "/actions/set-maturity", operation_id="set_work_maturity")
def set_maturity(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ChangeMaturity,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.set_work_maturity(
            workspace_id,
            work_item_id,
            command.maturity,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_WORK + "/actions/defer", operation_id="defer_work_item")
def defer(
    workspace_id: UUID,
    work_item_id: UUID,
    command: DeferWork,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.defer_work_item(
            workspace_id,
            work_item_id,
            expected_version(request, if_match, command.expected_version),
            op.context,
            review_at=command.review_at,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.post(_WORK + "/actions/resume-deferred", operation_id="resume_deferred_work")
def resume_deferred(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ResumeDeferredWork,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.resume_deferred_work(
            workspace_id,
            work_item_id,
            expected_version(request, if_match, command.expected_version),
            op.context,
            destination=command.destination,
        )
    set_etag(response, result.version)
    return export_work_item(result)


def _link_action(
    action: Literal["mark-duplicate", "supersede"],
    operation_id: str,
    mutate: Callable[[WorkManager, UUID, UUID, UUID, int, CallerContext], WorkItem],
) -> None:
    def change(
        workspace_id: UUID,
        work_item_id: UUID,
        command: LinkWork,
        caller: Caller,
        request: Request,
        response: Response,
        if_match: VERSION_HEADER = None,
    ) -> schema.WorkItem:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            result = mutate(
                op.manager,
                workspace_id,
                work_item_id,
                command.target_work_item_id,
                expected_version(request, if_match, command.expected_version),
                op.context,
            )
        set_etag(response, result.version)
        return export_work_item(result)

    router.add_api_route(
        _WORK + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=operation_id,
    )


_link_action("mark-duplicate", "mark_duplicate", WorkManager.mark_duplicate)
_link_action("supersede", "supersede_work_item", WorkManager.supersede_work_item)


def _versioned_action(
    action: Literal["unmark-duplicate", "remove-supersession", "select"],
    operation_id: str,
    mutate: Callable[[WorkManager, UUID, UUID, int, CallerContext], WorkItem],
) -> None:
    def change(
        workspace_id: UUID,
        work_item_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.WorkItem:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = mutate(op.manager, workspace_id, work_item_id, version, op.context)
        set_etag(response, result.version)
        return export_work_item(result)

    router.add_api_route(
        _WORK + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=operation_id,
    )


_versioned_action("unmark-duplicate", "unmark_duplicate", WorkManager.unmark_duplicate)
_versioned_action(
    "remove-supersession", "remove_supersession", WorkManager.remove_supersession
)
_versioned_action("select", "select_work_item", WorkManager.select_work_item)
