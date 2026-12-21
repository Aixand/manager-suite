from collections.abc import Iterator
from typing import cast
from uuid import UUID

from sqlalchemy import Select, Uuid, func, literal, select, union_all
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from work_manager.application.queries import (
    AccountabilityQuery,
    HierarchyPage,
    Page,
    PageQuery,
    TemporalEvaluation,
    WorkItemQuery,
)
from work_manager.core.accountability import (
    AccountabilityIssue,
    AccountabilityIssueKind,
    AncestorResponsibility,
    AssignmentParticipant,
    AssignmentRole,
    AssignmentState,
)
from work_manager.core.shared import ActorKind
from work_manager.core.work import Disposition, StatusCategory
from work_manager.core.workload import WorkloadSample
from work_manager.persistence.dependencies import dependency_predicates
from work_manager.persistence.hierarchy import COLLECTION_HIERARCHY, WORK_HIERARCHY
from work_manager.persistence.models import (
    ActorRow,
    AssignmentRow,
    CollectionRow,
    MembershipRow,
    StatusRow,
    WorkItemRow,
    WorkTypeRow,
)
from work_manager.persistence.planning import temporal_predicates


def available_actor_ids(scope: UUID) -> Select[UUID]:
    return (
        select(ActorRow.id)
        .where(ActorRow.workspace_id == scope, ActorRow.active.is_(True))
        .correlate(None)
    )


def has_active_role(
    scope: UUID, role: AssignmentRole, *, available_only: bool = False
) -> ColumnElement[bool]:
    assignment = aliased(AssignmentRow)
    matches = (
        select(assignment.id)
        .where(
            assignment.workspace_id == scope,
            assignment.work_item_id == WorkItemRow.id,
            assignment.role == role.value,
            assignment.ended_at.is_(None),
        )
        .correlate(WorkItemRow)
    )
    if available_only:
        matches = matches.where(assignment.actor_id.in_(available_actor_ids(scope)))
    return matches.exists()


def filter_assignments(
    statement: Select[WorkItemRow],
    scope: UUID,
    query: WorkItemQuery,
    *,
    available_only: bool = False,
) -> Select[WorkItemRow]:
    if any(
        value is not None
        for value in (
            query.actor_id,
            query.actor_kind,
            query.assignment_role,
            query.assignment_state,
        )
    ):
        linked = (
            select(AssignmentRow.id)
            .where(
                AssignmentRow.workspace_id == scope,
                AssignmentRow.work_item_id == WorkItemRow.id,
            )
            .correlate(WorkItemRow)
        )
        if query.actor_id is not None:
            linked = linked.where(AssignmentRow.actor_id == query.actor_id)
        if query.actor_kind is not None:
            linked = linked.join(ActorRow, ActorRow.id == AssignmentRow.actor_id).where(
                ActorRow.workspace_id == scope,
                ActorRow.kind == query.actor_kind.value,
            )
        if query.assignment_role is not None:
            linked = linked.where(AssignmentRow.role == query.assignment_role.value)
        if query.assignment_state is AssignmentState.ENDED:
            linked = linked.where(AssignmentRow.ended_at.is_not(None))
        elif query.assignment_state is not AssignmentState.ANY:
            linked = linked.where(AssignmentRow.ended_at.is_(None))
        if available_only:
            linked = linked.where(
                AssignmentRow.actor_id.in_(available_actor_ids(scope))
            )
        statement = statement.where(linked.exists())
    for required, role in (
        (query.has_owner, AssignmentRole.OWNER),
        (query.has_assignee, AssignmentRole.ASSIGNEE),
    ):
        if required is not None:
            matches = has_active_role(scope, role, available_only=available_only)
            statement = statement.where(matches if required else ~matches)
    return statement


def workload_rows(
    session: Session,
    work: Select[WorkItemRow],
    scope: UUID,
    evaluation: TemporalEvaluation,
    pause_id: UUID,
    *,
    actor_id: UUID | None,
    actor_kind: ActorKind | None,
    available_only: bool = False,
) -> Iterator[WorkloadSample]:
    dependency = dependency_predicates(
        scope, WorkItemRow.id, available_only=available_only
    )
    overdue, due_soon = temporal_predicates(scope, evaluation)
    items = (
        work.join(
            StatusRow,
            (StatusRow.workspace_id == scope) & (StatusRow.id == WorkItemRow.status_id),
        )
        .with_only_columns(
            WorkItemRow.id.label("work_id"),
            StatusRow.category,
            WorkItemRow.disposition,
            (WorkItemRow.status_id == pause_id).label("paused"),
            dependency.ready.label("ready"),
            overdue.label("overdue"),
            due_soon.label("due_soon"),
            WorkItemRow.estimated_minutes,
        )
        .subquery()
    )
    link = (
        (AssignmentRow.workspace_id == scope)
        & (AssignmentRow.work_item_id == items.c.work_id)
        & AssignmentRow.ended_at.is_(None)
    )
    if actor_id is not None:
        link &= AssignmentRow.actor_id == actor_id
    if available_only:
        link &= AssignmentRow.actor_id.in_(available_actor_ids(scope))
    if actor_kind is not None:
        eligible = select(ActorRow.id).where(
            ActorRow.workspace_id == scope, ActorRow.kind == actor_kind.value
        )
        link &= AssignmentRow.actor_id.in_(eligible)
    statement = (
        select(
            items.c.work_id,
            AssignmentRow.actor_id,
            AssignmentRow.role,
            items.c.category,
            items.c.disposition,
            items.c.paused,
            items.c.ready,
            items.c.overdue,
            items.c.due_soon,
            items.c.estimated_minutes,
        )
        .outerjoin(AssignmentRow, link)
        .order_by(items.c.work_id, AssignmentRow.actor_id, AssignmentRow.role)
    )
    for (
        work_id,
        person,
        selected_role,
        category,
        disposition,
        paused,
        ready,
        late,
        soon,
        estimate,
    ) in session.execute(statement).yield_per(200):
        role = cast(str | None, selected_role)
        yield WorkloadSample(
            work_id,
            person,
            AssignmentRole(role) if role is not None else None,
            StatusCategory(category),
            Disposition(disposition),
            bool(paused),
            bool(ready),
            bool(late),
            bool(soon),
            estimate,
        )


def accountability_issues(
    session: Session,
    work: Select[WorkItemRow],
    scope: UUID,
    issue_query: AccountabilityQuery,
) -> Page[AccountabilityIssue]:
    page = issue_query.page
    work_set = work.with_only_columns(WorkItemRow.id.label("item_id")).cte()
    absent = {
        AssignmentRole.OWNER: AccountabilityIssueKind.NO_OWNER,
        AssignmentRole.ASSIGNEE: AccountabilityIssueKind.NO_ASSIGNEE,
        AssignmentRole.REVIEWER: AccountabilityIssueKind.NO_REVIEWER,
        AssignmentRole.APPROVER: AccountabilityIssueKind.NO_APPROVER,
    }
    inactive_code = literal("INACTIVE_") + func.upper(AssignmentRow.role)
    inactive = (
        select(
            work_set.c.item_id,
            inactive_code.label("kind"),
            AssignmentRow.role.label("role"),
            AssignmentRow.actor_id.label("actor_id"),
            AssignmentRow.id.label("assignment_id"),
        )
        .join(
            AssignmentRow,
            (AssignmentRow.workspace_id == scope)
            & (AssignmentRow.work_item_id == work_set.c.item_id),
        )
        .join(
            ActorRow,
            (ActorRow.workspace_id == scope) & (ActorRow.id == AssignmentRow.actor_id),
        )
        .where(AssignmentRow.ended_at.is_(None), ActorRow.active.is_(False))
    )
    if issue_query.actor_id is not None:
        inactive = inactive.where(AssignmentRow.actor_id == issue_query.actor_id)
    if issue_query.actor_kind is not None:
        inactive = inactive.where(ActorRow.kind == issue_query.actor_kind.value)
    queries: list[Select[UUID, str, str, UUID | None, UUID | None]] = [
        cast(Select[UUID, str, str, UUID | None, UUID | None], inactive)
    ]
    for role in dict.fromkeys(
        (AssignmentRole.OWNER, AssignmentRole.ASSIGNEE, *issue_query.required_roles)
    ):
        found = (
            select(AssignmentRow.id)
            .where(
                AssignmentRow.workspace_id == scope,
                AssignmentRow.work_item_id == work_set.c.item_id,
                AssignmentRow.role == role.value,
                AssignmentRow.ended_at.is_(None),
            )
            .exists()
        )
        missing = select(
            work_set.c.item_id,
            literal(absent[role].value).label("kind"),
            literal(role.value).label("role"),
            literal(None, type_=Uuid()).label("actor_id"),
            literal(None, type_=Uuid()).label("assignment_id"),
        ).where(~found)
        queries.append(cast(Select[UUID, str, str, UUID | None, UUID | None], missing))
    issues = union_all(*queries).subquery()
    statement = select(issues)
    if issue_query.kinds:
        statement = statement.where(
            issues.c.kind.in_(tuple(value.value for value in issue_query.kinds))
        )
    total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = session.execute(
        statement.order_by(
            issues.c.item_id,
            issues.c.kind,
            issues.c.actor_id,
            issues.c.assignment_id,
        )
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        [
            AccountabilityIssue(
                item,
                AccountabilityIssueKind(code),
                AssignmentRole(role),
                actor,
                assignment,
            )
            for item, code, role, actor, assignment in rows
        ],
        total,
        page.limit,
        page.offset,
    )


def _id_page(session: Session, statement: Select[UUID], page: PageQuery) -> Page[UUID]:
    total = (
        session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        or 0
    )
    return Page(
        list(session.scalars(statement.limit(page.limit).offset(page.offset))),
        total,
        page.limit,
        page.offset,
    )


def affected_resources(
    session: Session,
    work: Select[WorkItemRow],
    scope: UUID,
    page: PageQuery,
) -> tuple[Page[UUID], Page[UUID]]:
    items = work.with_only_columns(
        WorkItemRow.id.label("id"), WorkItemRow.parent_id.label("parent_id")
    ).cte()
    ancestor = select(items.c.id, items.c.parent_id).cte(recursive=True)
    parent = aliased(WorkItemRow)
    ancestor = ancestor.union(
        select(parent.id, parent.parent_id)
        .join(ancestor, ancestor.c.parent_id == parent.id)
        .where(parent.workspace_id == scope)
    )
    project_query = (
        select(WorkItemRow.id)
        .join(
            WorkTypeRow,
            (WorkTypeRow.workspace_id == scope)
            & (WorkTypeRow.id == WorkItemRow.type_id),
        )
        .where(
            WorkItemRow.workspace_id == scope,
            WorkTypeRow.key == "project",
            WorkItemRow.id.in_(select(ancestor.c.id)),
        )
        .order_by(WorkItemRow.id)
    )
    collections_query = (
        select(CollectionRow.id)
        .join(
            MembershipRow,
            (MembershipRow.workspace_id == scope)
            & (MembershipRow.collection_id == CollectionRow.id),
        )
        .where(
            CollectionRow.workspace_id == scope,
            CollectionRow.deleted_at.is_(None),
            MembershipRow.deleted_at.is_(None),
            MembershipRow.archived_at.is_(None),
            MembershipRow.work_item_id.in_(select(items.c.id)),
            ~COLLECTION_HIERARCHY.effective_archive(COLLECTION_HIERARCHY.table, scope),
        )
        .distinct()
        .order_by(CollectionRow.id)
    )
    return _id_page(session, project_query, page), _id_page(
        session, collections_query, page
    )


def ancestor_responsibilities(
    session: Session,
    scope: UUID,
    item_id: UUID,
    page: HierarchyPage,
    max_depth: int,
) -> tuple[Page[AncestorResponsibility], bool]:
    ancestors = WORK_HIERARCHY.walk(
        scope, item_id, ancestors=True, max_depth=max_depth + 1, tree_visibility=page
    )
    paths = select(ancestors.c.id).where(ancestors.c.depth > max_depth)
    truncated = bool(session.scalar(select(paths.exists())))
    statement = (
        select(AssignmentRow, ActorRow, ancestors.c.depth)
        .join(
            ancestors,
            ancestors.c.id == AssignmentRow.work_item_id,
        )
        .join(
            ActorRow,
            (ActorRow.workspace_id == scope) & (ActorRow.id == AssignmentRow.actor_id),
        )
        .where(
            AssignmentRow.workspace_id == scope,
            AssignmentRow.ended_at.is_(None),
            ancestors.c.depth.between(1, max_depth),
        )
    )
    total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = session.execute(
        statement.order_by(
            ancestors.c.depth,
            AssignmentRow.role,
            AssignmentRow.actor_id,
            AssignmentRow.id,
        )
        .limit(page.limit)
        .offset(page.offset)
    )
    values = [
        AncestorResponsibility(
            AssignmentParticipant(assignment.to_domain(), actor.to_domain()), depth
        )
        for assignment, actor, depth in rows
    ]
    return Page(values, total, page.limit, page.offset), truncated
