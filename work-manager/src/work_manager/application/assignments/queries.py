from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.actors import require_participant
from work_manager.application.assignments.results import (
    ActorWorkMatch,
    WorkloadScope,
    WorkloadSummary,
)
from work_manager.application.assignments.validation import AccountabilityIssueQuery
from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.queries import work_query
from work_manager.application.lifecycle.admin import require_lifecycle_config
from work_manager.application.organization.rules import require_collection
from work_manager.application.planning.time import with_evaluation
from work_manager.application.ports import Storage, WorkRepository
from work_manager.application.queries import (
    AccountabilityQuery,
    AssignmentQuery,
    Page,
    PageQuery,
    TemporalEvaluation,
    WorkItemQuery,
)
from work_manager.application.validation import (
    Identifier,
    Pagination,
    WorkItemQueryInput,
    validate,
)
from work_manager.core.accountability import (
    AccountabilityIssue,
    AccountabilityIssueKind,
    AssignmentRole,
    AssignmentState,
)
from work_manager.core.work import WorkItem
from work_manager.core.workload import ActorWorkload, WorkloadTotals, summarize_workload

_ID = TypeAdapter(Identifier)
_PAGE = TypeAdapter(Pagination)
_ISSUES = TypeAdapter(AccountabilityIssueQuery)


def page_query(data: Pagination | None, *, default_limit: int = 50) -> PageQuery:
    value = validate(_PAGE, {} if data is None else data)
    return PageQuery(
        limit=value.get("limit", default_limit), offset=value.get("offset", 0)
    )


def outstanding_query(query: WorkItemQueryInput | None) -> WorkItemQuery:
    result = work_query(query)
    if query is None or "include_terminal" not in query:
        explicit_terminal = result.terminal is True or (
            result.lifecycle_category is not None and result.lifecycle_category.terminal
        )
        result = replace(result, include_terminal=explicit_terminal)
    return result


def issue_query(query: AccountabilityIssueQuery | None) -> AccountabilityQuery:
    data = validate(_ISSUES, {} if query is None else query)
    kinds = tuple(AccountabilityIssueKind(value) for value in data.get("kinds", []))
    roles = {AssignmentRole(value) for value in data.get("require_roles", [])}
    for kind, role in (
        (AccountabilityIssueKind.NO_REVIEWER, AssignmentRole.REVIEWER),
        (AccountabilityIssueKind.NO_APPROVER, AssignmentRole.APPROVER),
    ):
        if kind in kinds:
            roles.add(role)
    return AccountabilityQuery(
        page=PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0)),
        kinds=kinds,
        required_roles=tuple(sorted(roles)),
    )


def _for_actor(
    query: WorkItemQuery, actor_id: UUID, role: AssignmentRole | None = None
) -> WorkItemQuery:
    if query.actor_id not in (None, actor_id) or (
        role is not None and query.assignment_role not in (None, role)
    ):
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "The query refers to a different actor or role"
        )
    return replace(
        query,
        actor_id=actor_id,
        assignment_role=role or query.assignment_role,
        assignment_state=query.assignment_state or AssignmentState.ACTIVE,
    )


def _workload(
    repo: WorkRepository,
    scope: UUID,
    query: WorkItemQuery,
    evaluation: TemporalEvaluation,
) -> tuple[WorkloadTotals, list[ActorWorkload]]:
    pause = require_lifecycle_config(repo, scope).defaults.pause_status_id
    rows = repo.workload_rows(scope, query, evaluation, pause)
    return summarize_workload(
        rows, evaluation.as_of, evaluation.due_soon_until, focus_actor=query.actor_id
    )


def actor_workload(
    repo: WorkRepository,
    scope: UUID,
    actor_id: UUID,
    query: WorkItemQuery,
    evaluation: TemporalEvaluation,
) -> ActorWorkload:
    _, actors = _workload(repo, scope, _for_actor(query, actor_id), evaluation)
    return actors[0]


@dataclass(slots=True)
class AccountabilityQueries:
    _storage: Storage

    def _accountable_work_items(
        self,
        workspace_id: UUID,
        query: WorkItemQuery,
    ) -> Page[WorkItem]:
        scope = validate(_ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if query.actor_id is not None:
                require_participant(repo, scope, query.actor_id)
            return repo.list_work_items(scope, query)

    def _actor_work(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None,
        role: AssignmentRole | None = None,
    ) -> Page[WorkItem]:
        actor = validate(_ID, actor_id)
        return self._accountable_work_items(
            workspace_id, _for_actor(outstanding_query(query), actor, role)
        )

    def list_actor_work(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._actor_work(workspace_id, actor_id, query)

    def list_actor_work_details(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        assignment_page: Pagination | None = None,
    ) -> Page[ActorWorkMatch]:
        scope, actor = validate(_ID, workspace_id), validate(_ID, actor_id)
        work = _for_actor(outstanding_query(query), actor)
        nested = page_query(assignment_page, default_limit=20)
        period_query = AssignmentQuery(
            limit=nested.limit,
            offset=nested.offset,
            actor_id=actor,
            actor_kind=work.actor_kind,
            role=work.assignment_role,
            state=work.assignment_state or AssignmentState.ACTIVE,
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_participant(repo, scope, actor)
            items = repo.list_work_items(scope, work)
            return Page(
                [
                    ActorWorkMatch(
                        item,
                        repo.list_assignments(
                            scope, replace(period_query, work_item_id=item.id)
                        ),
                    )
                    for item in items.items
                ],
                items.total,
                items.limit,
                items.offset,
            )

    def list_actor_owned_work(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._actor_work(workspace_id, actor_id, query, AssignmentRole.OWNER)

    def list_actor_assigned_work(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._actor_work(workspace_id, actor_id, query, AssignmentRole.ASSIGNEE)

    def list_actor_review_work(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._actor_work(workspace_id, actor_id, query, AssignmentRole.REVIEWER)

    def list_actor_approval_work(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._actor_work(workspace_id, actor_id, query, AssignmentRole.APPROVER)

    def list_actor_watched_work(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._actor_work(workspace_id, actor_id, query, AssignmentRole.WATCHER)

    def list_unassigned_work(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        work = outstanding_query(query)
        if work.has_assignee is True:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Unassigned work cannot require an assignee"
            )
        return self._accountable_work_items(
            workspace_id, replace(work, has_assignee=False)
        )

    def list_unowned_work(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        work = outstanding_query(query)
        if work.has_owner is True:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Unowned work cannot require an owner"
            )
        return self._accountable_work_items(
            workspace_id, replace(work, has_owner=False)
        )

    def get_actor_workload(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> ActorWorkload:
        scope, actor = validate(_ID, workspace_id), validate(_ID, actor_id)
        work, evaluation = with_evaluation(
            outstanding_query(query), as_of, due_soon_window
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_participant(repo, scope, actor)
            return actor_workload(repo, scope, actor, work, evaluation)

    def get_workspace_workload_summary(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> WorkloadSummary:
        scope = validate(_ID, workspace_id)
        work, evaluation = with_evaluation(
            outstanding_query(query), as_of, due_soon_window
        )
        return self._workload_summary(
            scope, WorkloadScope.WORKSPACE, scope, work, evaluation
        )

    def get_project_workload_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> WorkloadSummary:
        scope, project = validate(_ID, workspace_id), validate(_ID, work_item_id)
        work, evaluation = with_evaluation(
            outstanding_query(query), as_of, due_soon_window
        )
        if work.ancestor_id not in (None, project):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "The query refers to a different project"
            )
        return self._workload_summary(
            scope,
            WorkloadScope.PROJECT,
            project,
            replace(work, ancestor_id=project, min_depth=0),
            evaluation,
        )

    def get_collection_workload_summary(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
        due_soon_window: timedelta | None = None,
    ) -> WorkloadSummary:
        scope, collection = validate(_ID, workspace_id), validate(_ID, collection_id)
        work, evaluation = with_evaluation(
            outstanding_query(query), as_of, due_soon_window
        )
        if work.collection_id not in (None, collection):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "The query refers to a different collection"
            )
        return self._workload_summary(
            scope,
            WorkloadScope.COLLECTION,
            collection,
            replace(work, collection_id=collection),
            evaluation,
        )

    def _workload_summary(
        self,
        scope: UUID,
        kind: WorkloadScope,
        identifier: UUID,
        work: WorkItemQuery,
        evaluation: TemporalEvaluation,
    ) -> WorkloadSummary:
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if kind is WorkloadScope.PROJECT:
                require_work_item(repo, scope, identifier)
            elif kind is WorkloadScope.COLLECTION:
                require_collection(repo, scope, identifier)
            if work.actor_id is not None:
                require_participant(repo, scope, work.actor_id)
            totals, actors = _workload(repo, scope, work, evaluation)
            start, stop = work.offset, work.offset + work.limit
            return WorkloadSummary(
                kind,
                identifier,
                evaluation.as_of,
                evaluation.due_soon_until,
                totals,
                Page(actors[start:stop], len(actors), work.limit, start),
            )

    def list_accountability_issues(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        issues: AccountabilityIssueQuery | None = None,
    ) -> Page[AccountabilityIssue]:
        scope = validate(_ID, workspace_id)
        work = outstanding_query(query)
        request = issue_query(issues)
        if issues is None or "limit" not in issues:
            request = replace(request, page=replace(request.page, limit=work.limit))
        if issues is None or "offset" not in issues:
            request = replace(request, page=replace(request.page, offset=work.offset))
        request = replace(request, actor_id=work.actor_id, actor_kind=work.actor_kind)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if work.actor_id is not None:
                require_participant(repo, scope, work.actor_id)
            return repo.accountability_issues(scope, work, request)
