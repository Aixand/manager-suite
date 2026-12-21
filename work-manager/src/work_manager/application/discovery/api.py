"""Typed bindings for discovery operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.discovery.adapters import DiscoveryAdapters
from work_manager.application.discovery.context import ContextOperations
from work_manager.application.discovery.labels import LabelOperations
from work_manager.application.discovery.navigation import NavigationDiscovery
from work_manager.application.discovery.queries import DiscoveryQueries
from work_manager.application.discovery.saved_views import SavedViewOperations
from work_manager.application.discovery.search import SearchOperations
from work_manager.delegation import Methods


def _saved_views(ctx: ServiceContext) -> SavedViewOperations:
    return SavedViewOperations(ctx.storage)


saved_views = Methods(_saved_views)
validate_saved_view = saved_views(SavedViewOperations.validate_saved_view)
create_saved_view = saved_views(SavedViewOperations.create_saved_view)
get_saved_view = saved_views(SavedViewOperations.get_saved_view)
list_saved_views = saved_views(SavedViewOperations.list_saved_views)
update_saved_view = saved_views(SavedViewOperations.update_saved_view)
duplicate_saved_view = saved_views(SavedViewOperations.duplicate_saved_view)
archive_saved_view = saved_views(SavedViewOperations.archive_saved_view)
restore_saved_view = saved_views(SavedViewOperations.restore_saved_view)
execute_saved_view = saved_views(SavedViewOperations.execute_saved_view)
aggregate_saved_view = saved_views(SavedViewOperations.aggregate_saved_view)
get_saved_view_context = saved_views(SavedViewOperations.get_saved_view_context)


def _context(ctx: ServiceContext) -> ContextOperations:
    return ContextOperations(ctx.storage)


context = Methods(_context)
list_context_profiles = context(ContextOperations.list_context_profiles)
get_context_profile = context(ContextOperations.get_context_profile)
build_context = context(ContextOperations.build_context)
get_resource_context = context(ContextOperations.get_resource_context)
get_work_context = context(ContextOperations.get_work_context)
get_project_context = context(ContextOperations.get_project_context)


def _adapters(ctx: ServiceContext) -> DiscoveryAdapters:
    return DiscoveryAdapters(ctx.storage, DiscoveryQueries(ctx.storage))


adapters = Methods(_adapters)
get_dependency_context = adapters(DiscoveryAdapters.get_dependency_context)
query_applicable_knowledge = adapters(DiscoveryAdapters.query_applicable_knowledge)
query_applicable_decisions = adapters(DiscoveryAdapters.query_applicable_decisions)
query_work_findings = adapters(DiscoveryAdapters.query_work_findings)
query_project_knowledge = adapters(DiscoveryAdapters.query_project_knowledge)
get_knowledge_applicability_context = adapters(
    DiscoveryAdapters.get_knowledge_applicability_context
)
query_activity = adapters(DiscoveryAdapters.query_activity)
query_revisions = adapters(DiscoveryAdapters.query_revisions)
query_changed_resources = adapters(DiscoveryAdapters.query_changed_resources)
query_stale_outcomes = adapters(DiscoveryAdapters.query_stale_outcomes)
query_historical_context = adapters(DiscoveryAdapters.query_historical_context)


def _navigation(ctx: ServiceContext) -> NavigationDiscovery:
    return NavigationDiscovery(ctx.storage, DiscoveryQueries(ctx.storage))


navigation = Methods(_navigation)
query_work_hierarchy = navigation(NavigationDiscovery.query_work_hierarchy)
query_project_work = navigation(NavigationDiscovery.query_project_work)
query_collection_work = navigation(NavigationDiscovery.query_collection_work)
get_ancestor_context = navigation(NavigationDiscovery.get_ancestor_context)
get_descendant_context = navigation(NavigationDiscovery.get_descendant_context)
traverse_relationships = navigation(NavigationDiscovery.traverse_relationships)
query_related_resources = navigation(NavigationDiscovery.query_related_resources)
query_prerequisites = navigation(NavigationDiscovery.query_prerequisites)
query_dependents = navigation(NavigationDiscovery.query_dependents)
query_ready_work = navigation(NavigationDiscovery.query_ready_work)
query_blocked_work = navigation(NavigationDiscovery.query_blocked_work)


def _search(ctx: ServiceContext) -> SearchOperations:
    return SearchOperations(ctx.storage)


search = Methods(_search)
search_resources = search(SearchOperations.search_resources)
search_work_items = search(SearchOperations.search_work_items)
search_knowledge_records = search(SearchOperations.search_knowledge_records)
rebuild_search_index = search(SearchOperations.rebuild_search_index)
check_search_index_integrity = search(SearchOperations.check_search_index_integrity)


def _labels(ctx: ServiceContext) -> LabelOperations:
    return LabelOperations(ctx.storage)


labels = Methods(_labels)
create_label = labels(LabelOperations.create_label)
get_label = labels(LabelOperations.get_label)
list_labels = labels(LabelOperations.list_labels)
update_label = labels(LabelOperations.update_label)
archive_label = labels(LabelOperations.archive_label)
restore_label = labels(LabelOperations.restore_label)
attach_label = labels(LabelOperations.attach_label)
detach_label = labels(LabelOperations.detach_label)
list_resource_labels = labels(LabelOperations.list_resource_labels)
list_labeled_resources = labels(LabelOperations.list_labeled_resources)


def _queries(ctx: ServiceContext) -> DiscoveryQueries:
    return DiscoveryQueries(ctx.storage)


queries = Methods(_queries)
validate_query = queries(DiscoveryQueries.validate_query)
get_query_capabilities = queries(DiscoveryQueries.get_query_capabilities)
query_resources = queries(DiscoveryQueries.query_resources)
aggregate_resources = queries(DiscoveryQueries.aggregate_resources)
count_resources = queries(DiscoveryQueries.count_resources)
get_query_summary = queries(DiscoveryQueries.get_query_summary)
group_resources = queries(DiscoveryQueries.group_resources)
