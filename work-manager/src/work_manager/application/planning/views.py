from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter

from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.queries import work_query
from work_manager.application.organization.navigation import historical_view
from work_manager.application.organization.rules import (
    require_collection,
    visible_work_item,
)
from work_manager.application.planning.queries import temporal_state
from work_manager.application.planning.time import (
    date_bounds,
    evaluate_at,
    invalid_range,
    timezone_for,
    with_evaluation,
)
from work_manager.application.planning.validation import (
    CalendarQuery,
    HierarchyAggregation,
    PlanningContextQuery,
    PlanningDate,
)
from work_manager.application.ports import Storage, WorkRepository
from work_manager.application.queries import (
    HierarchyPage,
    LeafKind,
    Page,
    PageQuery,
    PlanningConflictPage,
    PlanningContext,
    TemporalEvaluation,
    Visibility,
    WorkItemQuery,
)
from work_manager.application.relationships.coordination import dependency_readiness
from work_manager.application.relationships.dependency_graph import (
    graph_limits,
    graph_nodes,
)
from work_manager.application.relationships.rules import validated_edges
from work_manager.application.relationships.validation import DependencyGraphQueryInput
from work_manager.application.validation import (
    Identifier,
    Pagination,
    WorkItemQueryInput,
    validate,
)
from work_manager.application.work.mutations import category
from work_manager.core.dependency_graph import bounded_graph
from work_manager.core.planning import (
    ACTUAL_CALENDAR_EVENTS,
    AggregationScope,
    CalendarEntry,
    CalendarEventKind,
    ProgressSummary,
    TimelineEntry,
    WeightedProgressSummary,
)
from work_manager.core.planning_metrics import PlanningSummary, summarize_planning
from work_manager.core.relationships import RelationshipDirection, RelationshipKind

_ID = TypeAdapter(Identifier)
_FLAG = TypeAdapter(bool)
_PAGE = TypeAdapter(Pagination)
_SCOPE = TypeAdapter(HierarchyAggregation)
_CONTEXT = TypeAdapter(PlanningContextQuery)
_CALENDAR = TypeAdapter(CalendarQuery)
_GRAPH = TypeAdapter(DependencyGraphQueryInput)
_MILESTONE_HORIZON = timedelta(days=30)


def _hierarchy_scope(
    query: WorkItemQuery,
    item_id: UUID,
    scope: AggregationScope,
) -> WorkItemQuery:
    if scope is AggregationScope.DIRECT_CHILDREN:
        if query.root_only or (query.parent_filtered and query.parent_id != item_id):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "The query conflicts with the direct-child scope",
            )
        return replace(query, parent_id=item_id, parent_filtered=True)
    if query.ancestor_id not in {None, item_id}:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "The query conflicts with the descendant scope"
        )
    if scope is AggregationScope.LEAF_DESCENDANTS:
        if query.leaf_kind is LeafKind.VISIBLE:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "This scope uses structural leaves"
            )
        return replace(query, ancestor_id=item_id, leaf_kind=LeafKind.STRUCTURAL)
    return replace(query, ancestor_id=item_id)


def _summarize(
    repo: WorkRepository,
    workspace_id: UUID,
    query: WorkItemQuery,
    scope: AggregationScope,
    evaluation: TemporalEvaluation,
    *,
    include_cancelled: bool,
) -> PlanningSummary:
    universe = replace(
        query,
        archive_state=Visibility.ANY,
        deletion_state=Visibility.ANY,
        leaf_visibility=HierarchyPage(
            archive_state=query.archive_state,
            deletion_state=query.deletion_state,
        )
        if query.leaf_kind is LeafKind.VISIBLE
        else None,
    )
    possible = repo.count_work_items(workspace_id, universe)
    milestone_until = evaluate_at(evaluation.as_of, _MILESTONE_HORIZON).due_soon_until
    return summarize_planning(
        repo.planning_samples(workspace_id, query),
        scope,
        candidate_count=possible,
        include_cancelled=include_cancelled,
        as_of=evaluation.as_of,
        due_soon_until=evaluation.due_soon_until,
        milestones_until=milestone_until,
    )


def _calendar_bounds(
    start: PlanningDate | None,
    end: PlanningDate | None,
    zone: ZoneInfo | None,
) -> tuple[datetime, datetime] | None:
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise invalid_range()
    return date_bounds(start, end, zone)


def _calendar_params(
    query: WorkItemQueryInput | None,
    events: CalendarQuery | None,
) -> tuple[WorkItemQuery, PageQuery, tuple[CalendarEventKind, ...], bool]:
    page = work_query(query)
    options = validate(_CALENDAR, {} if events is None else events)
    explicit = options.get("event_kinds")
    if explicit is not None:
        kinds = tuple(dict.fromkeys(CalendarEventKind(kind) for kind in explicit))
    else:
        kinds = tuple(
            kind
            for kind in CalendarEventKind
            if options.get("include_actual", False)
            or kind not in ACTUAL_CALENDAR_EVENTS
        )
    return (
        page,
        PageQuery(
            limit=options.get("limit", page.limit),
            offset=options.get("offset", page.offset),
        ),
        kinds,
        explicit is None,
    )


@dataclass(slots=True)
class PlanningViews:
    _storage: Storage

    def get_child_progress_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        include_cancelled: bool = False,
    ) -> ProgressSummary:
        return self.get_project_planning_summary(
            workspace_id,
            work_item_id,
            query,
            scope="direct_children",
            include_cancelled=include_cancelled,
        ).progress

    def get_descendant_progress_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        include_cancelled: bool = False,
    ) -> ProgressSummary:
        return self.get_project_planning_summary(
            workspace_id,
            work_item_id,
            query,
            scope="descendants",
            include_cancelled=include_cancelled,
        ).progress

    def get_project_progress_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        scope: HierarchyAggregation = "leaf_descendants",
        include_cancelled: bool = False,
    ) -> ProgressSummary:
        return self.get_project_planning_summary(
            workspace_id,
            work_item_id,
            query,
            scope=scope,
            include_cancelled=include_cancelled,
        ).progress

    def get_weighted_progress_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        scope: HierarchyAggregation = "leaf_descendants",
        query: WorkItemQueryInput | None = None,
        *,
        include_cancelled: bool = False,
    ) -> WeightedProgressSummary:
        return self.get_project_planning_summary(
            workspace_id,
            work_item_id,
            query,
            scope=scope,
            include_cancelled=include_cancelled,
        ).weighted_progress

    def get_workspace_planning_summary(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
        include_cancelled: bool = False,
    ) -> PlanningSummary:
        workspace = validate(_ID, workspace_id)
        page, evaluation = with_evaluation(work_query(query), as_of, due_soon_window)
        included = validate(_FLAG, include_cancelled)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace)
            return _summarize(
                repo,
                workspace,
                page,
                AggregationScope.WORKSPACE,
                evaluation,
                include_cancelled=included,
            )

    def get_project_planning_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        scope: HierarchyAggregation = "leaf_descendants",
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
        include_cancelled: bool = False,
    ) -> PlanningSummary:
        workspace, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        aggregate = AggregationScope(validate(_SCOPE, scope))
        page, evaluation = with_evaluation(
            _hierarchy_scope(work_query(query), identifier, aggregate),
            as_of,
            due_soon_window,
        )
        included = validate(_FLAG, include_cancelled)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace)
            require_work_item(repo, workspace, identifier)
            return _summarize(
                repo, workspace, page, aggregate, evaluation, include_cancelled=included
            )

    def get_collection_planning_summary(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
        include_cancelled: bool = False,
    ) -> PlanningSummary:
        workspace, identifier = (
            validate(_ID, workspace_id),
            validate(_ID, collection_id),
        )
        page = work_query(query)
        if page.collection_id not in {None, identifier}:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "The query refers to a different collection"
            )
        page, evaluation = with_evaluation(
            replace(page, collection_id=identifier), as_of, due_soon_window
        )
        included = validate(_FLAG, include_cancelled)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace)
            require_collection(repo, workspace, identifier)
            return _summarize(
                repo,
                workspace,
                page,
                AggregationScope.COLLECTION_MEMBERS,
                evaluation,
                include_cancelled=included,
            )

    def get_dependency_planning_conflicts(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
        *,
        transitive: bool = False,
        graph: DependencyGraphQueryInput | None = None,
    ) -> PlanningConflictPage:
        workspace, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        data = validate(_PAGE, {} if query is None else query)
        page = PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0))
        recursive = validate(_FLAG, transitive)
        limits = validate(_GRAPH, {} if graph is None else graph)
        if limits.get("direction", "outgoing") != "outgoing" or (
            limits and not recursive
        ):
            raise WorkManagerError(
                ErrorCode.INVALID_GRAPH_QUERY,
                "Planning conflict traversal follows prerequisites",
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace)
            require_work_item(repo, workspace, identifier)
            edge_ids, truncated = None, False
            if recursive:
                edges = validated_edges(repo, workspace, RelationshipKind.DEPENDS_ON)
                selection = bounded_graph(
                    edges,
                    identifier,
                    RelationshipDirection.OUTGOING,
                    graph_limits(limits),
                )
                graph_nodes(repo, workspace, selection)
                edge_ids = tuple(edge.id for edge in selection.edges)
                truncated = selection.truncated
            findings = repo.planning_conflicts(
                workspace, identifier, page, edge_ids=edge_ids
            )
            return PlanningConflictPage(
                findings.items,
                findings.total,
                findings.limit,
                findings.offset,
                truncated,
            )

    def get_work_calendar(
        self,
        workspace_id: UUID,
        start: PlanningDate | None = None,
        end: PlanningDate | None = None,
        query: WorkItemQueryInput | None = None,
        *,
        timezone: str | None = None,
        events: CalendarQuery | None = None,
    ) -> Page[CalendarEntry]:
        workspace = validate(_ID, workspace_id)
        zone = timezone_for(timezone) if timezone is not None else None
        bounds = _calendar_bounds(start, end, zone)
        filters, page, kinds, _ = _calendar_params(query, events)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace)
            return repo.calendar_entries(
                workspace, filters, page, kinds, bounds, zone or ZoneInfo("UTC")
            )

    def get_work_timeline(
        self,
        workspace_id: UUID,
        start: PlanningDate | None = None,
        end: PlanningDate | None = None,
        query: WorkItemQueryInput | None = None,
        *,
        timezone: str | None = None,
        events: CalendarQuery | None = None,
    ) -> Page[TimelineEntry]:
        workspace = validate(_ID, workspace_id)
        zone = timezone_for(timezone) if timezone is not None else None
        bounds = _calendar_bounds(start, end, zone)
        filters, page, kinds, implicit = _calendar_params(query, events)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace)
            return repo.timeline_entries(
                workspace,
                filters,
                page,
                kinds,
                bounds,
                zone or ZoneInfo("UTC"),
                include_undated=implicit and bounds is None,
            )

    def get_planning_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: PlanningContextQuery | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> PlanningContext:
        return self._planning_context(
            workspace_id, work_item_id, query, as_of, due_soon_window, milestone=False
        )

    def get_milestone_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: PlanningContextQuery | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> PlanningContext:
        return self._planning_context(
            workspace_id, work_item_id, query, as_of, due_soon_window, milestone=True
        )

    def _planning_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: PlanningContextQuery | None,
        as_of: datetime | None,
        due_soon_window: timedelta | None,
        *,
        milestone: bool,
    ) -> PlanningContext:
        workspace, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        data = validate(_CONTEXT, {} if query is None else query)
        view = historical_view(
            data.get("include_archived", False), data.get("include_deleted", False)
        )
        page = PageQuery(limit=data.get("limit", 25), offset=data.get("offset", 0))
        aggregate = AggregationScope(data.get("aggregation_scope", "leaf_descendants"))
        max_depth = data.get("max_depth", 20)
        include_cancelled = data.get("include_cancelled", False)
        visibility = WorkItemQuery(
            archive_state=view.archive_state, deletion_state=view.deletion_state
        )
        filters, evaluation = with_evaluation(
            _hierarchy_scope(
                replace(visibility, max_depth=max_depth), identifier, aggregate
            ),
            as_of,
            due_soon_window,
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace)
            item = visible_work_item(repo, workspace, identifier, view)
            if milestone:
                work_type = repo.get_work_type(workspace, item.type_id)
                if work_type is None or work_type.key != "milestone":
                    raise WorkManagerError(
                        ErrorCode.RESOURCE_NOT_FOUND,
                        "Milestone was not found in this workspace",
                    )
            summary = _summarize(
                repo,
                workspace,
                filters,
                aggregate,
                evaluation,
                include_cancelled=include_cancelled,
            )
            beyond_depth = aggregate is not AggregationScope.DIRECT_CHILDREN and bool(
                repo.count_work_items(
                    workspace,
                    replace(
                        visibility,
                        ancestor_id=identifier,
                        min_depth=max_depth + 1,
                        max_depth=max_depth + 1,
                    ),
                )
            )
            return PlanningContext(
                work_item=item,
                temporal_state=temporal_state(
                    repo, item, category(repo, item), evaluation
                ),
                dependency_readiness=dependency_readiness(
                    repo,
                    workspace,
                    identifier,
                    page,
                    available_only=not repo.allows_history,
                ),
                planning_conflicts=repo.planning_conflicts(
                    workspace, identifier, page, include_local=True
                ),
                descendant_progress=summary.progress,
                weighted_progress=summary.weighted_progress,
                effort_summary=summary.effort,
                descendants_truncated=beyond_depth,
            )
