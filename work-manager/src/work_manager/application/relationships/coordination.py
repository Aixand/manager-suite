from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.queries import work_query
from work_manager.application.lifecycle.admin import require_lifecycle_config
from work_manager.application.organization.navigation import historical_view
from work_manager.application.organization.rules import visible_work_item
from work_manager.application.ports import (
    DependencyContextStore,
    DependencyStore,
    Storage,
)
from work_manager.application.queries import (
    CoordinationContext,
    Page,
    PageQuery,
    RelationshipQuery,
    Visibility,
    WorkBlockerQuery,
)
from work_manager.application.relationships.validation import (
    ActionableProfile,
    CoordinationQueryInput,
)
from work_manager.application.validation import (
    Identifier,
    Pagination,
    WorkItemQueryInput,
    validate,
)
from work_manager.application.work.mutations import category
from work_manager.core.coordination import (
    BlockerInfo,
    BlockerKind,
    BlockerReason,
    BlockerSummary,
    DependencyCounts,
    DependencyInfo,
    DependencyReadiness,
    DependencySummary,
)
from work_manager.core.intake import RelationshipState
from work_manager.core.work import Disposition, Maturity, StatusCategory, WorkItem

_ID = TypeAdapter(Identifier)
_PAGING = TypeAdapter(Pagination)
_CONTEXT = TypeAdapter(CoordinationQueryInput)
_PROFILE = TypeAdapter(ActionableProfile)


def dependency_blocker(dependency: DependencyInfo) -> BlockerInfo:
    issue = dependency.reason_code
    if issue is None:
        raise ValueError("Expected an unsatisfied dependency")
    return BlockerInfo(
        kind=BlockerKind.PREREQUISITE,
        reason_code=issue,
        relationship_id=dependency.relationship.id,
        prerequisite_id=dependency.prerequisite_id,
        description=dependency.relationship.description
        or dependency.relationship.reason,
    )


def _blocker_page(
    repo: DependencyContextStore,
    scope: UUID,
    item_id: UUID,
    page: PageQuery,
    counts: DependencyCounts,
    *,
    available_only: bool = False,
) -> Page[BlockerInfo]:
    blockers: list[BlockerInfo] = []
    if page.offset < counts.unsatisfied_count:
        dependencies = repo.list_dependency_details(
            scope, item_id, page, unsatisfied_only=True, available_only=available_only
        )
        blockers.extend(
            dependency_blocker(dependency) for dependency in dependencies.items
        )
    remaining = page.limit - len(blockers)
    if remaining > 0 and counts.explicit_blocker_count:
        explicit = repo.list_work_blockers(
            scope,
            WorkBlockerQuery(
                work_item_id=item_id,
                offset=max(page.offset - counts.unsatisfied_count, 0),
                limit=remaining,
            ),
        )
        blockers.extend(
            BlockerInfo(
                kind=BlockerKind.EXPLICIT,
                reason_code=BlockerReason.EXPLICIT_BLOCKER,
                explicit_blocker_id=blocker.id,
                description=blocker.description or blocker.title.value,
            )
            for blocker in explicit.items
        )
    return Page(blockers, counts.total_blockers, page.limit, page.offset)


def _readiness(
    item_id: UUID,
    counts: DependencyCounts,
    blockers: Page[BlockerInfo],
) -> DependencyReadiness:
    return DependencyReadiness(
        counts.prerequisite_count,
        counts.unsatisfied_count,
        counts.explicit_blocker_count,
        item_id,
        tuple(blockers.items),
    )


def dependency_readiness(
    repo: DependencyContextStore,
    scope: UUID,
    item_id: UUID,
    page: PageQuery,
    *,
    available_only: bool = False,
) -> DependencyReadiness:
    counts = repo.dependency_counts(scope, item_id, available_only=available_only)
    return _readiness(
        item_id,
        counts,
        _blocker_page(
            repo, scope, item_id, page, counts, available_only=available_only
        ),
    )


def _with_prerequisite_readiness(
    repo: DependencyStore,
    scope: UUID,
    page: Page[DependencyInfo],
    *,
    available_only: bool = False,
) -> Page[DependencyInfo]:
    ready = repo.dependency_readiness_for_items(
        scope,
        tuple(
            dict.fromkeys(
                value.prerequisite_id for value in page.items if value.satisfied
            )
        ),
        available_only=available_only,
    )
    return replace(
        page,
        items=[
            replace(value, prerequisite_ready=ready.get(value.prerequisite_id))
            for value in page.items
        ],
    )


def _paging(query: Pagination | None) -> PageQuery:
    data = validate(_PAGING, {} if query is None else query)
    return PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0))


@dataclass(slots=True)
class CoordinationOperations:
    _storage: Storage

    def list_prerequisites(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
        *,
        available_only: bool = False,
    ) -> Page[DependencyInfo]:
        return self._list_dependency_info(
            workspace_id,
            work_item_id,
            query,
            incoming=False,
            available_only=available_only,
        )

    def list_dependents(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
        *,
        available_only: bool = False,
    ) -> Page[DependencyInfo]:
        return self._list_dependency_info(
            workspace_id,
            work_item_id,
            query,
            incoming=True,
            available_only=available_only,
        )

    list_direct_prerequisites = list_prerequisites
    list_direct_dependents = list_dependents

    def _list_dependency_info(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None,
        *,
        incoming: bool,
        available_only: bool,
    ) -> Page[DependencyInfo]:
        scope, item_id = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = _paging(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, item_id)
            result = repo.list_dependency_details(
                scope, item_id, page, incoming=incoming, available_only=available_only
            )
            return (
                result
                if incoming
                else _with_prerequisite_readiness(
                    repo, scope, result, available_only=available_only
                )
            )

    def get_dependency_readiness(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
        *,
        available_only: bool = False,
    ) -> DependencyReadiness:
        scope, item_id = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = _paging(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, item_id)
            return dependency_readiness(
                repo, scope, item_id, page, available_only=available_only
            )

    def list_blockers(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
        *,
        available_only: bool = False,
    ) -> Page[BlockerInfo]:
        scope, item_id = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = _paging(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, item_id)
            return _blocker_page(
                repo,
                scope,
                item_id,
                page,
                repo.dependency_counts(scope, item_id, available_only=available_only),
                available_only=available_only,
            )

    def get_blocker_summary(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> BlockerSummary:
        scope, item_id = validate(_ID, workspace_id), validate(_ID, work_item_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, item_id)
            counts = repo.dependency_counts(scope, item_id)
            reasons = repo.prerequisite_issue_counts(scope, item_id)
            if counts.explicit_blocker_count:
                reasons[BlockerReason.EXPLICIT_BLOCKER] = counts.explicit_blocker_count
            return BlockerSummary(
                counts.prerequisite_count,
                counts.unsatisfied_count,
                counts.explicit_blocker_count,
                reasons,
            )

    def get_dependency_summary(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> DependencySummary:
        scope, page = validate(_ID, workspace_id), work_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.dependency_summary(scope, page)

    def list_ready_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_by_readiness(workspace_id, query, ready=True)

    def list_blocked_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_by_readiness(workspace_id, query, ready=False)

    def _list_by_readiness(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None,
        *,
        ready: bool,
    ) -> Page[WorkItem]:
        scope, page = validate(_ID, workspace_id), work_query(query)
        if page.dependency_ready not in {
            None,
            ready,
        } or page.dependency_blocked not in {None, not ready}:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "The query has a conflicting readiness filter",
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_work_items(scope, replace(page, dependency_ready=ready))

    def list_actionable_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        profile: ActionableProfile = "default",
    ) -> Page[WorkItem]:
        scope, page = validate(_ID, workspace_id), work_query(query)
        external = validate(_PROFILE, profile) == "external_consumer"
        if (
            page.archive_state is not Visibility.ACTIVE
            or page.deletion_state is not Visibility.ACTIVE
            or page.dependency_ready is False
            or page.dependency_blocked is True
            or page.terminal is True
            or page.duplicate_state is RelationshipState.ONLY
            or page.supersession_state is RelationshipState.ONLY
            or (
                page.lifecycle_category is not None and page.lifecycle_category.terminal
            )
            or page.disposition is Disposition.DEFERRED
            or (
                external
                and (
                    page.lifecycle_category not in {None, StatusCategory.PENDING}
                    or page.disposition not in {None, Disposition.SELECTED}
                    or page.maturity not in {None, Maturity.PREPARED}
                )
            )
        ):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "A work-item filter conflicts with the actionable profile",
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            pause = require_lifecycle_config(repo, scope).defaults.pause_status_id
            return repo.list_work_items(
                scope,
                replace(
                    page,
                    dependency_ready=None,
                    dependency_blocked=None,
                    actionable=True,
                    include_terminal=False,
                    excluded_status_id=pause,
                    duplicate_state=RelationshipState.EXCLUDE,
                    supersession_state=RelationshipState.EXCLUDE,
                    excluded_disposition=Disposition.DEFERRED,
                    lifecycle_category=StatusCategory.PENDING
                    if external
                    else page.lifecycle_category,
                    disposition=Disposition.SELECTED if external else page.disposition,
                    maturity=Maturity.PREPARED if external else page.maturity,
                ),
            )

    def get_coordination_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: CoordinationQueryInput | None = None,
    ) -> CoordinationContext:
        scope, item_id = validate(_ID, workspace_id), validate(_ID, work_item_id)
        data = validate(_CONTEXT, {} if query is None else query)
        page = PageQuery(limit=data.get("limit", 25), offset=data.get("offset", 0))
        view = historical_view(
            data.get("include_archived", False), data.get("include_deleted", False)
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, item_id, view)
            counts = repo.dependency_counts(scope, item_id)
            blockers = _blocker_page(repo, scope, item_id, page, counts)
            prerequisites = repo.list_dependency_details(scope, item_id, page)
            dependencies = _with_prerequisite_readiness(repo, scope, prerequisites)
            return CoordinationContext(
                work_item=item,
                relationships=repo.list_relationships(
                    scope,
                    RelationshipQuery(
                        work_item_id=item_id,
                        work_pair_only=True,
                        limit=page.limit,
                        offset=page.offset,
                    ),
                ),
                prerequisites=dependencies,
                dependents=repo.list_dependency_details(
                    scope, item_id, page, incoming=True
                ),
                blockers=blockers,
                readiness=_readiness(item_id, counts, blockers),
                lifecycle_category=category(repo, item),
            )
