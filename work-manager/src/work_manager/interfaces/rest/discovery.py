from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Query
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.bulk.contracts import (
    BulkOperationSubmission,
    BulkWorkMutationSubmission,
)
from work_manager.application.bulk.models import BulkTargetInput
from work_manager.application.discovery.context_models import (
    ContextRequest,
    ProfileInput,
)
from work_manager.application.discovery.outputs import (
    export_context_package,
    export_query_aggregation,
    export_query_capabilities,
    export_query_page,
    export_search_page,
)
from work_manager.application.discovery.validation import QuerySpecInput, query_document
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.productivity_outputs import (
    export_bulk_operation,
    export_bulk_operation_context,
    export_bulk_preview,
)
from work_manager.core.outcome_documents import structured_document
from work_manager.interfaces.discovery import (
    context_access,
    query_access,
    search_access,
)
from work_manager.interfaces.discovery_queries import (
    ChangedResourcesQuery,
    HistoricalDiscoveryQuery,
    KnowledgeScopeQuery,
    ScopedQuery,
    execute_changed_resources_query,
    execute_historical_discovery_query,
    execute_knowledge_scope_query,
    execute_scoped_query,
)
from work_manager.interfaces.knowledge import applicability_access
from work_manager.interfaces.requests import (
    AggregateRequest,
    QueryRequest,
    SearchRequest,
)
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    HISTORY,
    IDEMPOTENCY_HEADER,
    READ,
    WRITE,
    Caller,
)

router = APIRouter(prefix="/workspaces/{workspace_id}", responses=ERROR_RESPONSES)
_QUERY = TypeAdapter(QuerySpecInput)
_PROFILE = TypeAdapter(schema.ContextProfile)
_TARGETS = TypeAdapter(schema.BulkTargets)
_BULK_CONTEXT = TypeAdapter(schema.BulkOperationContext)


@router.post("/query/validate", operation_id="validate_query", tags=["Discovery"])
def validate_query(
    workspace_id: UUID, command: QuerySpecInput, caller: Caller
) -> QuerySpecInput:
    with caller.workspace(workspace_id, query_access(command)) as op:
        return _QUERY.validate_python(
            query_document(op.manager.validate_query(command))
        )


@router.get(
    "/context/profiles", operation_id="list_context_profiles", tags=["Discovery"]
)
def list_context_profiles(
    workspace_id: UUID, caller: Caller
) -> list[schema.ContextProfile]:
    with caller.workspace(workspace_id, READ) as op:
        return [
            _PROFILE.validate_python(structured_document(profile))
            for profile in op.manager.list_context_profiles()
        ]


@router.get(
    "/context/profiles/{profile}",
    operation_id="get_context_profile",
    tags=["Discovery"],
)
def get_context_profile(
    workspace_id: UUID, profile: ProfileInput, caller: Caller
) -> schema.ContextProfile:
    with caller.workspace(workspace_id, READ) as op:
        return _PROFILE.validate_python(
            structured_document(op.manager.get_context_profile(profile))
        )


@router.get("/access", operation_id="get_workspace_access", tags=["Discovery"])
def workspace_access(workspace_id: UUID, caller: Caller) -> schema.WorkspaceAccess:
    with caller.workspace(workspace_id, frozenset()) as operation:
        return {
            "workspace_id": str(workspace_id),
            "capabilities": sorted(
                capability.value for capability in operation.grant.capabilities
            ),
        }


@router.get(
    "/query/capabilities", operation_id="get_query_capabilities", tags=["Discovery"]
)
def query_capabilities(workspace_id: UUID, caller: Caller) -> schema.QueryCapabilities:
    with caller.workspace(workspace_id, READ) as operation:
        return export_query_capabilities(operation.manager.get_query_capabilities())


@router.post("/query", operation_id="query_resources", tags=["Discovery"])
def query_resources(
    workspace_id: UUID,
    command: QueryRequest,
    caller: Caller,
) -> schema.QueryPage:
    """Run the versioned query grammar using its canonical bounded cursor contract."""
    query = command["query"]
    with caller.workspace(workspace_id, query_access(query)) as operation:
        return export_query_page(
            operation.manager.query_resources(
                workspace_id,
                query,
                page_size=caller.page_size(command.get("page_size")),
                cursor=command.get("cursor"),
                as_of=command.get("as_of"),
                context=operation.context,
            )
        )


@router.post("/query/scope", operation_id="query_scoped_work", tags=["Discovery"])
def query_scoped_work(
    workspace_id: UUID,
    command: Annotated[ScopedQuery, Body()],
    caller: Caller,
) -> schema.QueryPage:
    query = command.get("query")
    with caller.workspace(
        workspace_id, query_access(query) if query is not None else READ
    ) as op:
        return execute_scoped_query(
            op, workspace_id, command, caller.page_size(command.get("page_size"))
        )


@router.post(
    "/query/changes", operation_id="query_changed_resources", tags=["Discovery"]
)
def query_changed_resources(
    workspace_id: UUID, command: ChangedResourcesQuery, caller: Caller
) -> schema.QueryPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        return execute_changed_resources_query(
            op, workspace_id, command, caller.page_size(command.get("page_size"))
        )


@router.post(
    "/query/knowledge", operation_id="query_scoped_knowledge", tags=["Discovery"]
)
def query_scoped_knowledge(
    workspace_id: UUID, command: KnowledgeScopeQuery, caller: Caller
) -> schema.ApplicableKnowledgePage:
    """Query work or project knowledge with visible applicability reasons."""
    filters = command.get("filters", {})
    with caller.workspace(workspace_id, applicability_access(filters)) as op:
        return execute_knowledge_scope_query(
            op, workspace_id, command, caller.page_size(filters.get("limit"))
        )


@router.post(
    "/query/historical-context",
    operation_id="query_historical_context",
    tags=["Discovery"],
)
def query_historical_context(
    workspace_id: UUID, command: HistoricalDiscoveryQuery, caller: Caller
) -> schema.HistoricalContext:
    """Read an anchored historical context filtered to the requested visibility."""
    with caller.workspace(workspace_id, HISTORY) as op:
        return execute_historical_discovery_query(
            op,
            workspace_id,
            command,
            caller.page_size(command["anchor"].get("limit")),
            caller.settings.maximum_context_bytes,
        )


@router.post("/search", operation_id="search_resources", tags=["Discovery"])
def search_resources(
    workspace_id: UUID,
    command: SearchRequest,
    caller: Caller,
) -> schema.SearchPage:
    """Search selected resource families and return the canonical relevance order."""
    with caller.workspace(workspace_id, search_access(command)) as operation:
        return export_search_page(
            operation.manager.search_resources(
                workspace_id,
                command["text"],
                command["families"],
                command.get("filters"),
                page_size=caller.page_size(command.get("page_size")),
                cursor=command.get("cursor"),
                visibility=command.get("visibility", "available"),
                include_excerpt=command.get("include_excerpt", False),
                historical=command.get("historical", False),
                as_of=command.get("as_of"),
                context=operation.context,
            )
        )


@router.post("/aggregate", operation_id="aggregate_resources", tags=["Discovery"])
def aggregate_resources(
    workspace_id: UUID,
    command: AggregateRequest,
    caller: Caller,
) -> schema.QueryAggregation:
    """Compute exact bounded aggregates over the canonical query selection."""
    aggregation = command["aggregation"]
    with caller.workspace(
        workspace_id, query_access(aggregation["query"])
    ) as operation:
        return export_query_aggregation(
            operation.manager.aggregate_resources(
                workspace_id,
                aggregation,
                as_of=command.get("as_of"),
                context=operation.context,
            )
        )


@router.post("/context", operation_id="build_context", tags=["Discovery"])
def build_context(
    workspace_id: UUID,
    command: ContextRequest,
    caller: Caller,
) -> schema.ContextPackage:
    """Assemble bounded context for a resource and return its completeness manifest."""
    maximum = caller.settings.maximum_context_bytes
    budget = command.get("budget", {})
    supplied = budget.get("maximum_serialized_bytes")
    if supplied is not None and supplied > maximum:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "Context byte limit exceeds the server maximum",
            {"limit": maximum},
        )
    command = {
        **command,
        "budget": {
            **command.get("budget", {}),
            "maximum_serialized_bytes": maximum if supplied is None else supplied,
        },
    }
    with caller.workspace(workspace_id, context_access(command)) as operation:
        return export_context_package(
            operation.manager.build_context(
                workspace_id, command, context=operation.context
            )
        )


@router.post("/bulk/preview", operation_id="preview_bulk_operation", tags=["Bulk"])
def preview_bulk_operation(
    workspace_id: UUID,
    command: Annotated[BulkOperationSubmission, Body()],
    caller: Caller,
) -> schema.BulkPreview:
    """Validate the batch in a rolled-back transaction without emitting events."""
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        return export_bulk_preview(
            operation.manager.preview_bulk_operation(
                workspace_id,
                command,
                context=operation.context,
            )
        )


@router.post(
    "/bulk/targets/resolve", operation_id="resolve_bulk_targets", tags=["Bulk"]
)
def resolve_bulk_targets(
    workspace_id: UUID, command: BulkTargetInput, caller: Caller
) -> schema.BulkTargets:
    query = command.get("query")
    with caller.workspace(
        workspace_id, query_access(query) if query is not None else READ
    ) as op:
        targets = op.manager.resolve_bulk_targets(
            workspace_id, command, context=op.context
        )
        return _TARGETS.validate_python(structured_document(targets))


@router.get(
    "/bulk/operations/{receipt_id}/context",
    operation_id="get_bulk_operation_context",
    tags=["Bulk"],
)
def get_bulk_operation_context(
    workspace_id: UUID,
    receipt_id: UUID,
    caller: Caller,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
) -> schema.BulkOperationContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        context = export_bulk_operation_context(
            op.manager.get_bulk_operation_context(
                workspace_id,
                receipt_id,
                {"limit": caller.page_size(limit), "offset": offset},
                context=op.context,
            )
        )
        maximum = caller.settings.maximum_context_bytes
        if len(_BULK_CONTEXT.dump_json(context)) > maximum:
            raise WorkManagerError(
                ErrorCode.CONTEXT_BUDGET_EXCEEDED,
                "Bulk operation context exceeds the configured byte budget",
                {"limit": maximum},
            )
        return context


@router.post("/bulk/execute", operation_id="execute_bulk_operation", tags=["Bulk"])
def execute_bulk_operation(
    workspace_id: UUID,
    command: Annotated[BulkOperationSubmission, Body()],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.BulkOperationResult:
    """Execute an atomic batch and return a durable result on commit."""
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        return export_bulk_operation(
            operation.manager.execute_bulk_operation(
                workspace_id,
                command,
                context=operation.context,
                idempotency_key=operation.idempotency_key(key),
            )
        )


@router.post(
    "/bulk/work-items/preview", operation_id="preview_bulk_work_mutation", tags=["Bulk"]
)
def preview_bulk_work_mutation(
    workspace_id: UUID,
    command: Annotated[BulkWorkMutationSubmission, Body()],
    caller: Caller,
) -> schema.BulkPreview:
    """Resolve a stable work-item selection and preview one atomic action."""
    required = WRITE
    if (query := command["selection"].get("query")) is not None:
        required |= query_access(query)
    with caller.workspace(workspace_id, required, write=True) as operation:
        return export_bulk_preview(
            operation.manager.preview_bulk_work_mutation(
                workspace_id,
                command,
                context=operation.context,
            )
        )


@router.post(
    "/bulk/work-items/execute", operation_id="bulk_mutate_work_items", tags=["Bulk"]
)
def bulk_mutate_work_items(
    workspace_id: UUID,
    command: Annotated[BulkWorkMutationSubmission, Body()],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.BulkOperationResult:
    """Mutate a bounded work-item selection with canonical per-target preconditions."""
    required = WRITE
    if (query := command["selection"].get("query")) is not None:
        required |= query_access(query)
    with caller.workspace(workspace_id, required, write=True) as operation:
        return export_bulk_operation(
            operation.manager.bulk_mutate_work_items(
                workspace_id,
                command,
                context=operation.context,
                idempotency_key=operation.idempotency_key(key),
            )
        )
