"""Typed bindings for planning operations on WorkManager."""

from work_manager.application.context import ServiceContext
from work_manager.application.planning.mutations import PlanningMutations
from work_manager.application.planning.queries import PlanningQueries
from work_manager.application.planning.views import PlanningViews
from work_manager.application.relationships.coordination import CoordinationOperations
from work_manager.delegation import Methods


def _views(ctx: ServiceContext) -> PlanningViews:
    return PlanningViews(ctx.storage)


views = Methods(_views)
get_child_progress_summary = views(PlanningViews.get_child_progress_summary)
get_descendant_progress_summary = views(PlanningViews.get_descendant_progress_summary)
get_project_progress_summary = views(PlanningViews.get_project_progress_summary)
get_weighted_progress_summary = views(PlanningViews.get_weighted_progress_summary)
get_workspace_planning_summary = views(PlanningViews.get_workspace_planning_summary)
get_project_planning_summary = views(PlanningViews.get_project_planning_summary)
get_collection_planning_summary = views(PlanningViews.get_collection_planning_summary)
get_dependency_planning_conflicts = views(
    PlanningViews.get_dependency_planning_conflicts
)
get_work_calendar = views(PlanningViews.get_work_calendar)
get_work_timeline = views(PlanningViews.get_work_timeline)
get_planning_context = views(PlanningViews.get_planning_context)
get_milestone_context = views(PlanningViews.get_milestone_context)


def _queries(ctx: ServiceContext) -> PlanningQueries:
    return PlanningQueries(ctx.storage, CoordinationOperations(ctx.storage))


queries = Methods(_queries)
list_effort_estimate_history = queries(PlanningQueries.list_effort_estimate_history)
get_initial_effort_estimate = queries(PlanningQueries.get_initial_effort_estimate)
list_actual_effort_history = queries(PlanningQueries.list_actual_effort_history)
list_work_progress_history = queries(PlanningQueries.list_work_progress_history)
get_work_temporal_state = queries(PlanningQueries.get_work_temporal_state)
list_work_by_priority = queries(PlanningQueries.list_work_by_priority)
get_prioritized_actionable_work = queries(
    PlanningQueries.get_prioritized_actionable_work
)
list_milestones = queries(PlanningQueries.list_milestones)
list_upcoming_milestones = queries(PlanningQueries.list_upcoming_milestones)
list_overdue_work = queries(PlanningQueries.list_overdue_work)
list_due_soon_work = queries(PlanningQueries.list_due_soon_work)
list_deferred_overdue_work = queries(PlanningQueries.list_deferred_overdue_work)
list_deferred_work_due_soon = queries(PlanningQueries.list_deferred_work_due_soon)
list_unplanned_work = queries(PlanningQueries.list_unplanned_work)
list_work_due_between = queries(PlanningQueries.list_work_due_between)
list_work_in_planning_horizon = queries(PlanningQueries.list_work_in_planning_horizon)
list_work_with_planning_conflicts = queries(
    PlanningQueries.list_work_with_planning_conflicts
)
list_deferral_planning_conflicts = queries(
    PlanningQueries.list_deferral_planning_conflicts
)


def _mutations(ctx: ServiceContext) -> PlanningMutations:
    return PlanningMutations(ctx.storage, ctx.max_batch_size)


mutations = Methods(_mutations)
create_milestone = mutations(PlanningMutations.create_milestone)
get_work_planning = mutations(PlanningMutations.get_work_planning)
get_work_effort_estimate = mutations(PlanningMutations.get_work_effort_estimate)
get_actual_effort = mutations(PlanningMutations.get_actual_effort)
get_work_progress = mutations(PlanningMutations.get_work_progress)
update_work_planning = mutations(PlanningMutations.update_work_planning)
clear_work_planning = mutations(PlanningMutations.clear_work_planning)
set_work_priority = mutations(PlanningMutations.set_work_priority)
clear_work_priority = mutations(PlanningMutations.clear_work_priority)
set_work_planning_window = mutations(PlanningMutations.set_work_planning_window)
clear_work_planning_window = mutations(PlanningMutations.clear_work_planning_window)
set_work_due_date = mutations(PlanningMutations.set_work_due_date)
clear_work_due_date = mutations(PlanningMutations.clear_work_due_date)
set_work_effort_estimate = mutations(PlanningMutations.set_work_effort_estimate)
clear_work_effort_estimate = mutations(PlanningMutations.clear_work_effort_estimate)
set_actual_effort = mutations(PlanningMutations.set_actual_effort)
correct_actual_effort = mutations(PlanningMutations.correct_actual_effort)
add_actual_effort = mutations(PlanningMutations.add_actual_effort)
report_work_progress = mutations(PlanningMutations.report_work_progress)
correct_work_progress = mutations(PlanningMutations.correct_work_progress)
clear_work_progress = mutations(PlanningMutations.clear_work_progress)
bulk_update_work_planning = mutations(PlanningMutations.bulk_update_work_planning)
bulk_set_work_priority = mutations(PlanningMutations.bulk_set_work_priority)
bulk_set_due_dates = mutations(PlanningMutations.bulk_set_due_dates)
bulk_set_effort_estimates = mutations(PlanningMutations.bulk_set_effort_estimates)
bulk_report_progress = mutations(PlanningMutations.bulk_report_progress)
