"""Typed bindings for history operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.history.context import HistoryContextOperations
from work_manager.application.history.impact import HistoryImpactOperations
from work_manager.application.history.restoration import HistoryRestoration
from work_manager.application.history.revisions import HistoryRevisions
from work_manager.application.history.summary import HistoryOperations
from work_manager.application.knowledge.decisions import DecisionOperations
from work_manager.application.knowledge.records import KnowledgeRecords
from work_manager.delegation import Methods


def _summary(ctx: ServiceContext) -> HistoryOperations:
    return HistoryOperations(ctx.storage)


summary = Methods(_summary)
check_history_integrity = summary(HistoryOperations.check_history_integrity)
get_history_storage_summary = summary(HistoryOperations.get_history_storage_summary)
get_workspace_history_summary = summary(HistoryOperations.get_workspace_history_summary)
get_project_history_summary = summary(HistoryOperations.get_project_history_summary)


def _impact(ctx: ServiceContext) -> HistoryImpactOperations:
    return HistoryImpactOperations(ctx.storage)


impact = Methods(_impact)
get_change_impact = impact(HistoryImpactOperations.get_change_impact)
preview_definition_change = impact(HistoryImpactOperations.preview_definition_change)
preview_resource_change = impact(HistoryImpactOperations.preview_resource_change)


def _context(ctx: ServiceContext) -> HistoryContextOperations:
    return HistoryContextOperations(
        ctx.storage,
        HistoryRevisions(ctx.storage),
        DecisionOperations(ctx.storage, KnowledgeRecords(ctx.storage)),
    )


context = Methods(_context)
get_resource_timeline = context(HistoryContextOperations.get_resource_timeline)
get_work_item_timeline = context(HistoryContextOperations.get_work_item_timeline)
get_project_timeline = context(HistoryContextOperations.get_project_timeline)
get_collection_timeline = context(HistoryContextOperations.get_collection_timeline)
get_actor_timeline = context(HistoryContextOperations.get_actor_timeline)
get_change_correlation_context = context(
    HistoryContextOperations.get_change_correlation_context
)
get_resource_provenance = context(HistoryContextOperations.get_resource_provenance)
get_work_trace = context(HistoryContextOperations.get_work_trace)
get_knowledge_trace = context(HistoryContextOperations.get_knowledge_trace)
get_outcome_trace = context(HistoryContextOperations.get_outcome_trace)
get_related_historical_records = context(
    HistoryContextOperations.get_related_historical_records
)
get_historical_resource_context = context(
    HistoryContextOperations.get_historical_resource_context
)
get_historical_work_context = context(
    HistoryContextOperations.get_historical_work_context
)
get_historical_decision_context = context(
    HistoryContextOperations.get_historical_decision_context
)
get_historical_outcome_context = context(
    HistoryContextOperations.get_historical_outcome_context
)


def _restoration(ctx: ServiceContext) -> HistoryRestoration:
    return HistoryRestoration(ctx.storage)


restoration = Methods(_restoration)
preview_revision_restoration = restoration(
    HistoryRestoration.preview_revision_restoration
)
restore_resource_revision = restoration(HistoryRestoration.restore_resource_revision)
restore_work_definition_revision = restoration(
    HistoryRestoration.restore_work_definition_revision
)
restore_knowledge_content_revision = restoration(
    HistoryRestoration.restore_knowledge_content_revision
)


def _revisions(ctx: ServiceContext) -> HistoryRevisions:
    return HistoryRevisions(ctx.storage)


revisions = Methods(_revisions)
get_revision = revisions(HistoryRevisions.get_revision)
list_resource_revisions = revisions(HistoryRevisions.list_resource_revisions)
get_resource_revision = revisions(HistoryRevisions.get_resource_revision)
get_latest_resource_revision = revisions(HistoryRevisions.get_latest_resource_revision)
get_previous_resource_revision = revisions(
    HistoryRevisions.get_previous_resource_revision
)
list_work_definition_revisions = revisions(
    HistoryRevisions.list_work_definition_revisions
)
list_knowledge_content_revisions = revisions(
    HistoryRevisions.list_knowledge_content_revisions
)
get_resource_at_version = revisions(HistoryRevisions.get_resource_at_version)
get_resource_at_revision = revisions(HistoryRevisions.get_resource_at_revision)
get_resource_as_of = revisions(HistoryRevisions.get_resource_as_of)
get_history_coverage = revisions(HistoryRevisions.get_history_coverage)
compare_resource_revisions = revisions(HistoryRevisions.compare_resource_revisions)
compare_work_definition_revisions = revisions(
    HistoryRevisions.compare_work_definition_revisions
)
compare_knowledge_content_revisions = revisions(
    HistoryRevisions.compare_knowledge_content_revisions
)
compare_revision_with_current = revisions(
    HistoryRevisions.compare_revision_with_current
)
list_workspace_activity = revisions(HistoryRevisions.list_workspace_activity)
list_resource_activity = revisions(HistoryRevisions.list_resource_activity)
list_actor_activity = revisions(HistoryRevisions.list_actor_activity)
list_recent_changes = revisions(HistoryRevisions.list_recent_changes)
list_definition_changes = revisions(HistoryRevisions.list_definition_changes)
list_knowledge_changes = revisions(HistoryRevisions.list_knowledge_changes)
list_revision_restorations = revisions(HistoryRevisions.list_revision_restorations)
list_historical_corrections = revisions(HistoryRevisions.list_historical_corrections)
get_correlated_activity = revisions(HistoryRevisions.get_correlated_activity)
list_operation_events = revisions(HistoryRevisions.list_operation_events)
