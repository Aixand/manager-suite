from dataclasses import dataclass
from typing import cast
from uuid import UUID

from sqlalchemy import Select, case, func, literal, select
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from work_manager.application.queries import Page, PageQuery, WorkItemQuery
from work_manager.core.coordination import (
    BlockerReason,
    DependencyCounts,
    DependencyInfo,
    PrerequisiteOverride,
)
from work_manager.core.intake import RelationshipState
from work_manager.core.relationships import RelationshipKind
from work_manager.core.work import StatusCategory
from work_manager.persistence.hierarchy import WORK_HIERARCHY
from work_manager.persistence.models import (
    RelationshipRow,
    StatusRow,
    WorkBlockerRow,
    WorkItemRow,
    WorkspaceRow,
)
from work_manager.persistence.relationships import (
    work_link_filters,
)


@dataclass(frozen=True, slots=True)
class DependencyPredicates:
    has_prerequisites: ColumnElement[bool]
    has_dependents: ColumnElement[bool]
    unsatisfied: ColumnElement[bool]
    explicitly_blocked: ColumnElement[bool]

    @property
    def ready(self) -> ColumnElement[bool]:
        return ~(self.unsatisfied | self.explicitly_blocked)


def _reason(
    workspace_id: UUID,
    item: type[WorkItemRow],
    status: type[StatusRow],
    override: PrerequisiteOverride | None = None,
    *,
    available_work: Select[UUID] | None = None,
) -> ColumnElement[str | None]:
    override = override or PrerequisiteOverride()
    dupe, replacement = aliased(RelationshipRow), aliased(RelationshipRow)
    duplicate = (
        select(dupe.id)
        .where(
            *work_link_filters(dupe, workspace_id, available_work),
            dupe.kind == RelationshipKind.DUPLICATES.value,
            dupe.source_id == item.id,
        )
        .exists()
    )
    superseded = (
        select(replacement.id)
        .where(
            *work_link_filters(replacement, workspace_id, available_work),
            replacement.kind == RelationshipKind.SUPERSEDES.value,
            replacement.target_kind == "work_item",
            replacement.target_id == item.id,
        )
        .exists()
    )
    archived = (
        item.id.in_(select(WORK_HIERARCHY.archived_ids(workspace_id).c.id))
        | select(WorkspaceRow.id)
        .where(
            WorkspaceRow.id == workspace_id,
            WorkspaceRow.archived_at.is_not(None),
        )
        .exists()
    )
    category = (
        literal(override.category.value)
        if override.category is not None
        else status.category
    )
    deleted = (
        item.deleted_at.is_not(None)
        if override.deleted is None
        else literal(override.deleted)
    )
    replaced = (
        superseded if override.superseded is None else literal(override.superseded)
    )
    return cast(
        ColumnElement[str | None],
        case(
            (item.id.is_(None), BlockerReason.PREREQUISITE_MISSING.value),
            (status.id.is_(None), BlockerReason.PREREQUISITE_STATUS_MISSING.value),
            (deleted, BlockerReason.PREREQUISITE_DELETED.value),
            (duplicate, BlockerReason.PREREQUISITE_DUPLICATE.value),
            (replaced, BlockerReason.PREREQUISITE_SUPERSEDED.value),
            (category == StatusCategory.COMPLETED.value, None),
            (archived, BlockerReason.PREREQUISITE_ARCHIVED_INCOMPLETE.value),
            (
                category == StatusCategory.CANCELLED.value,
                BlockerReason.PREREQUISITE_CANCELLED.value,
            ),
            (
                category == StatusCategory.ACTIVE.value,
                BlockerReason.PREREQUISITE_ACTIVE.value,
            ),
            (
                category == StatusCategory.PENDING.value,
                BlockerReason.PREREQUISITE_PENDING.value,
            ),
            else_=BlockerReason.PREREQUISITE_STATUS_MISSING.value,
        ),
    )


def _dependency_states(
    workspace_id: UUID, *, available_work: Select[UUID] | None = None
) -> Select[RelationshipRow, str | None]:
    item, status = aliased(WorkItemRow), aliased(StatusRow)
    return (
        select(
            RelationshipRow,
            _reason(workspace_id, item, status, available_work=available_work).label(
                "dependency_issue"
            ),
        )
        .outerjoin(
            item,
            (item.id == RelationshipRow.target_id)
            & (item.workspace_id == workspace_id),
        )
        .outerjoin(
            status,
            (status.id == item.status_id) & (status.workspace_id == workspace_id),
        )
        .where(
            *work_link_filters(RelationshipRow, workspace_id, available_work),
            RelationshipRow.kind == RelationshipKind.DEPENDS_ON.value,
        )
    )


def dependency_predicates(
    workspace_id: UUID,
    item_id: ColumnElement[UUID] | InstrumentedAttribute[UUID],
    *,
    available_only: bool = False,
) -> DependencyPredicates:
    link = aliased(RelationshipRow)
    available_work = (
        WORK_HIERARCHY.available_ids(workspace_id) if available_only else None
    )
    active = (
        *work_link_filters(link, workspace_id, available_work),
        link.kind == RelationshipKind.DEPENDS_ON.value,
    )
    state = _dependency_states(workspace_id, available_work=available_work).subquery()
    return DependencyPredicates(
        has_prerequisites=select(link.id)
        .where(*active, link.source_id == item_id)
        .exists(),
        has_dependents=select(link.id)
        .where(*active, link.target_id == item_id)
        .exists(),
        unsatisfied=select(state.c.id)
        .where(state.c.source_id == item_id, state.c.dependency_issue.is_not(None))
        .exists(),
        explicitly_blocked=select(WorkBlockerRow.id)
        .where(
            WorkBlockerRow.workspace_id == workspace_id,
            WorkBlockerRow.work_item_id == item_id,
            WorkBlockerRow.resolved_at.is_(None),
        )
        .exists(),
    )


def filter_coordination(
    statement: Select[WorkItemRow],
    workspace_id: UUID,
    query: WorkItemQuery,
    *,
    available_only: bool = False,
) -> Select[WorkItemRow]:
    item_id = WorkItemRow.id
    if query.excluded_status_id is not None:
        statement = statement.where(WorkItemRow.status_id != query.excluded_status_id)
    if query.excluded_disposition is not None:
        statement = statement.where(
            WorkItemRow.disposition != query.excluded_disposition.value
        )
    if any(
        value is not None
        for value in (
            query.dependency_ready,
            query.dependency_blocked,
            query.has_prerequisites,
            query.has_dependents,
            query.has_explicit_blockers,
            query.has_unsatisfied_prerequisites,
        )
    ):
        predicates = dependency_predicates(
            workspace_id, item_id, available_only=available_only
        )
        for wanted, condition in (
            (query.dependency_ready, predicates.ready),
            (query.dependency_blocked, ~predicates.ready),
            (query.has_prerequisites, predicates.has_prerequisites),
            (query.has_dependents, predicates.has_dependents),
            (query.has_explicit_blockers, predicates.explicitly_blocked),
            (query.has_unsatisfied_prerequisites, predicates.unsatisfied),
        ):
            if wanted is not None:
                statement = statement.where(condition if wanted else ~condition)
    if query.actionable:
        # Eligibility is evaluated against the recorded dependency state.
        statement = statement.where(dependency_predicates(workspace_id, item_id).ready)
    available_work = (
        WORK_HIERARCHY.available_ids(workspace_id) if available_only else None
    )
    link_filters = work_link_filters(RelationshipRow, workspace_id, available_work)
    replacement_filters = (
        work_link_filters(RelationshipRow, workspace_id, None)
        if query.actionable
        else link_filters
    )
    if (
        query.duplicate_state is not RelationshipState.ANY
        or query.duplicate_target_id is not None
    ):
        duplicates = select(RelationshipRow.id).where(
            *replacement_filters,
            RelationshipRow.kind == RelationshipKind.DUPLICATES.value,
            RelationshipRow.source_id == item_id,
        )
        if query.duplicate_target_id is not None:
            duplicates = duplicates.where(
                RelationshipRow.target_id == query.duplicate_target_id
            )
        duplicate = duplicates.exists()
        statement = statement.where(
            ~duplicate
            if query.duplicate_state is RelationshipState.EXCLUDE
            else duplicate
        )
    if query.supersession_state is not RelationshipState.ANY:
        successor = (
            select(RelationshipRow.id)
            .where(
                *replacement_filters,
                RelationshipRow.kind == RelationshipKind.SUPERSEDES.value,
                RelationshipRow.target_kind == "work_item",
                RelationshipRow.target_id == item_id,
            )
            .exists()
        )
        statement = statement.where(
            ~successor
            if query.supersession_state is RelationshipState.EXCLUDE
            else successor
        )
    for other_id, left, right in (
        (query.depends_on_id, RelationshipRow.source_id, RelationshipRow.target_id),
        (query.required_by_id, RelationshipRow.target_id, RelationshipRow.source_id),
    ):
        if other_id is not None:
            statement = statement.where(
                select(RelationshipRow.id)
                .where(
                    *link_filters,
                    RelationshipRow.kind == RelationshipKind.DEPENDS_ON.value,
                    left == item_id,
                    right == other_id,
                )
                .exists()
            )
    if query.relationship_kind is not None or query.related_work_item_id is not None:
        other_id = query.related_work_item_id
        outgoing = RelationshipRow.source_id == item_id
        incoming = RelationshipRow.target_id == item_id
        if other_id is not None:
            outgoing &= RelationshipRow.target_id == other_id
            incoming &= RelationshipRow.source_id == other_id
        linked = select(RelationshipRow.id).where(
            *link_filters,
            RelationshipRow.source_kind == "work_item",
            RelationshipRow.target_kind == "work_item",
            outgoing | incoming,
        )
        if query.relationship_kind is not None:
            linked = linked.where(RelationshipRow.kind == query.relationship_kind.value)
        statement = statement.where(linked.exists())
    return statement


def _prerequisite_rows(
    workspace_id: UUID,
    override: PrerequisiteOverride | None = None,
) -> tuple[Select[UUID, str | None], InstrumentedAttribute[UUID]]:
    item, status = aliased(WorkItemRow), aliased(StatusRow)
    statement = (
        select(item.id, _reason(workspace_id, item, status, override))
        .select_from(item)
        .outerjoin(
            status,
            (status.id == item.status_id) & (status.workspace_id == workspace_id),
        )
        .where(item.workspace_id == workspace_id)
    )
    return statement, item.id


@dataclass(slots=True)
class DependencyRepository:
    _session: Session

    def prerequisite_issue(
        self,
        workspace_id: UUID,
        item_id: UUID,
        override: PrerequisiteOverride | None = None,
    ) -> BlockerReason | None:
        statement, identifier = _prerequisite_rows(workspace_id, override)
        row = self._session.execute(
            statement.where(identifier == item_id)
        ).one_or_none()
        if row is None:
            return BlockerReason.PREREQUISITE_MISSING
        _, issue = row
        return BlockerReason(issue) if issue is not None else None

    def unsatisfied_prerequisite_ids(
        self,
        workspace_id: UUID,
        item_ids: tuple[UUID, ...],
    ) -> set[UUID]:
        statement, identifier = _prerequisite_rows(workspace_id)
        unsatisfied = set(item_ids)
        for offset in range(0, len(item_ids), 500):
            subset = item_ids[offset : offset + 500]
            for found, issue in self._session.execute(
                statement.where(identifier.in_(subset))
            ):
                if issue is None:
                    unsatisfied.discard(found)
        return unsatisfied

    def dependency_readiness_for_items(
        self,
        workspace_id: UUID,
        item_ids: tuple[UUID, ...],
        *,
        available_only: bool = False,
    ) -> dict[UUID, bool]:
        if not item_ids:
            return {}
        predicates = dependency_predicates(
            workspace_id, WorkItemRow.id, available_only=available_only
        )
        statement = select(WorkItemRow.id, predicates.ready).where(
            WorkItemRow.workspace_id == workspace_id,
            WorkItemRow.id.in_(item_ids),
        )
        # SQLite returns integer truth values for this compound expression.
        return {
            identifier: bool(ready)
            for identifier, ready in self._session.execute(statement)
        }

    def dependency_counts(
        self, workspace_id: UUID, work_item_id: UUID, *, available_only: bool = False
    ) -> DependencyCounts:
        available_work = (
            WORK_HIERARCHY.available_ids(workspace_id) if available_only else None
        )
        dependencies = (
            _dependency_states(workspace_id, available_work=available_work)
            .where(
                RelationshipRow.source_id == work_item_id,
            )
            .subquery()
        )
        count, unsatisfied = self._session.execute(
            select(
                func.count(), func.count(dependencies.c.dependency_issue)
            ).select_from(dependencies)
        ).one()
        explicit = self._session.scalar(
            select(func.count())
            .select_from(WorkBlockerRow)
            .where(
                WorkBlockerRow.workspace_id == workspace_id,
                WorkBlockerRow.work_item_id == work_item_id,
                WorkBlockerRow.resolved_at.is_(None),
            )
        )
        return DependencyCounts(count, unsatisfied, explicit or 0)

    def prerequisite_issue_counts(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
    ) -> dict[BlockerReason, int]:
        states = (
            _dependency_states(workspace_id)
            .where(RelationshipRow.source_id == work_item_id)
            .subquery()
        )
        statement = (
            select(states.c.dependency_issue, func.count())
            .where(states.c.dependency_issue.is_not(None))
            .group_by(states.c.dependency_issue)
        )
        return {
            BlockerReason(reason): count
            for reason, count in self._session.execute(statement)
        }

    def list_dependency_details(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        page: PageQuery,
        *,
        incoming: bool = False,
        unsatisfied_only: bool = False,
        available_only: bool = False,
    ) -> Page[DependencyInfo]:
        available_work = (
            WORK_HIERARCHY.available_ids(workspace_id) if available_only else None
        )
        statement = _dependency_states(workspace_id, available_work=available_work)
        endpoint = RelationshipRow.target_id if incoming else RelationshipRow.source_id
        statement = statement.where(endpoint == work_item_id)
        if unsatisfied_only:
            issue = cast(
                ColumnElement[str | None], statement.selected_columns.dependency_issue
            )
            statement = statement.where(issue.is_not(None))
        total = (
            self._session.scalar(select(func.count()).select_from(statement.subquery()))
            or 0
        )
        rows = self._session.execute(
            statement.order_by(RelationshipRow.created_at, RelationshipRow.id)
            .limit(page.limit)
            .offset(page.offset)
        )
        return Page(
            [
                DependencyInfo(
                    link.to_domain(),
                    BlockerReason(reason) if reason is not None else None,
                )
                for link, reason in rows
            ],
            total,
            page.limit,
            page.offset,
        )
