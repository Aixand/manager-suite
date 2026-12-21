from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.assignments.results import (
    ActorWorkMatch,
    WorkloadSummary,
)
from work_manager.application.assignments.validation import (
    AccountabilityContextQuery,
    AccountabilityIssueQuery,
    ActorActivityQueryInput,
    ActorPatch,
    ActorQueryInput,
    AssignmentPatch,
    AssignmentQueryInput,
    CreateActor,
    CreateAssignment,
    ExternalIdentityInput,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.outputs import (
    export_accountability_issue,
    export_activity,
    export_actor,
    export_actor_context,
    export_actor_retirement_impact,
    export_actor_workload,
    export_assignment,
    export_assignment_context,
    export_assignment_participant,
    export_external_identity,
    export_work_accountability_context,
    export_work_item,
    export_work_item_page,
    export_workload_summary,
    page_document,
)
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    ActorKindInput,
    AssignmentRoleInput,
    AssignmentStateInput,
    CallerContext,
    Pagination,
    WorkItemQueryInput,
)
from work_manager.core.shared import Actor
from work_manager.interfaces.accountability import (
    ActorWorkDetailsQuery,
    AssignmentBatch,
    AssignWorkBatch,
    ChangeExternalIdentity,
    CreateAssignmentBatch,
    DelegateAssignment,
    EndAssignmentBatch,
    OwnerPrecondition,
    ReassignAssignment,
    ReassignWorkBatch,
    SetOwner,
    TransferOwner,
    WorkIssuesQuery,
    WorkloadQuery,
    export_reassignment,
)
from work_manager.interfaces.execution import ensure_command_scope
from work_manager.interfaces.planning import work_query_access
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
    tags=["Accountability"],
    responses=ERROR_RESPONSES,
)
_ACTOR = "/actors/{actor_id}"
_ASSIGNMENT = "/assignments/{assignment_id}"
_WORK = "/work-items/{work_item_id}"
_OWNER = _WORK + "/owner"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_ACTORS = TypeAdapter(OffsetPage[schema.Actor])
_ASSIGNMENTS = TypeAdapter(schema.AssignmentPage)
_ASSIGNEES = TypeAdapter(OffsetPage[schema.AssignmentParticipant])
_IDENTITIES = TypeAdapter(schema.ExternalIdentityPage)
_WORK_DETAILS = TypeAdapter(OffsetPage[schema.ActorWorkMatch])
_ISSUES = TypeAdapter(schema.AccountabilityIssuePage)
_ACTIVITY = TypeAdapter(schema.ActivityPage)


@router.post(_ACTOR + "/activity/query", operation_id="get_actor_activity")
def actor_activity(
    workspace_id: UUID, actor_id: UUID, command: ActorActivityQueryInput, caller: Caller
) -> schema.ActivityPage:
    query: ActorActivityQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.get_actor_activity(workspace_id, actor_id, query)
        return _ACTIVITY.validate_python(page_document(page, export_activity))


def _work_page(caller: Caller, query: WorkItemQueryInput) -> WorkItemQueryInput:
    return {**query, "limit": caller.page_size(query.get("limit"))}


def _work_match(value: ActorWorkMatch) -> schema.ActorWorkMatch:
    return {
        "work_item": export_work_item(value.work_item),
        "matching_assignments": _ASSIGNMENTS.validate_python(
            page_document(value.matching_assignments, export_assignment)
        ),
    }


@router.post(_ACTOR + "/work/query", operation_id="list_actor_work")
def actor_work(
    workspace_id: UUID, actor_id: UUID, command: WorkItemQueryInput, caller: Caller
) -> schema.WorkItemPage:
    with caller.workspace(workspace_id, work_query_access(command)) as op:
        op.manager.get_actor(workspace_id, actor_id)
        return export_work_item_page(
            op.manager.list_actor_work(
                workspace_id, actor_id, _work_page(caller, command)
            )
        )


@router.post(_ACTOR + "/work/details", operation_id="list_actor_work_details")
def actor_work_details(
    workspace_id: UUID, actor_id: UUID, command: ActorWorkDetailsQuery, caller: Caller
) -> OffsetPage[schema.ActorWorkMatch]:
    query = _work_page(caller, command.get("query", {}))
    requested = command.get("assignment_page", {})
    assignment_page: Pagination = {
        **requested,
        "limit": caller.page_size(requested.get("limit"), default=20),
    }
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        op.manager.get_actor(workspace_id, actor_id)
        page = op.manager.list_actor_work_details(
            workspace_id, actor_id, query, assignment_page=assignment_page
        )
        return _WORK_DETAILS.validate_python(page_document(page, _work_match))


@router.post(_ACTOR + "/workload", operation_id="get_actor_workload")
def actor_workload(
    workspace_id: UUID, actor_id: UUID, command: WorkloadQuery, caller: Caller
) -> schema.ActorWorkload:
    query = _work_page(caller, command.get("query", {}))
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        op.manager.get_actor(workspace_id, actor_id)
        return export_actor_workload(
            op.manager.get_actor_workload(
                workspace_id,
                actor_id,
                query,
                as_of=command.get("as_of"),
                due_soon_window=command.get("due_soon_window"),
            )
        )


@router.post("/accountability/workload", operation_id="get_workspace_workload_summary")
def workspace_workload(
    workspace_id: UUID, command: WorkloadQuery, caller: Caller
) -> schema.WorkloadSummary:
    query = _work_page(caller, command.get("query", {}))
    with caller.workspace(workspace_id, work_query_access(query)) as op:
        return export_workload_summary(
            op.manager.get_workspace_workload_summary(
                workspace_id,
                query,
                as_of=command.get("as_of"),
                due_soon_window=command.get("due_soon_window"),
            )
        )


class ScopedWorkload(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        workspace: UUID,
        target: UUID,
        query: WorkItemQueryInput,
        /,
        *,
        as_of: datetime | None,
        due_soon_window: timedelta | None,
    ) -> WorkloadSummary: ...


def _scoped_workload(
    resource: str, operation: str, read: ScopedWorkload, *, project: bool
) -> None:
    def get(
        workspace_id: UUID, target_id: UUID, command: WorkloadQuery, caller: Caller
    ) -> schema.WorkloadSummary:
        query = _work_page(caller, command.get("query", {}))
        required = work_query_access(query)
        with caller.workspace(workspace_id, required) as op:
            getter = op.manager.get_work_item if project else op.manager.get_collection
            getter(
                workspace_id,
                target_id,
                include_archived=query.get("archive_state", "active") != "active",
                include_deleted=query.get("deletion_state", "active") != "active",
            )
            return export_workload_summary(
                read(
                    op.manager,
                    workspace_id,
                    target_id,
                    query,
                    as_of=command.get("as_of"),
                    due_soon_window=command.get("due_soon_window"),
                )
            )

    router.add_api_route(
        f"/{resource}/{{target_id}}/accountability/workload",
        get,
        methods=["POST"],
        operation_id=operation,
    )


_scoped_workload(
    "work-items",
    "get_project_workload_summary",
    WorkManager.get_project_workload_summary,
    project=True,
)
_scoped_workload(
    "collections",
    "get_collection_workload_summary",
    WorkManager.get_collection_workload_summary,
    project=False,
)


@router.post("/accountability/issues/query", operation_id="list_accountability_issues")
def accountability_issues(
    workspace_id: UUID, command: WorkIssuesQuery, caller: Caller
) -> schema.AccountabilityIssuePage:
    query = _work_page(caller, command.get("query", {}))
    requested = command.get("issues", {})
    issues: AccountabilityIssueQuery = {
        **requested,
        "limit": caller.page_size(requested.get("limit", query.get("limit"))),
    }
    kinds = issues.get("kinds")
    required = (
        HISTORY
        if not kinds or any(kind.startswith("INACTIVE_") for kind in kinds)
        else work_query_access(query)
    )
    with caller.workspace(workspace_id, required) as op:
        page = op.manager.list_accountability_issues(workspace_id, query, issues=issues)
        return _ISSUES.validate_python(page_document(page, export_accountability_issue))


@router.post("/accountability/unassigned/query", operation_id="list_unassigned_work")
def unassigned_work(
    workspace_id: UUID, command: WorkItemQueryInput, caller: Caller
) -> schema.WorkItemPage:
    with caller.workspace(workspace_id, work_query_access(command)) as op:
        return export_work_item_page(
            op.manager.list_unassigned_work(workspace_id, _work_page(caller, command))
        )


@router.post("/accountability/unowned/query", operation_id="list_unowned_work")
def unowned_work(
    workspace_id: UUID, command: WorkItemQueryInput, caller: Caller
) -> schema.WorkItemPage:
    with caller.workspace(workspace_id, work_query_access(command)) as op:
        return export_work_item_page(
            op.manager.list_unowned_work(workspace_id, _work_page(caller, command))
        )


@router.get("/actors", operation_id="list_actors")
def list_actors(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    kind: ActorKindInput | None = None,
    include_inactive: bool = False,
) -> OffsetPage[schema.Actor]:
    query: ActorQueryInput = {"limit": caller.page_size(limit), "offset": offset}
    if kind is not None:
        query["kind"] = kind
    if not include_inactive:
        query["active"] = True
    with caller.workspace(workspace_id, HISTORY if include_inactive else READ) as op:
        page = op.manager.list_actors(workspace_id, query)
        return _ACTORS.validate_python(page_document(page, export_actor))


@router.post("/actors", operation_id="create_actor", status_code=201)
def create_actor(
    workspace_id: UUID,
    command: CreateActor,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.Actor:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.create_actor(
            command, op.context, idempotency_key=op.idempotency_key(key)
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/actors/{result.id}"
    )
    set_etag(response, result.version)
    return export_actor(result)


@router.get(_ACTOR, operation_id="get_actor")
def get_actor(
    workspace_id: UUID, actor_id: UUID, caller: Caller, response: Response
) -> schema.Actor:
    with caller.workspace(workspace_id, READ) as op:
        result = op.manager.get_actor(workspace_id, actor_id)
    set_etag(response, result.version)
    return export_actor(result)


@router.patch(_ACTOR, operation_id="update_actor")
def update_actor(
    workspace_id: UUID,
    actor_id: UUID,
    command: PatchInput[ActorPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Actor:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.update_actor(
            workspace_id,
            actor_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_actor(result)


def _actor_state(
    action: str,
    mutate: Callable[[WorkManager, UUID, UUID, int, CallerContext], Actor],
) -> None:
    def change(
        workspace_id: UUID,
        actor_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.Actor:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = mutate(op.manager, workspace_id, actor_id, version, op.context)
        set_etag(response, result.version)
        return export_actor(result)

    router.add_api_route(
        _ACTOR + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_actor",
    )


_actor_state("deactivate", WorkManager.deactivate_actor)
_actor_state("reactivate", WorkManager.reactivate_actor)


def _external_identity(
    action: str,
    mutate: Callable[
        [WorkManager, UUID, UUID, ExternalIdentityInput, int, CallerContext], Actor
    ],
) -> None:
    def change(
        workspace_id: UUID,
        actor_id: UUID,
        command: ChangeExternalIdentity,
        caller: Caller,
        request: Request,
        response: Response,
        if_match: VERSION_HEADER = None,
    ) -> schema.Actor:
        with caller.workspace(workspace_id, WRITE, write=True) as op:
            version = expected_version(request, if_match, command.expected_version)
            result = mutate(
                op.manager,
                workspace_id,
                actor_id,
                command.identity,
                version,
                op.context,
            )
        set_etag(response, result.version)
        return export_actor(result)

    router.add_api_route(
        _ACTOR + f"/identities/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_actor_external_identity",
    )


_external_identity("add", WorkManager.add_actor_external_identity)
_external_identity("remove", WorkManager.remove_actor_external_identity)


@router.post(
    "/actors/identities/resolve", operation_id="resolve_actor_by_external_identity"
)
def resolve_external_identity(
    workspace_id: UUID,
    command: ExternalIdentityInput,
    caller: Caller,
    response: Response,
    include_inactive: bool = False,
) -> schema.Actor:
    with caller.workspace(workspace_id, HISTORY if include_inactive else READ) as op:
        actor = op.manager.resolve_actor_by_external_identity(
            workspace_id, command["namespace"], command["external_id"]
        )
        if not actor.active and not include_inactive:
            raise WorkManagerError(
                ErrorCode.EXTERNAL_IDENTITY_NOT_FOUND,
                "External identity was not found in this workspace",
            )
    set_etag(response, actor.version)
    return export_actor(actor)


@router.get(_ACTOR + "/identities", operation_id="list_actor_external_identities")
def actor_identities(
    workspace_id: UUID,
    actor_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.ExternalIdentityPage:
    with caller.workspace(workspace_id, READ) as op:
        op.manager.get_actor(workspace_id, actor_id)
        page = op.manager.list_actor_external_identities(
            workspace_id,
            actor_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _IDENTITIES.validate_python(
            page_document(page, export_external_identity)
        )


@router.get(_ACTOR + "/context", operation_id="get_actor_context")
def actor_context(
    workspace_id: UUID,
    actor_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.ActorContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_actor_context(
            op.manager.get_actor_context(
                workspace_id,
                actor_id,
                {"limit": caller.page_size(limit), "offset": offset},
            )
        )


@router.get(_ACTOR + "/retirement-impact", operation_id="get_actor_retirement_impact")
def retirement_impact(
    workspace_id: UUID,
    actor_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.ActorRetirementImpact:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_actor_retirement_impact(
            op.manager.get_actor_retirement_impact(
                workspace_id,
                actor_id,
                {"limit": caller.page_size(limit), "offset": offset},
            )
        )


@router.post("/assignments", operation_id="create_assignment", status_code=201)
def create_assignment(
    workspace_id: UUID,
    command: CreateAssignment,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.Assignment:
    """Assign a domain actor using the authenticated caller for attribution."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        ensure_command_scope(workspace_id, command.get("workspace_id"))
        result = op.manager.create_assignment(
            command, op.context, idempotency_key=op.idempotency_key(key)
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/assignments/{result.id}"
    )
    set_etag(response, result.version)
    return export_assignment(result)


@router.post("/assignments/batch", operation_id="execute_assignment_batch")
def execute_batch(
    workspace_id: UUID,
    command: Annotated[AssignmentBatch, Body(discriminator="action")],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.Assignment] | list[schema.ReassignmentResult]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        if isinstance(command, CreateAssignmentBatch):
            assignments = op.manager.bulk_create_assignments(
                workspace_id,
                command.commands,
                op.context,
                idempotency_key=op.idempotency_key(key),
            )
        elif isinstance(command, AssignWorkBatch):
            assignments = op.manager.bulk_assign_work(
                workspace_id,
                command.commands,
                op.context,
                idempotency_key=op.idempotency_key(key),
            )
        else:
            if key is not None:
                raise WorkManagerError(
                    ErrorCode.INVALID_REQUEST,
                    "This batch uses assignment version preconditions",
                )
            if isinstance(command, ReassignWorkBatch):
                reassignments = op.manager.bulk_reassign_work(
                    workspace_id, command.commands, op.context
                )
                return [export_reassignment(value) for value in reassignments]
            if isinstance(command, EndAssignmentBatch):
                assignments = op.manager.bulk_end_assignments(
                    workspace_id, command.commands, op.context
                )
            else:
                assignments = op.manager.bulk_set_work_owners(
                    workspace_id, command.commands, op.context
                )
        return [export_assignment(value) for value in assignments]


@router.get(_WORK + "/assignments", operation_id="list_work_assignments")
def work_assignments(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    state: AssignmentStateInput = "active",
    role: AssignmentRoleInput | None = None,
) -> schema.AssignmentPage:
    query: AssignmentQueryInput = {
        "work_item_id": work_item_id,
        "limit": caller.page_size(limit),
        "offset": offset,
        "state": state,
    }
    if role is not None:
        query["role"] = role
    with caller.workspace(workspace_id, READ if state == "active" else HISTORY) as op:
        op.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=state != "active",
            include_deleted=state != "active",
        )
        page = op.manager.list_assignments(workspace_id, query)
        return _ASSIGNMENTS.validate_python(page_document(page, export_assignment))


@router.post("/assignments/query", operation_id="list_assignments")
def list_assignments(
    workspace_id: UUID,
    command: AssignmentQueryInput,
    caller: Caller,
) -> schema.AssignmentPage:
    """Query an assignment ledger that can include historical work."""
    query: AssignmentQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_assignments(workspace_id, query)
        return _ASSIGNMENTS.validate_python(page_document(page, export_assignment))


@router.post(_WORK + "/assignees/query", operation_id="list_work_assignees")
def work_assignees(
    workspace_id: UUID,
    work_item_id: UUID,
    command: AssignmentQueryInput,
    caller: Caller,
) -> OffsetPage[schema.AssignmentParticipant]:
    """Return each matching assignment together with its assignee."""
    query: AssignmentQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    active = query.get("state", "active") == "active"
    with caller.workspace(workspace_id, READ if active else HISTORY) as op:
        op.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=not active,
            include_deleted=not active,
        )
        page = op.manager.list_work_assignees(workspace_id, work_item_id, query)
        return _ASSIGNEES.validate_python(
            page_document(page, export_assignment_participant)
        )


@router.get(_ASSIGNMENT, operation_id="get_assignment")
def get_assignment(
    workspace_id: UUID,
    assignment_id: UUID,
    caller: Caller,
    response: Response,
    historical: bool = False,
) -> schema.Assignment:
    with caller.workspace(workspace_id, HISTORY if historical else READ) as op:
        result = op.manager.get_assignment(workspace_id, assignment_id)
        op.manager.get_work_item(
            workspace_id,
            result.work_item_id,
            include_archived=historical,
            include_deleted=historical,
        )
    set_etag(response, result.version)
    return export_assignment(result)


@router.patch(_ASSIGNMENT, operation_id="update_assignment")
def update_assignment(
    workspace_id: UUID,
    assignment_id: UUID,
    command: PatchInput[AssignmentPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Assignment:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.update_assignment(
            workspace_id,
            assignment_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, result.version)
    return export_assignment(result)


@router.post(_ASSIGNMENT + "/actions/end", operation_id="end_assignment")
def end_assignment(
    workspace_id: UUID,
    assignment_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    command: VersionInput | None = None,
    if_match: VERSION_HEADER = None,
) -> schema.Assignment:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        version = expected_version(
            request, if_match, command.expected_version if command else None
        )
        result = op.manager.end_assignment(
            workspace_id, assignment_id, version, op.context
        )
    set_etag(response, result.version)
    return export_assignment(result)


@router.post(_ASSIGNMENT + "/actions/unassign", operation_id="unassign_work_item")
def unassign_work_item(
    workspace_id: UUID,
    assignment_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    command: VersionInput | None = None,
    if_match: VERSION_HEADER = None,
) -> schema.Assignment:
    """End an active assignee assignment at the expected version."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.unassign_work_item(
            workspace_id,
            assignment_id,
            expected_version(
                request, if_match, command.expected_version if command else None
            ),
            op.context,
        )
    set_etag(response, result.version)
    return export_assignment(result)


@router.post(
    _ASSIGNMENT + "/actions/reassign", operation_id="reassign_work_responsibility"
)
def reassign(
    workspace_id: UUID,
    assignment_id: UUID,
    command: ReassignAssignment,
    caller: Caller,
    request: Request,
    if_match: VERSION_HEADER = None,
) -> schema.ReassignmentResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        return export_reassignment(
            op.manager.reassign_work_responsibility(
                workspace_id,
                assignment_id,
                command.new_actor_id,
                expected_version(request, if_match, command.expected_version),
                op.context,
                copy_metadata=command.copy_metadata,
            )
        )


@router.get(_OWNER, operation_id="get_work_owner")
def get_owner(
    workspace_id: UUID, work_item_id: UUID, caller: Caller
) -> schema.Assignment | None:
    with caller.workspace(workspace_id, READ) as op:
        op.manager.get_work_item(workspace_id, work_item_id)
        result = op.manager.get_work_owner(workspace_id, work_item_id)
        return export_assignment(result) if result is not None else None


@router.post(_OWNER + "/actions/set", operation_id="set_work_owner")
def set_owner(
    workspace_id: UUID,
    work_item_id: UUID,
    command: SetOwner,
    caller: Caller,
    response: Response,
) -> schema.Assignment:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.set_work_owner(
            workspace_id,
            work_item_id,
            command["actor_id"],
            op.context,
            expected_owner_assignment_id=command["expected_owner_assignment_id"],
            expected_owner_assignment_version=command.get(
                "expected_owner_assignment_version"
            ),
            reason=command.get("reason"),
        )
    set_etag(response, result.version)
    return export_assignment(result)


@router.post(_OWNER + "/actions/clear", operation_id="clear_work_owner")
def clear_owner(
    workspace_id: UUID, work_item_id: UUID, command: OwnerPrecondition, caller: Caller
) -> schema.Assignment | None:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.clear_work_owner(
            workspace_id,
            work_item_id,
            command["expected_owner_assignment_id"],
            command.get("expected_owner_assignment_version"),
            op.context,
            reason=command.get("reason"),
        )
        return export_assignment(result) if result is not None else None


@router.post(_OWNER + "/actions/transfer", operation_id="transfer_work_ownership")
def transfer_owner(
    workspace_id: UUID,
    work_item_id: UUID,
    command: TransferOwner,
    caller: Caller,
) -> schema.ReassignmentResult:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        return export_reassignment(
            op.manager.transfer_work_ownership(
                workspace_id,
                work_item_id,
                command["new_actor_id"],
                command["expected_owner_assignment_id"],
                command["expected_owner_assignment_version"],
                op.context,
                reason=command.get("reason"),
            )
        )


@router.post(_WORK + "/assignments/actions/delegate", operation_id="delegate_work")
def delegate(
    workspace_id: UUID,
    work_item_id: UUID,
    command: DelegateAssignment,
    caller: Caller,
    response: Response,
) -> schema.Assignment:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.delegate_work(
            workspace_id,
            work_item_id,
            command["delegating_actor_id"],
            command["delegate_actor_id"],
            command["role"],
            command["expected_source_assignment_version"],
            op.context,
            reason=command.get("reason"),
            source_assignment_id=command.get("source_assignment_id"),
        )
    set_etag(response, result.version)
    return export_assignment(result)


@router.get(_ASSIGNMENT + "/context", operation_id="get_assignment_context")
def assignment_context(
    workspace_id: UUID,
    assignment_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.AssignmentContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_assignment_context(
            op.manager.get_assignment_context(
                workspace_id,
                assignment_id,
                {"limit": caller.page_size(limit), "offset": offset},
            )
        )


@router.post(
    _WORK + "/accountability/context", operation_id="get_work_accountability_context"
)
def work_accountability(
    workspace_id: UUID,
    work_item_id: UUID,
    command: AccountabilityContextQuery,
    caller: Caller,
) -> schema.WorkAccountabilityContext:
    query: AccountabilityContextQuery = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_work_accountability_context(
            op.manager.get_work_accountability_context(
                workspace_id,
                work_item_id,
                query,
            )
        )
