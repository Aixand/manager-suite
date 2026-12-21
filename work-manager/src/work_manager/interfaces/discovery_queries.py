"""Shared requests for discovery queries with canonical scope and cursor bindings."""

from typing import Annotated, Literal, NotRequired
from uuid import UUID

from pydantic import Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.discovery.adapters import KnowledgeDiscoveryInput
from work_manager.application.discovery.navigation import (
    MAX_TRAVERSAL_DEPTH,
    HierarchyScope,
)
from work_manager.application.discovery.outputs import export_query_page
from work_manager.application.discovery.validation import (
    STRICT,
    PageSize,
    QueryExecutionInput,
    QuerySpecInput,
    VisibilityInput,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.outputs import export_historical_context
from work_manager.application.history.validation import (
    HistoricalAnchorInput,
    HistoryTarget,
)
from work_manager.application.knowledge.outputs import export_applicable_knowledge
from work_manager.application.outputs import page_document
from work_manager.application.validation import Identifier, Timestamp
from work_manager.interfaces.execution import AuthorizedApplication


@with_config(STRICT)
class _ScopedQuery(QueryExecutionInput):
    query: NotRequired[QuerySpecInput]
    max_depth: NotRequired[Annotated[int, Field(ge=0, le=MAX_TRAVERSAL_DEPTH)]]


@with_config(STRICT)
class HierarchyQuery(_ScopedQuery):
    kind: Literal["hierarchy"]
    root_id: NotRequired[Identifier]
    relation: NotRequired[HierarchyScope]


@with_config(STRICT)
class CollectionScopeQuery(_ScopedQuery):
    kind: Literal["collection"]
    collection_id: Identifier
    include_nested: NotRequired[bool]


ScopedQuery = Annotated[
    HierarchyQuery | CollectionScopeQuery, Field(discriminator="kind")
]


@with_config(STRICT)
class ChangedResourcesQuery(TypedDict):
    query: QuerySpecInput
    since: Timestamp
    until: NotRequired[Timestamp]
    page_size: NotRequired[PageSize]
    cursor: NotRequired[Annotated[str, Field(min_length=1, max_length=4096)]]


@with_config(STRICT)
class KnowledgeScopeQuery(TypedDict):
    target_id: Identifier
    scope: NotRequired[Literal["work_item", "project", "accepted_decisions"]]
    filters: NotRequired[KnowledgeDiscoveryInput]


@with_config(STRICT)
class HistoricalDiscoveryQuery(TypedDict):
    target: HistoryTarget
    anchor: HistoricalAnchorInput
    visibility: NotRequired[VisibilityInput]
    include_later: NotRequired[bool]


_KNOWLEDGE_PAGE = TypeAdapter(schema.ApplicableKnowledgePage)
_HISTORICAL_CONTEXT = TypeAdapter(schema.HistoricalContext)


def execute_scoped_query(
    op: AuthorizedApplication, scope: UUID, command: ScopedQuery, page_size: int
) -> schema.QueryPage:
    depth = command.get("max_depth", MAX_TRAVERSAL_DEPTH)
    if command["kind"] == "hierarchy":
        page = op.manager.query_work_hierarchy(
            scope,
            command.get("root_id"),
            command.get("query"),
            relation=command.get("relation", "descendants"),
            max_depth=depth,
            page_size=page_size,
            cursor=command.get("cursor"),
            as_of=command.get("as_of"),
            context=op.context,
        )
    else:
        page = op.manager.query_collection_work(
            scope,
            command["collection_id"],
            command.get("query"),
            include_nested=command.get("include_nested", False),
            max_depth=depth,
            page_size=page_size,
            cursor=command.get("cursor"),
            as_of=command.get("as_of"),
            context=op.context,
        )
    return export_query_page(page)


def execute_changed_resources_query(
    op: AuthorizedApplication,
    scope: UUID,
    command: ChangedResourcesQuery,
    page_size: int,
) -> schema.QueryPage:
    return export_query_page(
        op.manager.query_changed_resources(
            scope,
            command["query"],
            since=command["since"],
            until=command.get("until"),
            page_size=page_size,
            cursor=command.get("cursor"),
            context=op.context,
        )
    )


def execute_knowledge_scope_query(
    op: AuthorizedApplication, workspace: UUID, command: KnowledgeScopeQuery, limit: int
) -> schema.ApplicableKnowledgePage:
    filters: KnowledgeDiscoveryInput = {**command.get("filters", {}), "limit": limit}
    target = command["target_id"]
    scope = command.get("scope", "work_item")
    if scope == "accepted_decisions":
        page = op.manager.query_applicable_decisions(
            workspace, target, filters, accepted_only=True, context=op.context
        )
    else:
        query = (
            op.manager.query_project_knowledge
            if scope == "project"
            else op.manager.query_applicable_knowledge
        )
        page = query(workspace, target, filters, context=op.context)
    return _KNOWLEDGE_PAGE.validate_python(
        page_document(page, export_applicable_knowledge)
    )


def execute_historical_discovery_query(
    op: AuthorizedApplication,
    workspace: UUID,
    command: HistoricalDiscoveryQuery,
    limit: int,
    maximum_bytes: int,
) -> schema.HistoricalContext:
    result = export_historical_context(
        op.manager.query_historical_context(
            workspace,
            command["target"],
            {**command["anchor"], "limit": limit},
            visibility=command.get("visibility", "available"),
            include_later=command.get("include_later", False),
            context=op.context,
        )
    )
    if len(_HISTORICAL_CONTEXT.dump_json(result)) > maximum_bytes:
        raise WorkManagerError(
            ErrorCode.CONTEXT_BUDGET_EXCEEDED,
            "Historical context exceeds the configured byte budget",
            {"limit": maximum_bytes},
        )
    return result
