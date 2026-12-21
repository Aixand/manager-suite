from collections.abc import Callable
from typing import Annotated, TypeVar
from uuid import UUID

from fastapi import APIRouter, Body, Query
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.context import HistoryTimeline
from work_manager.application.history.outputs import (
    export_change_correlation_context,
    export_change_impact,
    export_historical_context,
    export_historical_resource_state,
    export_history_coverage,
    export_history_integrity,
    export_history_storage_summary,
    export_history_summary,
    export_history_timeline,
    export_history_trace,
    export_provenance_trace,
    export_revision_comparison,
)
from work_manager.application.history.validation import (
    CompareRevisionsInput,
    HistoricalAnchorInput,
    HistoryQueryInput,
    HistoryTraversalInput,
)
from work_manager.application.outputs import export_activity, page_document
from work_manager.application.service import WorkManager
from work_manager.interfaces.history import (
    HistoricalContextRequest,
    HistoryChangePreview,
    HistoryImpactRequest,
    HistoryReference,
    HistoryTraceRequest,
    RecordedAt,
    RecordedVersion,
    ScopedTimelineRequest,
    TimelineRequest,
)
from work_manager.interfaces.rest.boundary import ERROR_RESPONSES, HISTORY, Caller

router = APIRouter(
    prefix="/workspaces/{workspace_id}/history",
    tags=["History"],
    responses=ERROR_RESPONSES,
)
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_ACTIVITY = TypeAdapter(schema.HistoryActivityPage)
_CONTEXT = TypeAdapter(schema.HistoricalContext)
_TIMELINE = TypeAdapter(schema.HistoryTimeline)
_TRACE = TypeAdapter(schema.HistoryTrace)
_T = TypeVar("_T")


def _query(caller: Caller, query: HistoryQueryInput) -> HistoryQueryInput:
    return {**query, "limit": caller.page_size(query.get("limit"))}


def _options(caller: Caller, options: HistoryTraversalInput) -> HistoryTraversalInput:
    return {
        **options,
        "max_resources": caller.page_size(options.get("max_resources"), default=100),
    }


def _bounded(caller: Caller, value: _T, schema_adapter: TypeAdapter[_T]) -> _T:
    maximum = caller.settings.maximum_context_bytes
    if len(schema_adapter.dump_json(value)) > maximum:
        raise WorkManagerError(
            ErrorCode.CONTEXT_BUDGET_EXCEEDED,
            "The history response exceeds its byte budget",
            {"limit": maximum},
        )
    return value


@router.post(
    "/operations/{operation_id}/activity/query", operation_id="list_operation_events"
)
def operation_activity(
    workspace_id: UUID, operation_id: UUID, command: HistoryQueryInput, caller: Caller
) -> schema.HistoryActivityPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_operation_events(
            workspace_id, operation_id, _query(caller, command)
        )
        return _ACTIVITY.validate_python(page_document(page, export_activity))


@router.post("/coverage/query", operation_id="get_history_coverage")
def coverage(
    workspace_id: UUID, command: HistoryReference, caller: Caller
) -> schema.HistoryCoverage:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_history_coverage(
            op.manager.get_history_coverage(workspace_id, command["target"])
        )


@router.post("/state/query", operation_id="get_historical_resource_state")
def historical_state(
    workspace_id: UUID,
    command: Annotated[RecordedVersion | RecordedAt, Body(discriminator="kind")],
    caller: Caller,
) -> schema.HistoricalResourceState:
    with caller.workspace(workspace_id, HISTORY) as op:
        target = command["target"]
        if command["kind"] == "as_of":
            result = op.manager.get_resource_as_of(
                workspace_id, target, command["as_of"]
            )
        else:
            result = op.manager.get_resource_at_revision(
                workspace_id,
                target,
                command["revision_number"],
                command.get("revision_kind", "resource_state"),
            )
        return export_historical_resource_state(result)


@router.post("/context/query", operation_id="get_historical_resource_context")
def historical_context(
    workspace_id: UUID, command: HistoricalContextRequest, caller: Caller
) -> schema.HistoricalContext:
    requested = command.get("anchor", {})
    anchor: HistoricalAnchorInput = {
        **requested,
        "limit": caller.page_size(requested.get("limit"), default=20),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        result = op.manager.get_historical_resource_context(
            workspace_id, command["target"], anchor
        )
        return _bounded(caller, export_historical_context(result), _CONTEXT)


@router.post(
    "/decisions/{decision_id}/context/query",
    operation_id="get_historical_decision_context",
)
def historical_decision_context(
    workspace_id: UUID,
    decision_id: UUID,
    command: HistoricalAnchorInput,
    caller: Caller,
) -> schema.HistoricalContext:
    anchor: HistoricalAnchorInput = {
        **command,
        "limit": caller.page_size(command.get("limit"), default=20),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        result = op.manager.get_historical_decision_context(
            workspace_id, decision_id, anchor
        )
        return _bounded(caller, export_historical_context(result), _CONTEXT)


@router.post("/timeline/query", operation_id="get_resource_timeline")
def timeline(
    workspace_id: UUID, command: TimelineRequest, caller: Caller
) -> schema.HistoryTimeline:
    with caller.workspace(workspace_id, HISTORY) as op:
        result = op.manager.get_resource_timeline(
            workspace_id,
            command["target"],
            _query(caller, command.get("query", {})),
            _options(caller, command.get("options", {})),
        )
        return _bounded(caller, export_history_timeline(result), _TIMELINE)


def _timeline(
    path: str,
    operation_id: str,
    read: Callable[
        [WorkManager, UUID, UUID, HistoryQueryInput, HistoryTraversalInput],
        HistoryTimeline,
    ],
) -> None:
    def get(
        workspace_id: UUID,
        target_id: UUID,
        command: ScopedTimelineRequest,
        caller: Caller,
    ) -> schema.HistoryTimeline:
        with caller.workspace(workspace_id, HISTORY) as op:
            result = read(
                op.manager,
                workspace_id,
                target_id,
                _query(caller, command.get("query", {})),
                _options(caller, command.get("options", {})),
            )
            return _bounded(caller, export_history_timeline(result), _TIMELINE)

    router.add_api_route(path, get, methods=["POST"], operation_id=operation_id)


_timeline(
    "/projects/{target_id}/timeline",
    "get_project_timeline",
    WorkManager.get_project_timeline,
)
_timeline(
    "/collections/{target_id}/timeline",
    "get_collection_timeline",
    WorkManager.get_collection_timeline,
)
_timeline(
    "/actors/{target_id}/timeline", "get_actor_timeline", WorkManager.get_actor_timeline
)


@router.post("/trace/query", operation_id="get_related_historical_records")
def trace(
    workspace_id: UUID, command: HistoryTraceRequest, caller: Caller
) -> schema.HistoryTrace:
    with caller.workspace(workspace_id, HISTORY) as op:
        result = op.manager.get_related_historical_records(
            workspace_id,
            command["target"],
            _options(caller, command.get("options", {})),
        )
        return _bounded(caller, export_history_trace(result), _TRACE)


@router.post("/provenance/query", operation_id="get_resource_provenance")
def provenance(
    workspace_id: UUID, command: HistoryTraceRequest, caller: Caller
) -> schema.ProvenanceTrace:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_provenance_trace(
            op.manager.get_resource_provenance(
                workspace_id,
                command["target"],
                _options(caller, command.get("options", {})),
            )
        )


@router.post(
    "/correlations/{correlation}/query", operation_id="get_change_correlation_context"
)
def correlation_context(
    workspace_id: UUID,
    correlation: str,
    command: HistoryQueryInput,
    caller: Caller,
) -> schema.CorrelationContext:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_change_correlation_context(
            op.manager.get_change_correlation_context(
                workspace_id,
                correlation,
                _query(caller, command),
            )
        )


@router.post("/activity/query", operation_id="query_workspace_activity")
def activity(
    workspace_id: UUID, command: HistoryQueryInput, caller: Caller
) -> schema.HistoryActivityPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_workspace_activity(workspace_id, _query(caller, command))
        return _ACTIVITY.validate_python(page_document(page, export_activity))


@router.post(
    "/revisions/{revision_id}/compare-current",
    operation_id="compare_revision_with_current",
)
def compare_current(
    workspace_id: UUID,
    revision_id: UUID,
    command: CompareRevisionsInput,
    caller: Caller,
) -> schema.RevisionComparison:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_revision_comparison(
            op.manager.compare_revision_with_current(workspace_id, revision_id, command)
        )


@router.get("/integrity", operation_id="check_history_integrity")
def integrity(
    workspace_id: UUID, caller: Caller, limit: _Limit = None
) -> schema.HistoryIntegrity:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_history_integrity(
            op.manager.check_history_integrity(
                workspace_id, {"limit": caller.page_size(limit)}
            )
        )


@router.get("/storage-summary", operation_id="get_history_storage_summary")
def storage(workspace_id: UUID, caller: Caller) -> schema.HistoryStorageSummary:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_history_storage_summary(
            op.manager.get_history_storage_summary(workspace_id)
        )


@router.post(
    "/projects/{project_id}/summary", operation_id="get_project_history_summary"
)
def project_summary(
    workspace_id: UUID,
    project_id: UUID,
    command: ScopedTimelineRequest,
    caller: Caller,
) -> schema.HistorySummary:
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_history_summary(
            op.manager.get_project_history_summary(
                workspace_id,
                project_id,
                _query(caller, command.get("query", {})),
                _options(caller, command.get("options", {})),
            )
        )


@router.post("/impact/query", operation_id="get_change_impact")
def impact(
    workspace_id: UUID, command: HistoryImpactRequest, caller: Caller
) -> schema.ChangeImpact:
    requested = command.get("query", {})
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_change_impact(
            op.manager.get_change_impact(
                workspace_id,
                command["target"],
                command["category"],
                {**requested, "limit": caller.page_size(requested.get("limit"))},
            )
        )


@router.post("/impact/preview", operation_id="preview_resource_change")
def preview(
    workspace_id: UUID, command: HistoryChangePreview, caller: Caller
) -> schema.ChangeImpact:
    requested = command.get("query", {})
    with caller.workspace(workspace_id, HISTORY) as op:
        return export_change_impact(
            op.manager.preview_resource_change(
                workspace_id,
                command["target"],
                command["patch"],
                {**requested, "limit": caller.page_size(requested.get("limit"))},
            )
        )
