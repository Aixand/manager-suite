from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.outputs import (
    export_dependency_info,
    export_dependency_readiness,
    export_relationship,
    export_work_item,
    page_document,
)
from work_manager.application.relationships.validation import (
    AddDependency,
    CreateRelationship,
    RelationshipKindInput,
    RelationshipPatch,
    RelationshipQueryInput,
    RemoveRelationship,
)
from work_manager.core.relationships import RelatedWork
from work_manager.interfaces.requests import (
    BatchInput,
    OffsetPage,
    PatchInput,
    ReplaceDependency,
    VersionInput,
)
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
    tags=["Relationships"],
    responses=ERROR_RESPONSES,
)
_RELATIONSHIP = "/relationships/{relationship_id}"
_DEPENDENCY = "/dependencies/{dependency_id}"
_WORK = "/work-items/{work_item_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_RELATIONSHIPS = TypeAdapter(schema.RelationshipPage)
_DEPENDENCIES = TypeAdapter(schema.DependencyPage)
_RELATED_WORK = TypeAdapter(OffsetPage[schema.RelatedWork])


def _related_work_document(value: RelatedWork) -> schema.RelatedWork:
    return {
        "relationship": export_relationship(value.relationship),
        "work_item": export_work_item(value.work_item),
    }


@router.post(_WORK + "/related-work/query", operation_id="list_related_work")
def related_work(
    workspace_id: UUID,
    work_item_id: UUID,
    command: RelationshipQueryInput,
    caller: Caller,
    historical: bool = False,
) -> OffsetPage[schema.RelatedWork]:
    query: RelationshipQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    historical = historical or query.get("removal_state", "active") != "active"
    with caller.workspace(workspace_id, HISTORY if historical else READ) as op:
        op.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=historical,
            include_deleted=historical,
        )
        page = op.manager.list_related_work(
            workspace_id, work_item_id, query, available_only=not historical
        )
        return _RELATED_WORK.validate_python(
            page_document(page, _related_work_document)
        )


@router.get("/relationships", operation_id="list_relationships")
def list_relationships(
    workspace_id: UUID,
    caller: Caller,
    kind: RelationshipKindInput | None = None,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.RelationshipPage:
    query: RelationshipQueryInput = {"limit": caller.page_size(limit), "offset": offset}
    if kind is not None:
        query["kind"] = kind
    with caller.workspace(workspace_id, READ) as operation:
        return _RELATIONSHIPS.validate_python(
            page_document(
                operation.manager.list_relationships(
                    workspace_id, query, available_only=True
                ),
                export_relationship,
            )
        )


@router.post("/relationships/query", operation_id="query_relationships")
def query_relationships(
    workspace_id: UUID,
    command: RelationshipQueryInput,
    caller: Caller,
    historical: bool = False,
) -> schema.RelationshipPage:
    query: RelationshipQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    historical = historical or query.get("removal_state", "active") != "active"
    required = HISTORY if historical else READ
    with caller.workspace(workspace_id, required) as operation:
        return _RELATIONSHIPS.validate_python(
            page_document(
                operation.manager.list_relationships(
                    workspace_id, query, available_only=not historical
                ),
                export_relationship,
            )
        )


@router.post("/relationships", operation_id="create_relationship", status_code=201)
def create_relationship(
    workspace_id: UUID,
    command: CreateRelationship,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.Relationship:
    """Create a typed relationship and validate both endpoints and graph invariants."""
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        if command.get("workspace_id", workspace_id) != workspace_id:
            raise WorkManagerError(
                ErrorCode.WORKSPACE_MISMATCH, "Command workspace must match the route"
            )
        result = operation.manager.create_relationship(
            command,
            operation.context,
            idempotency_key=operation.idempotency_key(key),
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/relationships/{result.id}"
    )
    return export_relationship(result)


@router.get(_RELATIONSHIP, operation_id="get_relationship")
def get_relationship(
    workspace_id: UUID,
    relationship_id: UUID,
    caller: Caller,
    response: Response,
    include_removed: bool = False,
) -> schema.Relationship:
    with caller.workspace(
        workspace_id, HISTORY if include_removed else READ
    ) as operation:
        result = operation.manager.get_relationship(
            workspace_id,
            relationship_id,
            include_removed=include_removed,
            available_only=not include_removed,
        )
    set_etag(response, result.version)
    return export_relationship(result)


@router.post(
    "/relationships/batch", operation_id="bulk_create_relationships", status_code=201
)
def create_relationship_batch(
    workspace_id: UUID,
    command: BatchInput[CreateRelationship],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.Relationship]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        rows = op.manager.bulk_create_relationships(
            workspace_id,
            command["commands"],
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
        return [export_relationship(row) for row in rows]


@router.post(
    "/relationships/batch/actions/remove", operation_id="bulk_remove_relationships"
)
def remove_relationship_batch(
    workspace_id: UUID, command: BatchInput[RemoveRelationship], caller: Caller
) -> list[schema.Relationship]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        rows = op.manager.bulk_remove_relationships(
            workspace_id, command["commands"], op.context
        )
        return [export_relationship(row) for row in rows]


@router.post(
    "/dependencies/batch", operation_id="bulk_add_dependencies", status_code=201
)
def add_dependency_batch(
    workspace_id: UUID,
    command: BatchInput[AddDependency],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.Relationship]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        rows = op.manager.bulk_add_dependencies(
            workspace_id,
            command["commands"],
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
        return [export_relationship(row) for row in rows]


@router.post(
    "/dependencies/batch/actions/remove", operation_id="bulk_remove_dependencies"
)
def remove_dependency_batch(
    workspace_id: UUID, command: BatchInput[RemoveRelationship], caller: Caller
) -> list[schema.Relationship]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        rows = op.manager.bulk_remove_dependencies(
            workspace_id, command["commands"], op.context
        )
        return [export_relationship(row) for row in rows]


@router.patch(_RELATIONSHIP, operation_id="update_relationship")
def update_relationship(
    workspace_id: UUID,
    relationship_id: UUID,
    command: PatchInput[RelationshipPatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Relationship:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.update_relationship(
            workspace_id,
            relationship_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_relationship(result)


@router.delete(_RELATIONSHIP, operation_id="remove_relationship")
def remove_relationship(
    workspace_id: UUID,
    relationship_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Relationship:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.remove_relationship(
            workspace_id,
            relationship_id,
            expected_version(request, if_match, None),
            operation.context,
        )
    set_etag(response, result.version)
    return export_relationship(result)


@router.post(_RELATIONSHIP + "/actions/restore", operation_id="restore_relationship")
def restore_relationship(
    workspace_id: UUID,
    relationship_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    command: VersionInput | None = None,
    if_match: VERSION_HEADER = None,
) -> schema.Relationship:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.restore_relationship(
            workspace_id,
            relationship_id,
            expected_version(
                request, if_match, command.expected_version if command else None
            ),
            operation.context,
        )
    set_etag(response, result.version)
    return export_relationship(result)


@router.post("/dependencies", operation_id="add_dependency", status_code=201)
def add_dependency(
    workspace_id: UUID,
    command: AddDependency,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.Relationship:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.add_dependency(
            workspace_id,
            command["dependent_id"],
            command["prerequisite_id"],
            operation.context,
            description=command.get("description", ""),
            reason=command.get("reason"),
            metadata=command.get("metadata"),
            idempotency_key=operation.idempotency_key(key),
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/relationships/{result.id}"
    )
    return export_relationship(result)


@router.get(_DEPENDENCY, operation_id="get_dependency")
def get_dependency(
    workspace_id: UUID,
    dependency_id: UUID,
    caller: Caller,
    response: Response,
    include_removed: bool = False,
) -> schema.Relationship:
    """Read a dependency with optional recorded-state visibility."""
    with caller.workspace(workspace_id, HISTORY if include_removed else READ) as op:
        result = op.manager.get_dependency(
            workspace_id,
            dependency_id,
            include_removed=include_removed,
            available_only=not include_removed,
        )
    set_etag(response, result.version)
    return export_relationship(result)


@router.delete(_DEPENDENCY, operation_id="remove_dependency")
def remove_dependency(
    workspace_id: UUID,
    dependency_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Relationship:
    """Remove a dependency relationship at the expected version."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        result = op.manager.remove_dependency(
            workspace_id,
            dependency_id,
            expected_version(request, if_match, None),
            op.context,
        )
    set_etag(response, result.version)
    return export_relationship(result)


@router.post(_DEPENDENCY + "/actions/replace", operation_id="replace_dependency")
def replace_dependency(
    workspace_id: UUID,
    dependency_id: UUID,
    command: ReplaceDependency,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.Relationship:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.replace_dependency(
            workspace_id,
            dependency_id,
            command.new_prerequisite_id,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_relationship(result)


@router.get(_WORK + "/prerequisites", operation_id="list_prerequisites")
def list_prerequisites(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    historical: bool = False,
) -> schema.DependencyPage:
    with caller.workspace(workspace_id, HISTORY if historical else READ) as operation:
        operation.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=historical,
            include_deleted=historical,
        )
        page = operation.manager.list_prerequisites(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
            available_only=not historical,
        )
        return _DEPENDENCIES.validate_python(
            page_document(page, export_dependency_info)
        )


@router.get(_WORK + "/dependents", operation_id="list_dependents")
def list_dependents(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    historical: bool = False,
) -> schema.DependencyPage:
    with caller.workspace(workspace_id, HISTORY if historical else READ) as operation:
        operation.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=historical,
            include_deleted=historical,
        )
        page = operation.manager.list_dependents(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
            available_only=not historical,
        )
        return _DEPENDENCIES.validate_python(
            page_document(page, export_dependency_info)
        )


@router.get(_WORK + "/readiness", operation_id="get_dependency_readiness")
def dependency_readiness(
    workspace_id: UUID,
    work_item_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    historical: bool = False,
) -> schema.DependencyReadiness:
    """Evaluate available dependencies or the recorded state with history access."""
    with caller.workspace(workspace_id, HISTORY if historical else READ) as operation:
        operation.manager.get_work_item(
            workspace_id,
            work_item_id,
            include_archived=historical,
            include_deleted=historical,
        )
        result = operation.manager.get_dependency_readiness(
            workspace_id,
            work_item_id,
            {"limit": caller.page_size(limit), "offset": offset},
            available_only=not historical,
        )
        return export_dependency_readiness(result)
