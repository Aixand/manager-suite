from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.history.outputs import (
    export_history_summary,
    export_restoration_preview,
    export_revision,
    export_revision_comparison,
)
from work_manager.application.history.validation import (
    HistoryQueryInput,
    RestorationInput,
)
from work_manager.application.outputs import export_activity, page_document
from work_manager.interfaces.history import RevisionNeighbor, SemanticChanges
from work_manager.interfaces.requests import (
    CompareHistory,
    RestoreRevision,
    RevisionPage,
    RevisionQuery,
)
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    HISTORY,
    VERSION_HEADER,
    Caller,
    expected_version,
)

router = APIRouter(
    prefix="/workspaces/{workspace_id}/history",
    tags=["History"],
    responses=ERROR_RESPONSES,
)
_REVISIONS = TypeAdapter(RevisionPage)
_ACTIVITY = TypeAdapter(schema.HistoryActivityPage)


@router.get("/summary", operation_id="get_workspace_history_summary")
def history_summary(workspace_id: UUID, caller: Caller) -> schema.HistorySummary:
    with caller.workspace(workspace_id, HISTORY) as operation:
        return export_history_summary(
            operation.manager.get_workspace_history_summary(workspace_id)
        )


@router.get("/activity", operation_id="list_workspace_activity")
def list_activity(
    workspace_id: UUID,
    caller: Caller,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
) -> schema.HistoryActivityPage:
    with caller.workspace(workspace_id, HISTORY) as operation:
        page = operation.manager.list_workspace_activity(
            workspace_id, {"limit": caller.page_size(limit), "offset": offset}
        )
        return _ACTIVITY.validate_python(page_document(page, export_activity))


@router.post("/revisions/query", operation_id="list_resource_revisions")
def list_resource_revisions(
    workspace_id: UUID,
    command: RevisionQuery,
    caller: Caller,
) -> RevisionPage:
    query: HistoryQueryInput = {**command.get("query", {})}
    query["limit"] = caller.page_size(query.get("limit"))
    with caller.workspace(workspace_id, HISTORY) as operation:
        page = operation.manager.list_resource_revisions(
            workspace_id, command["target"], query
        )
        return _REVISIONS.validate_python(page_document(page, export_revision))


@router.get("/revisions/{revision_id}", operation_id="get_revision")
def get_revision(
    workspace_id: UUID, revision_id: UUID, caller: Caller
) -> schema.Revision:
    with caller.workspace(workspace_id, HISTORY) as operation:
        return export_revision(
            operation.manager.get_revision(workspace_id, revision_id)
        )


@router.post("/revisions/nearest/query", operation_id="get_nearest_resource_revision")
def nearest_revision(
    workspace_id: UUID, command: RevisionNeighbor, caller: Caller
) -> schema.Revision:
    """Read the latest revision, or the latest strictly before a revision number."""
    kind = command.get("revision_kind", "resource_state")
    with caller.workspace(workspace_id, HISTORY) as op:
        if (before := command.get("before_revision")) is None:
            revision = op.manager.get_latest_resource_revision(
                workspace_id, command["target"], kind
            )
        else:
            revision = op.manager.get_previous_resource_revision(
                workspace_id, command["target"], before, kind
            )
        return export_revision(revision)


@router.post("/revisions/changes/query", operation_id="list_semantic_changes")
def semantic_changes(
    workspace_id: UUID, command: SemanticChanges, caller: Caller
) -> RevisionPage:
    requested = command.get("query", {})
    query: HistoryQueryInput = {
        **requested,
        "limit": caller.page_size(requested.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        if command["kind"] == "work_definition":
            page = op.manager.list_definition_changes(workspace_id, query)
        else:
            page = op.manager.list_knowledge_changes(workspace_id, query)
        return _REVISIONS.validate_python(page_document(page, export_revision))


@router.post("/resources/activity/query", operation_id="list_resource_activity")
def resource_activity(
    workspace_id: UUID, command: RevisionQuery, caller: Caller
) -> schema.HistoryActivityPage:
    requested = command.get("query", {})
    query: HistoryQueryInput = {
        **requested,
        "limit": caller.page_size(requested.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        page = op.manager.list_resource_activity(workspace_id, command["target"], query)
        return _ACTIVITY.validate_python(page_document(page, export_activity))


@router.post("/compare", operation_id="compare_resource_revisions")
def compare_revisions(
    workspace_id: UUID,
    command: CompareHistory,
    caller: Caller,
) -> schema.RevisionComparison:
    """Compare recorded snapshots while preserving each applicable revision number."""
    with caller.workspace(workspace_id, HISTORY) as operation:
        return export_revision_comparison(
            operation.manager.compare_resource_revisions(
                workspace_id,
                command["from_revision_id"],
                command["to_revision_id"],
                command.get("options"),
            )
        )


@router.post(
    "/revisions/{revision_id}/restoration/preview",
    operation_id="preview_revision_restoration",
)
def preview_restoration(
    workspace_id: UUID,
    revision_id: UUID,
    caller: Caller,
) -> schema.RestorationPreview:
    """Preview the restorable fields and reported consequences without mutation."""
    with caller.workspace(workspace_id, HISTORY) as operation:
        return export_restoration_preview(
            operation.manager.preview_revision_restoration(workspace_id, revision_id)
        )


@router.post(
    "/revisions/{revision_id}/restoration", operation_id="restore_resource_revision"
)
def restore(
    workspace_id: UUID,
    revision_id: UUID,
    command: RestoreRevision,
    caller: Caller,
    request: Request,
    if_match: VERSION_HEADER = None,
) -> schema.Revision:
    """Restore eligible fields at the current resource version and append a revision."""
    with caller.workspace(
        workspace_id, HISTORY | {Capability.WRITE}, write=True
    ) as operation:
        restoration: RestorationInput = {
            "source_revision_id": revision_id,
            "expected_version": expected_version(
                request, if_match, command.expected_version
            ),
            "reason": command.reason,
        }
        return export_revision(
            operation.manager.restore_resource_revision(
                workspace_id,
                command.target,
                restoration,
                operation.context,
            )
        )
