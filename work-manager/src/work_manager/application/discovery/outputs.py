from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.discovery.context_models import ContextPackage
from work_manager.application.discovery.navigation import RelationshipTraversalResult
from work_manager.application.validation import validate
from work_manager.core.discovery import (
    DiscoveryRecord,
    QueryAggregation,
    QueryCapabilities,
    QueryPage,
    SearchHit,
)
from work_manager.core.labels import (
    Label,
    LabelLink,
    label_document,
    label_link_document,
)
from work_manager.core.outcome_documents import structured_document

_LABEL = TypeAdapter(schema.Label)
_LINK = TypeAdapter(schema.LabelLink)
_QUERY = TypeAdapter(schema.QueryPage)
_SEARCH = TypeAdapter(schema.SearchPage)
_AGGREGATION = TypeAdapter(schema.QueryAggregation)
_CAPABILITIES = TypeAdapter(schema.QueryCapabilities)
_TRAVERSAL = TypeAdapter(schema.RelationshipTraversalResult)
_CONTEXT = TypeAdapter(schema.ContextPackage)


def export_label(value: Label) -> schema.Label:
    return validate(_LABEL, label_document(value))


def export_label_link(value: LabelLink) -> schema.LabelLink:
    return validate(_LINK, label_link_document(value))


def export_query_page(value: QueryPage[DiscoveryRecord]) -> schema.QueryPage:
    return validate(_QUERY, structured_document(value))


def export_search_page(value: QueryPage[SearchHit]) -> schema.SearchPage:
    return validate(_SEARCH, structured_document(value))


def export_query_aggregation(value: QueryAggregation) -> schema.QueryAggregation:
    return validate(_AGGREGATION, structured_document(value))


def export_query_capabilities(value: QueryCapabilities) -> schema.QueryCapabilities:
    return validate(_CAPABILITIES, structured_document(value))


def export_relationship_traversal(
    value: RelationshipTraversalResult,
) -> schema.RelationshipTraversalResult:
    return validate(_TRAVERSAL, structured_document(value))


def export_context_package(value: ContextPackage) -> schema.ContextPackage:
    return validate(_CONTEXT, structured_document(value))
