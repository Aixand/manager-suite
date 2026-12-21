from collections.abc import Callable
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.lifecycle.validation import (
    CreateStatusDefinition,
    CreateStatusTransition,
    LifecycleDefaultsPatch,
    StatusDefinitionPatch,
    StatusTransitionPatch,
    StatusTransitionQuery,
)
from work_manager.application.outputs import (
    export_lifecycle_configuration,
    export_status_definition,
    export_status_transition,
    export_work_item,
    page_document,
)
from work_manager.application.queries import Page
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    CallerContext,
    WorkItemQueryInput,
)
from work_manager.core.lifecycle import AllowedTransition, LifecycleSummary
from work_manager.core.outcome_documents import structured_document
from work_manager.core.work import StatusDefinition, WorkItem
from work_manager.interfaces.lifecycle import (
    LifecycleAction,
    LifecycleBatch,
    LifecycleReason,
    ReopenBatch,
    StatusMigration,
    TransitionBatch,
    TransitionModeChange,
)
from work_manager.interfaces.planning import work_query_access
from work_manager.interfaces.requests import OffsetPage, PatchInput, VersionInput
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
    prefix="/workspaces/{workspace_id}", tags=["Lifecycle"], responses=ERROR_RESPONSES
)
_CONFIG = "/lifecycle"
_STATUSES = _CONFIG + "/statuses"
_STATUS = _STATUSES + "/{status_id}"
_RULES = _CONFIG + "/transitions"
_RULE = _RULES + "/{transition_id}"
_WORK = "/work-items/{work_item_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_STATUS_PAGE = TypeAdapter(OffsetPage[schema.StatusDefinition])
_TRANSITION_PAGE = TypeAdapter(OffsetPage[schema.StatusTransition])
_ALLOWED = TypeAdapter(OffsetPage[schema.AllowedTransition])
_HISTORY = TypeAdapter(schema.LifecycleHistoryPage)
_SUMMARY = TypeAdapter(schema.LifecycleSummary)
_TRANSITION_OUTPUT = TypeAdapter(schema.AllowedTransition)
_CONTEXT = TypeAdapter(schema.LifecycleContext)


def _export_summary(value: LifecycleSummary) -> schema.LifecycleSummary:
    return _SUMMARY.validate_python(
        {
            **structured_document(value),
            "total": value.total,
            "outstanding": value.outstanding,
            "completion_ratio": value.completion_ratio,
            "terminal_ratio": value.terminal_ratio,
            "has_outstanding": value.has_outstanding,
        }
    )


def _export_allowed(value: AllowedTransition) -> schema.AllowedTransition:
    return _TRANSITION_OUTPUT.validate_python(
        {
            **structured_document(value),
            "destination": export_status_definition(value.destination),
        }
    )


class LifecycleChange(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        workspace: UUID,
        work: UUID,
        version: int,
        caller: CallerContext,
        /,
        *,
        target_status_id: UUID | None,
        reason: str | None,
    ) -> WorkItem: ...


@router.get(_CONFIG, operation_id="get_workspace_lifecycle")
def lifecycle_configuration(
    workspace_id: UUID, caller: Caller, response: Response
) -> schema.LifecycleConfiguration:
    with caller.workspace(workspace_id, READ) as op:
        value = op.manager.get_workspace_lifecycle(workspace_id)
    set_etag(response, value.version)
    return export_lifecycle_configuration(value)


@router.post(
    _CONFIG + "/actions/set-mode", operation_id="set_workspace_transition_mode"
)
def set_transition_mode(
    workspace_id: UUID,
    command: TransitionModeChange,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.LifecycleConfiguration:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        value = op.manager.set_workspace_transition_mode(
            workspace_id,
            command.mode,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, value.version)
    return export_lifecycle_configuration(value)


@router.patch(_CONFIG + "/defaults", operation_id="set_workspace_lifecycle_defaults")
def set_lifecycle_defaults(
    workspace_id: UUID,
    command: PatchInput[LifecycleDefaultsPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.LifecycleConfiguration:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        value = op.manager.set_workspace_lifecycle_defaults(
            workspace_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, value.version)
    return export_lifecycle_configuration(value)


@router.get(_STATUSES, operation_id="list_status_definitions")
def list_statuses(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    include_inactive: bool = False,
) -> OffsetPage[schema.StatusDefinition]:
    size = caller.page_size(limit)
    with caller.workspace(workspace_id, HISTORY if include_inactive else READ) as op:
        rows = op.manager.list_status_definitions(
            workspace_id, include_inactive=include_inactive
        )
        return _STATUS_PAGE.validate_python(
            page_document(
                Page(rows[offset : offset + size], len(rows), size, offset),
                export_status_definition,
            )
        )


@router.post(_STATUSES, operation_id="create_status_definition", status_code=201)
def create_status(
    workspace_id: UUID,
    command: CreateStatusDefinition,
    caller: Caller,
    response: Response,
) -> schema.StatusDefinition:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.create_status_definition(workspace_id, command, op.context)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/lifecycle/statuses/{result.id}"
    )
    set_etag(response, result.version)
    return export_status_definition(result)


@router.get(_STATUS, operation_id="get_status_definition")
def get_status(
    workspace_id: UUID,
    status_id: UUID,
    caller: Caller,
    response: Response,
) -> schema.StatusDefinition:
    with caller.workspace(workspace_id, READ) as op:
        result = op.manager.get_status_definition(workspace_id, status_id)
        if not result.active:
            op.require(Capability.HISTORY_READ)
    set_etag(response, result.version)
    return export_status_definition(result)


@router.patch(_STATUS, operation_id="update_status_definition")
def update_status(
    workspace_id: UUID,
    status_id: UUID,
    command: PatchInput[StatusDefinitionPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.StatusDefinition:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.update_status_definition(
            workspace_id,
            status_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_status_definition(result)


def _status_action(
    action: str,
    mutate: Callable[[WorkManager, UUID, UUID, int, CallerContext], StatusDefinition],
) -> None:
    def change(
        workspace_id: UUID,
        status_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.StatusDefinition:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = mutate(op.manager, workspace_id, status_id, version, op.context)
        set_etag(response, result.version)
        return export_status_definition(result)

    router.add_api_route(
        _STATUS + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_status_definition",
    )


_status_action("deactivate", WorkManager.deactivate_status_definition)
_status_action("reactivate", WorkManager.reactivate_status_definition)


@router.post(_RULES + "/query", operation_id="list_status_transitions")
def list_transitions(
    workspace_id: UUID,
    command: StatusTransitionQuery,
    caller: Caller,
) -> OffsetPage[schema.StatusTransition]:
    query: StatusTransitionQuery = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    access = (
        HISTORY
        if query.get("include_removed") or query.get("include_inactive")
        else READ
    )
    with caller.workspace(workspace_id, access) as op:
        page = op.manager.list_status_transitions(workspace_id, query)
        return _TRANSITION_PAGE.validate_python(
            page_document(page, export_status_transition)
        )


@router.post(_RULES, operation_id="create_status_transition", status_code=201)
def create_rule(
    workspace_id: UUID,
    command: CreateStatusTransition,
    caller: Caller,
    response: Response,
) -> schema.StatusTransition:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.create_status_transition(workspace_id, command, op.context)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/lifecycle/transitions/{result.id}"
    )
    set_etag(response, result.version)
    return export_status_transition(result)


@router.get(_RULE, operation_id="get_status_transition")
def get_rule(
    workspace_id: UUID,
    transition_id: UUID,
    caller: Caller,
    response: Response,
) -> schema.StatusTransition:
    with caller.workspace(workspace_id, READ) as op:
        result = op.manager.get_status_transition(workspace_id, transition_id)
        if not result.active or result.removed_at is not None:
            op.require(Capability.HISTORY_READ)
    set_etag(response, result.version)
    return export_status_transition(result)


@router.patch(_RULE, operation_id="update_status_transition")
def update_rule(
    workspace_id: UUID,
    transition_id: UUID,
    command: PatchInput[StatusTransitionPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.StatusTransition:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.update_status_transition(
            workspace_id,
            transition_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_status_transition(result)


@router.delete(_RULE, operation_id="remove_status_transition")
def remove_rule(
    workspace_id: UUID,
    transition_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.StatusTransition:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.remove_status_transition(
            workspace_id,
            transition_id,
            expected_version(request, if_match, None),
            op.context,
        )
    set_etag(response, result.version)
    return export_status_transition(result)


def _work_lifecycle(action: str, mutate: LifecycleChange) -> None:
    def change(
        workspace_id: UUID,
        work_item_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: LifecycleAction | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.WorkItem:
        data = command if command is not None else LifecycleAction()
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(request, if_match, data.expected_version)
            result = mutate(
                op.manager,
                workspace_id,
                work_item_id,
                version,
                op.context,
                target_status_id=data.target_status_id,
                reason=data.reason,
            )
        set_etag(response, result.version)
        return export_work_item(result)

    router.add_api_route(
        _WORK + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_work_item",
    )


_work_lifecycle("start", WorkManager.start_work_item)
_work_lifecycle("resume", WorkManager.resume_work_item)
_work_lifecycle("complete", WorkManager.complete_work_item)
_work_lifecycle("cancel", WorkManager.cancel_work_item)


@router.post(_WORK + "/actions/pause", operation_id="pause_work_item")
def pause_work(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    command: LifecycleReason | None = None,
    if_match: VERSION_HEADER = None,
) -> schema.WorkItem:
    data = command if command is not None else LifecycleReason()
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.pause_work_item(
            workspace_id,
            work_item_id,
            expected_version(request, if_match, data.expected_version),
            op.context,
            reason=data.reason,
        )
    set_etag(response, result.version)
    return export_work_item(result)


@router.get(_WORK + "/lifecycle/transitions", operation_id="list_allowed_transitions")
def allowed_transitions(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> OffsetPage[schema.AllowedTransition]:
    size = caller.page_size(limit)
    with caller.workspace(workspace_id, READ) as op:
        op.manager.get_work_item(workspace_id, work_item_id)
        entries = op.manager.list_allowed_transitions(workspace_id, work_item_id)
        return _ALLOWED.validate_python(
            page_document(
                Page(list(entries[offset : offset + size]), len(entries), size, offset),
                _export_allowed,
            )
        )


@router.get(_WORK + "/lifecycle/history", operation_id="list_lifecycle_history")
def lifecycle_history(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.LifecycleHistoryPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_lifecycle_history(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _HISTORY.validate_python(page_document(page, structured_document))


@router.post(_CONFIG + "/summary", operation_id="get_workspace_lifecycle_summary")
def lifecycle_summary(
    workspace_id: UUID,
    command: WorkItemQueryInput,
    caller: Caller,
) -> schema.LifecycleSummary:
    with caller.workspace(workspace_id, work_query_access(command)) as op:
        value = op.manager.get_workspace_lifecycle_summary(workspace_id, command)
        return _export_summary(value)


@router.post(
    "/collections/{collection_id}/lifecycle/summary",
    operation_id="get_collection_lifecycle_summary",
)
def collection_lifecycle_summary(
    workspace_id: UUID, collection_id: UUID, command: WorkItemQueryInput, caller: Caller
) -> schema.LifecycleSummary:
    with caller.workspace(workspace_id, work_query_access(command)) as op:
        op.manager.get_collection(
            workspace_id,
            collection_id,
            include_archived=command.get("archive_state", "active") != "active",
            include_deleted=command.get("deletion_state", "active") != "active",
        )
        return _export_summary(
            op.manager.get_collection_lifecycle_summary(
                workspace_id, collection_id, command
            )
        )


@router.post(_WORK + "/lifecycle/summary", operation_id="get_completion_summary")
def work_completion_summary(
    workspace_id: UUID,
    work_item_id: UUID,
    command: WorkItemQueryInput,
    caller: Caller,
    direct_only: bool = False,
) -> schema.LifecycleSummary:
    with caller.workspace(workspace_id, work_query_access(command)) as op:
        op.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=command.get("archive_state", "active") != "active",
            include_deleted=command.get("deletion_state", "active") != "active",
        )
        return _export_summary(
            op.manager.get_completion_summary(
                workspace_id, work_item_id, command, direct_only=direct_only
            )
        )


@router.get(_WORK + "/lifecycle/context", operation_id="get_work_lifecycle_context")
def lifecycle_context(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    include_archived: bool = False,
    include_deleted: bool = False,
) -> schema.LifecycleContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        value = op.manager.get_lifecycle_context(
            workspace_id,
            work_item_id,
            include_archived=include_archived,
            include_deleted=include_deleted,
            history={"limit": caller.page_size(limit), "offset": offset},
        )
        result: schema.LifecycleContext = {
            "item": export_work_item(value.item),
            "status": export_status_definition(value.status),
            "category": value.category.value,
            "allowed_transitions": [
                _export_allowed(entry) for entry in value.allowed_transitions
            ],
            "history": _HISTORY.validate_python(
                page_document(value.history, structured_document)
            ),
            "children": _export_summary(value.children),
            "descendants": _export_summary(value.descendants),
        }
        maximum = caller.settings.maximum_context_bytes
        if len(_CONTEXT.dump_json(result)) > maximum:
            raise WorkManagerError(
                ErrorCode.CONTEXT_BUDGET_EXCEEDED,
                "Lifecycle context exceeds the configured byte budget",
                {"limit": maximum},
            )
        return result


@router.post(_CONFIG + "/batch", operation_id="execute_lifecycle_batch")
def lifecycle_batch(
    workspace_id: UUID,
    command: Annotated[LifecycleBatch, Body(discriminator="action")],
    caller: Caller,
) -> schema.BulkResult:
    """Apply a lifecycle command to each versioned work item in one transaction."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        if isinstance(command, TransitionBatch):
            result = op.manager.bulk_transition_work_items(
                workspace_id, command.commands, op.context
            )
        elif isinstance(command, ReopenBatch):
            result = op.manager.bulk_reopen_work_items(
                workspace_id, command.commands, op.context
            )
        elif command.action == "complete":
            result = op.manager.bulk_complete_work_items(
                workspace_id, command.commands, op.context
            )
        else:
            result = op.manager.bulk_cancel_work_items(
                workspace_id, command.commands, op.context
            )
        return {"items": [export_work_item(item) for item in result.items]}


@router.post(_CONFIG + "/status-migrations", operation_id="migrate_status_references")
def migrate_statuses(
    workspace_id: UUID, command: StatusMigration, caller: Caller
) -> schema.BulkResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.migrate_status_references(
            workspace_id,
            command.from_status_id,
            command.to_status_id,
            command.commands,
            op.context,
            reason=command.reason,
        )
        return {"items": [export_work_item(item) for item in result.items]}
