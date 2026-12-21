from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.outputs import (
    export_dependency_info,
    export_dependency_node,
    export_dependency_readiness,
    export_relationship,
    export_work_blocker,
    export_work_item,
    export_work_item_page,
    page_document,
)
from work_manager.application.relationships.validation import (
    CoordinationQueryInput,
    CreateWorkBlocker,
    DependencyGraphQueryInput,
    WorkBlockerPatch,
    WorkBlockerQueryInput,
)
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    CallerContext,
    VisibilityInput,
    WorkItemQueryInput,
)
from work_manager.core.coordination import DependencyImpact
from work_manager.core.outcome_documents import structured_document
from work_manager.core.relationships import WorkBlocker
from work_manager.interfaces.dependencies import (
    ActionableRequest,
    BlockerResolution,
    DependencyChangeRequest,
    DependencyOrderRequest,
    DependencyPathsRequest,
    TraversalRequest,
    WorkReadinessRequest,
    read_traversal,
    traversal_access,
)
from work_manager.interfaces.planning import work_query_access
from work_manager.interfaces.requests import PatchInput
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
    tags=["Dependencies"],
    responses=ERROR_RESPONSES,
)
_WORK = "/work-items/{work_item_id}"
_BLOCKER = "/work-blockers/{blocker_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_BLOCKERS = TypeAdapter(schema.WorkBlockerPage)
_BLOCKER_SUMMARY = TypeAdapter(schema.BlockerSummary)
_GRAPH = TypeAdapter(schema.DependencyGraph)
_PATHS = TypeAdapter(schema.DependencyPaths)
_ORDER = TypeAdapter(schema.DependencyOrder)
_IMPACT = TypeAdapter(schema.DependencyImpact)
_SUMMARY = TypeAdapter(schema.DependencySummary)
_COORDINATION = TypeAdapter(schema.CoordinationContext)
_DEPENDENCY_CONTEXT = TypeAdapter(schema.DependencyDiscoveryContext)


@router.post(_WORK + "/coordination/context", operation_id="get_coordination_context")
def coordination_context(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CoordinationQueryInput,
    caller: Caller,
) -> schema.CoordinationContext:
    """Read the recorded dependency, relationship, blocker and readiness state."""
    query: CoordinationQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit"), default=25),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        value = op.manager.get_coordination_context(workspace_id, work_item_id, query)
        result = _COORDINATION.validate_python(
            {
                "work_item": export_work_item(value.work_item),
                "relationships": page_document(
                    value.relationships, export_relationship
                ),
                "prerequisites": page_document(
                    value.prerequisites, export_dependency_info
                ),
                "dependents": page_document(value.dependents, export_dependency_info),
                "blockers": page_document(
                    value.blockers,
                    lambda row: {
                        **structured_document(row),
                        "integrity_error": row.integrity_error,
                    },
                ),
                "readiness": export_dependency_readiness(value.readiness),
                "lifecycle_category": value.lifecycle_category.value,
                "maturity": value.maturity.value,
                "disposition": value.disposition.value,
                "truncated": value.truncated,
            }
        )
        maximum = caller.settings.maximum_context_bytes
        if len(_COORDINATION.dump_json(result)) > maximum:
            raise WorkManagerError(
                ErrorCode.CONTEXT_BUDGET_EXCEEDED,
                "Coordination context exceeds the configured byte budget",
                {"limit": maximum},
            )
        return result


@router.post(_WORK + "/dependencies/context", operation_id="get_dependency_context")
def dependency_context(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CoordinationQueryInput,
    caller: Caller,
) -> schema.DependencyDiscoveryContext:
    """Read visible dependency topology and readiness based on recorded state."""
    query: CoordinationQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit"), default=25),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        value = op.manager.get_dependency_context(
            workspace_id, work_item_id, query, context=op.context
        )
        result = _DEPENDENCY_CONTEXT.validate_python(
            {
                **structured_document(value),
                "prerequisites": [
                    export_dependency_info(row) for row in value.prerequisites
                ],
                "dependents": [export_dependency_info(row) for row in value.dependents],
                "blockers": [
                    {**structured_document(row), "integrity_error": row.integrity_error}
                    for row in value.blockers
                ],
            }
        )
        maximum = caller.settings.maximum_context_bytes
        if len(_DEPENDENCY_CONTEXT.dump_json(result)) > maximum:
            raise WorkManagerError(
                ErrorCode.CONTEXT_BUDGET_EXCEEDED,
                "Dependency context exceeds the configured byte budget",
                {"limit": maximum},
            )
        return result


def _export_impact(value: DependencyImpact) -> schema.DependencyImpact:
    return _IMPACT.validate_python(
        {
            **structured_document(value),
            "transitive_dependents": [
                export_dependency_node(node) for node in value.transitive_dependents
            ],
            "completed_dependents_affected": [
                str(identifier) for identifier in value.completed_dependents_affected
            ],
            "active_dependents_affected": [
                str(identifier) for identifier in value.active_dependents_affected
            ],
        }
    )


class ResolveBlocker(Protocol):
    def __call__(
        self,
        manager: WorkManager,
        scope: UUID,
        identifier: UUID,
        version: int,
        context: CallerContext,
        /,
        *,
        reason: str | None = None,
    ) -> WorkBlocker: ...


@router.get("/work-blockers", operation_id="list_work_blockers")
def list_work_blockers(
    workspace_id: UUID,
    caller: Caller,
    work_item_id: UUID | None = None,
    resolution_state: VisibilityInput = "active",
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.WorkBlockerPage:
    required = (
        READ if work_item_id is not None and resolution_state == "active" else HISTORY
    )
    query: WorkBlockerQueryInput = {
        "resolution_state": resolution_state,
        "limit": caller.page_size(limit),
        "offset": offset,
    }
    if work_item_id is not None:
        query["work_item_id"] = work_item_id
    with caller.workspace(workspace_id, required) as operation:
        if work_item_id is not None:
            operation.manager.get_work_item(
                workspace_id,
                work_item_id,
                include_archived=required == HISTORY,
                include_deleted=required == HISTORY,
            )
        page = operation.manager.list_work_blockers(workspace_id, query)
        return _BLOCKERS.validate_python(page_document(page, export_work_blocker))


@router.get(_WORK + "/blockers/summary", operation_id="get_blocker_summary")
def blocker_summary(
    workspace_id: UUID, work_item_id: UUID, caller: Caller
) -> schema.BlockerSummary:
    """Return exact counts by recorded dependency and explicit blocker reason."""
    with caller.workspace(workspace_id, HISTORY) as op:
        summary = op.manager.get_blocker_summary(workspace_id, work_item_id)
        return _BLOCKER_SUMMARY.validate_python(
            {
                **structured_document(summary),
                "satisfied_count": summary.satisfied_count,
                "total_blockers": summary.total_blockers,
                "ready": summary.ready,
            }
        )


@router.post(_WORK + "/blockers", operation_id="create_work_blocker", status_code=201)
def create_work_blocker(
    workspace_id: UUID,
    work_item_id: UUID,
    command: CreateWorkBlocker,
    caller: Caller,
    response: Response,
) -> schema.WorkBlocker:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.create_work_blocker(
            workspace_id, work_item_id, command, operation.context
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-blockers/{result.id}"
    )
    return export_work_blocker(result)


@router.get(_BLOCKER, operation_id="get_work_blocker")
def get_work_blocker(
    workspace_id: UUID,
    blocker_id: UUID,
    caller: Caller,
    response: Response,
    historical: bool = False,
) -> schema.WorkBlocker:
    with caller.workspace(workspace_id, HISTORY if historical else READ) as operation:
        result = operation.manager.get_work_blocker(workspace_id, blocker_id)
        if not historical:
            if result.resolved_at is not None:
                raise WorkManagerError(
                    ErrorCode.BLOCKER_NOT_FOUND, "Blocker is unavailable"
                )
            operation.manager.get_work_item(workspace_id, result.work_item_id)
    set_etag(response, result.version)
    return export_work_blocker(result)


@router.patch(_BLOCKER, operation_id="update_work_blocker")
def update_work_blocker(
    workspace_id: UUID,
    blocker_id: UUID,
    command: PatchInput[WorkBlockerPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.WorkBlocker:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.update_work_blocker(
            workspace_id,
            blocker_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_work_blocker(result)


def _resolution(action: str, mutate: ResolveBlocker) -> None:
    def execute(
        workspace_id: UUID,
        blocker_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: BlockerResolution | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.WorkBlocker:
        with caller.workspace(workspace_id, WRITE, write=True) as operation:
            version = expected_version(
                request, if_match, command.expected_version if command else None
            )
            result = mutate(
                operation.manager,
                workspace_id,
                blocker_id,
                version,
                operation.context,
                reason=command.reason if command else None,
            )
        set_etag(response, result.version)
        return export_work_blocker(result)

    router.add_api_route(
        _BLOCKER + f"/actions/{action}",
        execute,
        methods=["POST"],
        operation_id=f"{action}_work_blocker",
    )


_resolution("resolve", WorkManager.resolve_work_blocker)
_resolution("reopen", WorkManager.reopen_work_blocker)


@router.post("/relationships/traverse", operation_id="traverse_relationships")
def traverse_relationships(
    workspace_id: UUID,
    command: TraversalRequest,
    caller: Caller,
) -> schema.RelationshipTraversalResult:
    with caller.workspace(workspace_id, traversal_access(command)) as operation:
        return read_traversal(operation, workspace_id, command)


@router.post(_WORK + "/dependency-graph", operation_id="get_dependency_graph")
def dependency_graph(
    workspace_id: UUID,
    work_item_id: UUID,
    query: DependencyGraphQueryInput,
    caller: Caller,
) -> schema.DependencyGraph:
    """Return the recorded dependency graph, including edges to historical work."""
    with caller.workspace(workspace_id, HISTORY) as operation:
        graph = operation.manager.get_dependency_graph(
            workspace_id, work_item_id, query
        )
        return _GRAPH.validate_python(
            {
                **structured_document(graph),
                "nodes": [export_dependency_node(node) for node in graph.nodes],
            }
        )


@router.post("/dependencies/paths", operation_id="get_dependency_paths")
def dependency_paths(
    workspace_id: UUID,
    command: DependencyPathsRequest,
    caller: Caller,
) -> schema.DependencyPaths:
    with caller.workspace(workspace_id, HISTORY) as operation:
        paths = operation.manager.get_dependency_paths(
            workspace_id, command.source_id, command.target_id, command.query
        )
        return _PATHS.validate_python(structured_document(paths))


@router.post("/dependencies/order", operation_id="get_dependency_order")
def dependency_order(
    workspace_id: UUID,
    command: DependencyOrderRequest,
    caller: Caller,
) -> schema.DependencyOrder:
    with caller.workspace(workspace_id, HISTORY) as operation:
        order = operation.manager.get_dependency_order(
            workspace_id,
            command.work_item_ids,
            command.include_external_prerequisites,
            priority_tiebreak=command.priority_tiebreak,
        )
        return _ORDER.validate_python(structured_document(order))


@router.post(_WORK + "/dependency-impact", operation_id="get_dependency_impact")
def dependency_impact(
    workspace_id: UUID,
    work_item_id: UUID,
    query: DependencyGraphQueryInput,
    caller: Caller,
) -> schema.DependencyImpact:
    with caller.workspace(workspace_id, HISTORY) as operation:
        impact = operation.manager.get_dependency_impact(
            workspace_id, work_item_id, query
        )
        return _export_impact(impact)


@router.post("/dependencies/preview-change", operation_id="preview_dependency_change")
def preview_dependency_change(
    workspace_id: UUID,
    command: DependencyChangeRequest,
    caller: Caller,
) -> schema.DependencyImpact:
    with caller.workspace(workspace_id, HISTORY) as operation:
        impact = operation.manager.preview_dependency_change(
            workspace_id, command.change, command.query
        )
        return _export_impact(impact)


@router.post("/dependencies/summary", operation_id="get_dependency_summary")
def dependency_summary(
    workspace_id: UUID,
    command: WorkReadinessRequest,
    caller: Caller,
) -> schema.DependencySummary:
    with caller.workspace(workspace_id, work_query_access(command.query)) as operation:
        summary = operation.manager.get_dependency_summary(workspace_id, command.query)
        return _SUMMARY.validate_python(structured_document(summary))


@router.post("/work-items/actionable", operation_id="list_actionable_work")
def list_actionable(
    workspace_id: UUID,
    command: ActionableRequest,
    caller: Caller,
) -> schema.WorkItemPage:
    query: WorkItemQueryInput = {
        **command.query,
        "limit": caller.page_size(command.query.get("limit")),
    }
    with caller.workspace(workspace_id, work_query_access(query)) as operation:
        page = operation.manager.list_actionable_work(
            workspace_id, query, profile=command.profile
        )
        return export_work_item_page(page)


@router.post("/work-items/blocked", operation_id="list_blocked_work")
def list_blocked(
    workspace_id: UUID,
    command: WorkReadinessRequest,
    caller: Caller,
) -> schema.WorkItemPage:
    query: WorkItemQueryInput = {
        **command.query,
        "limit": caller.page_size(command.query.get("limit")),
    }
    with caller.workspace(workspace_id, work_query_access(query)) as operation:
        return export_work_item_page(
            operation.manager.list_blocked_work(workspace_id, query)
        )


@router.post("/work-items/ready", operation_id="list_ready_work")
def list_ready(
    workspace_id: UUID,
    command: WorkReadinessRequest,
    caller: Caller,
) -> schema.WorkItemPage:
    query: WorkItemQueryInput = {
        **command.query,
        "limit": caller.page_size(command.query.get("limit")),
    }
    with caller.workspace(workspace_id, work_query_access(query)) as operation:
        return export_work_item_page(
            operation.manager.list_ready_work(workspace_id, query)
        )
