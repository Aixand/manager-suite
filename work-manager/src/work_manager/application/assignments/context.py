from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.actors import require_participant
from work_manager.application.assignments.operations import (
    participants,
    require_assignment,
)
from work_manager.application.assignments.queries import (
    actor_workload,
    issue_query,
    page_query,
)
from work_manager.application.assignments.results import (
    ActorContext,
    ActorRetirementImpact,
    AssignmentContext,
    WorkAccountabilityContext,
)
from work_manager.application.assignments.validation import (
    AccountabilityContextQuery,
    AccountabilityIssueQuery,
    ActorActivityQueryInput,
)
from work_manager.application.common import (
    require_defaults,
    require_work_item,
    require_workspace,
)
from work_manager.application.organization.navigation import historical_view
from work_manager.application.organization.rules import visible_work_item
from work_manager.application.planning.time import with_evaluation
from work_manager.application.ports import ResponsibilityStore, Storage
from work_manager.application.queries import (
    AccountabilityQuery,
    AssignmentQuery,
    HierarchyPage,
    Page,
    PageQuery,
    WorkItemQuery,
)
from work_manager.application.validation import Identifier, Pagination, validate
from work_manager.core.accountability import (
    AccountabilityIssue,
    AccountableWork,
    AncestorResponsibility,
    Assignment,
    AssignmentRole,
    AssignmentState,
)
from work_manager.core.shared import ActivityEvent
from work_manager.core.work import WorkItem

_ID = TypeAdapter(Identifier)
_CONTEXT = TypeAdapter(AccountabilityContextQuery)
_ACTIVITY = TypeAdapter(ActorActivityQueryInput)


def _context_page(query: AccountabilityContextQuery) -> HierarchyPage:
    view = historical_view(
        query.get("include_archived", False), query.get("include_deleted", False)
    )
    return replace(view, limit=query.get("limit", 20), offset=query.get("offset", 0))


def _direct_accountability(
    repo: ResponsibilityStore,
    item: WorkItem,
    view: HierarchyPage,
    diagnostic: AccountabilityQuery,
) -> tuple[AccountableWork, Page[AccountabilityIssue]]:
    scope, identifier = item.workspace_id, item.id
    current = repo.list_assignments(
        scope,
        AssignmentQuery(work_item_id=identifier, limit=view.limit, offset=view.offset),
    )
    owner = repo.active_assignment(scope, identifier, AssignmentRole.OWNER, None)
    issues = repo.accountability_issues(
        scope,
        WorkItemQuery(
            archive_state=view.archive_state, deletion_state=view.deletion_state
        ),
        diagnostic,
        item_id=identifier,
    )
    return (
        AccountableWork(
            item,
            None if owner is None else participants(repo, scope, [owner])[0],
            participants(repo, scope, current.items),
            tuple(issues.items),
            bool(
                current.offset or current.has_more or issues.offset or issues.has_more
            ),
        ),
        issues,
    )


@dataclass(slots=True)
class AccountabilityContexts:
    _storage: Storage

    def get_actor_activity(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: ActorActivityQueryInput | None = None,
    ) -> Page[ActivityEvent]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        data = validate(_ACTIVITY, {} if query is None else query)
        page = PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0))
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_participant(repo, scope, identifier)
            return repo.actor_activity(
                scope,
                identifier,
                page,
                include_targeted=data.get("include_targeted", False),
            )

    def get_actor_context(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: Pagination | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> ActorContext:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        page = page_query(query, default_limit=20)
        work, evaluation = with_evaluation(
            WorkItemQuery(include_terminal=False, actor_id=identifier),
            as_of,
            due_soon_window,
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            actor = require_participant(repo, scope, identifier)
            return ActorContext(
                actor,
                repo.list_external_identities(scope, identifier, page),
                repo.list_assignments(
                    scope,
                    AssignmentQuery(
                        actor_id=identifier, limit=page.limit, offset=page.offset
                    ),
                ),
                actor_workload(repo, scope, identifier, work, evaluation),
                repo.actor_activity(scope, identifier, page, include_targeted=False),
                repo.accountability_issues(
                    scope, work, AccountabilityQuery(page=page, actor_id=identifier)
                ),
            )

    def get_actor_retirement_impact(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: Pagination | None = None,
    ) -> ActorRetirementImpact:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        page = page_query(query)
        outstanding = WorkItemQuery(
            actor_id=identifier,
            include_terminal=False,
            limit=page.limit,
            offset=page.offset,
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            actor = require_participant(repo, scope, identifier)
            defaults = require_defaults(repo, scope)
            projects, collections = repo.affected_resources(scope, outstanding, page)
            return ActorRetirementImpact(
                actor,
                repo.list_work_items(
                    scope, replace(outstanding, assignment_role=AssignmentRole.OWNER)
                ),
                repo.list_work_items(
                    scope, replace(outstanding, assignment_role=AssignmentRole.ASSIGNEE)
                ),
                repo.list_assignments(
                    scope,
                    AssignmentQuery(
                        actor_id=identifier,
                        excluded_roles=(AssignmentRole.OWNER, AssignmentRole.ASSIGNEE),
                        limit=page.limit,
                        offset=page.offset,
                    ),
                ),
                ("system_actor_id",) if defaults.system_actor_id == identifier else (),
                projects,
                collections,
            )

    def get_work_accountability(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: AccountabilityContextQuery | None = None,
        *,
        issues: AccountabilityIssueQuery | None = None,
    ) -> AccountableWork:
        return self._get_work_accountability(
            workspace_id, work_item_id, query, issues, full=False
        ).accountability

    def get_work_accountability_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: AccountabilityContextQuery | None = None,
        *,
        issues: AccountabilityIssueQuery | None = None,
    ) -> WorkAccountabilityContext:
        return self._get_work_accountability(
            workspace_id, work_item_id, query, issues, full=True
        )

    def _get_work_accountability(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: AccountabilityContextQuery | None,
        issues: AccountabilityIssueQuery | None,
        *,
        full: bool,
    ) -> WorkAccountabilityContext:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        data = validate(_CONTEXT, {} if query is None else query)
        view = _context_page(data)
        diagnostics = issue_query(issues)
        issue_limit = (
            view.limit
            if issues is None or "limit" not in issues
            else diagnostics.page.limit
        )
        issue_offset = (
            view.offset
            if issues is None or "offset" not in issues
            else diagnostics.page.offset
        )
        diagnostics = replace(
            diagnostics, page=PageQuery(limit=issue_limit, offset=issue_offset)
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, identifier, view)
            direct, issue_results = _direct_accountability(
                repo, item, view, diagnostics
            )
            assignment_results: Page[Assignment] = (
                repo.list_assignments(
                    scope,
                    AssignmentQuery(
                        work_item_id=identifier,
                        state=AssignmentState.ANY
                        if data.get("include_ended")
                        else AssignmentState.ACTIVE,
                        limit=view.limit,
                        offset=view.offset,
                    ),
                )
                if full
                else Page([], 0, view.limit, view.offset)
            )
            ancestor_results: Page[AncestorResponsibility] = Page([], 0, view.limit, 0)
            depth_truncated = False
            if full and data.get("include_ancestors", True):
                ancestor_results, depth_truncated = repo.ancestor_responsibilities(
                    scope, identifier, view, data.get("max_depth", 20)
                )
            return WorkAccountabilityContext(
                direct,
                assignment_results,
                ancestor_results,
                issue_results,
                depth_truncated,
            )

    def get_assignment_context(
        self, workspace_id: UUID, assignment_id: UUID, query: Pagination | None = None
    ) -> AssignmentContext:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, assignment_id)
        page = page_query(query, default_limit=20)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            assignment = require_assignment(repo, scope, identifier)
            return AssignmentContext(
                assignment,
                require_work_item(repo, scope, assignment.work_item_id),
                require_participant(repo, scope, assignment.actor_id),
                require_participant(repo, scope, assignment.created_by),
                require_participant(repo, scope, assignment.ended_by)
                if assignment.ended_by is not None
                else None,
                require_assignment(repo, scope, assignment.delegated_from_assignment_id)
                if assignment.delegated_from_assignment_id is not None
                else None,
                repo.assignment_activity(scope, identifier, page),
            )
