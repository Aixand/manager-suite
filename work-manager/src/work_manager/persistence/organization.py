from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar, cast
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from work_manager.application.queries import (
    CollectionQuery,
    HierarchyPage,
    HierarchyRow,
    Page,
    SortDirection,
    SortField,
    Visibility,
)
from work_manager.core.organization import (
    Collection,
    MemberEntry,
    Membership,
    RankedResource,
)
from work_manager.core.shared import ResourceKind
from work_manager.core.work import WorkItem
from work_manager.persistence.hierarchy import (
    COLLECTION_HIERARCHY,
    WORK_HIERARCHY,
    Hierarchy,
    item_id,
    visibility,
)
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.models import CollectionRow, MembershipRow, WorkItemRow
from work_manager.persistence.shared import fetch_page

RowT = TypeVar("RowT")
DomainT = TypeVar("DomainT")
NodeRow = TypeVar("NodeRow", bound=WorkItemRow | CollectionRow)
Node = TypeVar("Node", bound=WorkItem | Collection)


def _hierarchy(kind: ResourceKind) -> Hierarchy:
    if kind is ResourceKind.WORK_ITEM:
        return WORK_HIERARCHY
    if kind is ResourceKind.COLLECTION:
        return COLLECTION_HIERARCHY
    raise ValueError(f"Resource kind does not have a hierarchy: {kind}")


@dataclass(slots=True)
class OrganizationRepository:
    _session: Session
    _writes: HistoryWrites

    def add_collection(self, value: Collection) -> None:
        self._session.add(
            CollectionRow(
                id=value.id,
                workspace_id=value.workspace_id,
                name=value.name.value,
                description=value.description,
                kind=value.kind.value,
                parent_collection_id=value.parent_collection_id,
                start_at=value.start_at,
                end_at=value.end_at,
                created_by=value.created_by,
                created_at=value.created_at,
                updated_at=value.updated_at,
                version=value.version,
                archived_at=value.archived_at,
                deleted_at=value.deleted_at,
                properties=value.metadata,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(value)

    def get_collection(
        self, workspace_id: UUID, collection_id: UUID
    ) -> Collection | None:
        row = self._session.scalar(
            select(CollectionRow).where(
                CollectionRow.workspace_id == workspace_id,
                CollectionRow.id == collection_id,
            )
        )
        return row.to_domain() if row is not None else None

    def save_collection(self, value: Collection, expected_version: int) -> bool:
        statement = (
            update(CollectionRow)
            .where(
                CollectionRow.workspace_id == value.workspace_id,
                CollectionRow.id == value.id,
                CollectionRow.version == expected_version,
            )
            .values(
                name=value.name.value,
                description=value.description,
                kind=value.kind.value,
                parent_collection_id=value.parent_collection_id,
                start_at=value.start_at,
                end_at=value.end_at,
                updated_at=value.updated_at,
                version=value.version,
                archived_at=value.archived_at,
                deleted_at=value.deleted_at,
                properties=value.metadata,
            )
            .returning(CollectionRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, value)

    def list_collections(
        self, workspace_id: UUID, query: CollectionQuery
    ) -> Page[Collection]:
        statement = select(CollectionRow).where(
            CollectionRow.workspace_id == workspace_id,
            *COLLECTION_HIERARCHY.visible(
                COLLECTION_HIERARCHY.table, workspace_id, query
            ),
        )
        if query.kind is not None:
            statement = statement.where(CollectionRow.kind == query.kind.value)
        if query.root_only or query.parent_filtered:
            statement = statement.where(
                CollectionRow.parent_collection_id
                == (None if query.root_only else query.parent_id)
            )
        fields = {
            SortField.CREATED_AT: CollectionRow.created_at,
            SortField.UPDATED_AT: CollectionRow.updated_at,
            SortField.NAME: CollectionRow.name,
        }
        column = fields[query.sort]
        order = column.asc() if query.direction is SortDirection.ASC else column.desc()
        return fetch_page(
            self._session,
            statement.order_by(order, CollectionRow.id),
            query,
            CollectionRow.to_domain,
        )

    def add_membership(self, value: Membership) -> None:
        self._session.add(
            MembershipRow(
                id=value.id,
                workspace_id=value.workspace_id,
                collection_id=value.collection_id,
                work_item_id=value.work_item_id,
                position=value.position,
                created_by=value.created_by,
                created_at=value.created_at,
                updated_at=value.updated_at,
                version=value.version,
                archived_at=value.archived_at,
                deleted_at=value.deleted_at,
                properties=value.metadata,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(value)

    def get_membership(
        self, workspace_id: UUID, membership_id: UUID
    ) -> Membership | None:
        row = self._session.scalar(
            select(MembershipRow).where(
                MembershipRow.workspace_id == workspace_id,
                MembershipRow.id == membership_id,
            )
        )
        return row.to_domain() if row is not None else None

    def membership_for(
        self, workspace_id: UUID, collection_id: UUID, work_item_id: UUID
    ) -> Membership | None:
        row = self._session.scalar(
            select(MembershipRow).where(
                MembershipRow.workspace_id == workspace_id,
                MembershipRow.collection_id == collection_id,
                MembershipRow.work_item_id == work_item_id,
            )
        )
        return row.to_domain() if row is not None else None

    def save_membership(self, value: Membership, expected_version: int) -> bool:
        statement = (
            update(MembershipRow)
            .where(
                MembershipRow.workspace_id == value.workspace_id,
                MembershipRow.id == value.id,
                MembershipRow.version == expected_version,
            )
            .values(
                position=value.position,
                deleted_at=value.deleted_at,
                version=value.version,
                updated_at=value.updated_at,
            )
            .returning(MembershipRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, value)

    def list_members(
        self,
        workspace_id: UUID,
        query: HierarchyPage,
        *,
        collection_id: UUID | None = None,
        work_item_id: UUID | None = None,
        membership_id: UUID | None = None,
    ) -> Page[MemberEntry]:
        statement = (
            select(MembershipRow, CollectionRow, WorkItemRow)
            .join(
                CollectionRow,
                (CollectionRow.id == MembershipRow.collection_id)
                & (CollectionRow.workspace_id == MembershipRow.workspace_id),
            )
            .join(
                WorkItemRow,
                (WorkItemRow.id == MembershipRow.work_item_id)
                & (WorkItemRow.workspace_id == MembershipRow.workspace_id),
            )
            .where(MembershipRow.workspace_id == workspace_id)
        )
        if query.archive_state is not Visibility.ANY:
            archived = (
                MembershipRow.archived_at.is_not(None)
                | COLLECTION_HIERARCHY.effective_archive(
                    COLLECTION_HIERARCHY.table, workspace_id
                )
                | WORK_HIERARCHY.effective_archive(WORK_HIERARCHY.table, workspace_id)
            )
            statement = statement.where(*visibility(archived, query.archive_state))
        if query.deletion_state is not Visibility.ANY:
            deleted = (
                MembershipRow.deleted_at.is_not(None)
                | CollectionRow.deleted_at.is_not(None)
                | WorkItemRow.deleted_at.is_not(None)
            )
            statement = statement.where(*visibility(deleted, query.deletion_state))
        if membership_id is not None:
            statement = statement.where(MembershipRow.id == membership_id)
        if collection_id is not None:
            statement = statement.where(MembershipRow.collection_id == collection_id)
        if work_item_id is not None:
            statement = statement.where(MembershipRow.work_item_id == work_item_id)
            statement = statement.order_by(
                CollectionRow.name, CollectionRow.id, MembershipRow.id
            )
        else:
            statement = statement.order_by(MembershipRow.position, MembershipRow.id)
        total = (
            self._session.scalar(
                select(func.count()).select_from(statement.order_by(None).subquery())
            )
            or 0
        )
        rows = self._session.execute(statement.limit(query.limit).offset(query.offset))
        return Page(
            [
                MemberEntry(m.to_domain(), c.to_domain(), i.to_domain())
                for m, c, i in rows
            ],
            total,
            query.limit,
            query.offset,
        )

    def effective_archive(
        self, kind: ResourceKind, workspace_id: UUID, resource_id: UUID
    ) -> bool:
        hierarchy = _hierarchy(kind)
        table = hierarchy.table
        return bool(
            self._session.scalar(
                select(hierarchy.effective_archive(table, workspace_id)).where(
                    table.c.id == resource_id, table.c.workspace_id == workspace_id
                )
            )
        )

    def is_ancestor(
        self, kind: ResourceKind, workspace_id: UUID, ancestor: UUID, resource_id: UUID
    ) -> bool:
        walk = _hierarchy(kind).walk(workspace_id, resource_id, ancestors=True)
        return bool(
            self._session.scalar(
                select(
                    select(item_id(walk))
                    .where(walk.c.id == ancestor, walk.c.depth > 0)
                    .exists()
                )
            )
        )

    def has_live_descendants(
        self, kind: ResourceKind, workspace_id: UUID, resource_id: UUID
    ) -> bool:
        hierarchy = _hierarchy(kind)
        table = hierarchy.table
        walk = hierarchy.walk(workspace_id, resource_id)
        return bool(
            self._session.scalar(
                select(
                    select(item_id(walk))
                    .join(table, table.c.id == walk.c.id)
                    .where(walk.c.depth > 0, table.c.deleted_at.is_(None))
                    .exists()
                )
            )
        )

    def last_position(
        self, kind: ResourceKind, workspace_id: UUID, group_id: UUID | None
    ) -> str | None:
        if kind is ResourceKind.WORK_ITEM:
            statement = select(WorkItemRow.position).where(
                WorkItemRow.workspace_id == workspace_id,
                WorkItemRow.parent_id == group_id,
            )
            return self._session.scalar(
                statement.order_by(WorkItemRow.position.desc()).limit(1)
            )
        statement = select(MembershipRow.position).where(
            MembershipRow.workspace_id == workspace_id,
            MembershipRow.collection_id == group_id,
        )
        return self._session.scalar(
            statement.order_by(MembershipRow.position.desc()).limit(1)
        )

    def ranked(
        self, kind: ResourceKind, workspace_id: UUID, group_id: UUID | None
    ) -> list[RankedResource]:
        if kind is ResourceKind.WORK_ITEM:
            statement = (
                select(WorkItemRow.id, WorkItemRow.position)
                .where(
                    WorkItemRow.workspace_id == workspace_id,
                    WorkItemRow.parent_id == group_id,
                )
                .order_by(WorkItemRow.position, WorkItemRow.id)
            )
        else:
            statement = (
                select(MembershipRow.id, MembershipRow.position)
                .where(
                    MembershipRow.workspace_id == workspace_id,
                    MembershipRow.collection_id == group_id,
                )
                .order_by(MembershipRow.position, MembershipRow.id)
            )
        return [
            RankedResource(identifier, position)
            for identifier, position in self._session.execute(statement)
        ]

    def _navigation(
        self,
        model: type[NodeRow],
        convert: Callable[[NodeRow], Node],
        hierarchy: Hierarchy,
        workspace_id: UUID,
        root: UUID,
        query: HierarchyPage,
        *,
        ancestors: bool,
    ) -> Page[Node]:
        walk = hierarchy.walk(
            workspace_id, root, ancestors=ancestors, max_depth=query.max_depth
        )
        statement = (
            select(model)
            .join(walk, model.id == walk.c.id)
            .where(
                walk.c.depth > 0,
                *hierarchy.visible(hierarchy.table, workspace_id, query),
            )
        )
        key = walk.c.depth.desc() if ancestors else walk.c.path.asc()
        return fetch_page(
            self._session, statement.order_by(key, model.id), query, convert
        )

    def work_navigation(
        self,
        workspace_id: UUID,
        root: UUID,
        query: HierarchyPage,
        *,
        ancestors: bool = False,
    ) -> Page[WorkItem]:
        return self._navigation(
            WorkItemRow,
            WorkItemRow.to_domain,
            WORK_HIERARCHY,
            workspace_id,
            root,
            query,
            ancestors=ancestors,
        )

    def collection_navigation(
        self,
        workspace_id: UUID,
        root: UUID,
        query: HierarchyPage,
        *,
        ancestors: bool = False,
    ) -> Page[Collection]:
        return self._navigation(
            CollectionRow,
            CollectionRow.to_domain,
            COLLECTION_HIERARCHY,
            workspace_id,
            root,
            query,
            ancestors=ancestors,
        )

    def _tree_rows(
        self,
        model: type[NodeRow],
        convert: Callable[[NodeRow], Node],
        hierarchy: Hierarchy,
        workspace_id: UUID,
        root: UUID | None,
        query: HierarchyPage,
    ) -> list[HierarchyRow[Node]]:
        archived = (
            hierarchy.archived_ids(workspace_id)
            if query.archive_state is not Visibility.ANY
            else None
        )
        walk = hierarchy.walk(
            workspace_id,
            root,
            max_depth=query.max_depth,
            tree_visibility=query,
            archived=archived,
        )
        depth = cast(ColumnElement[int], walk.c.depth)
        count = hierarchy.direct_count(item_id(walk), workspace_id, query, archived)
        statement = (
            select(model, depth, count)
            .join(walk, model.id == walk.c.id)
            .order_by(walk.c.path)
            .limit(query.limit)
        )
        return [
            HierarchyRow(convert(row), level, children)
            for row, level, children in self._session.execute(statement)
        ]

    def work_tree_rows(
        self, workspace_id: UUID, root: UUID | None, query: HierarchyPage
    ) -> list[HierarchyRow[WorkItem]]:
        return self._tree_rows(
            WorkItemRow,
            WorkItemRow.to_domain,
            WORK_HIERARCHY,
            workspace_id,
            root,
            query,
        )

    def collection_tree_rows(
        self, workspace_id: UUID, root: UUID | None, query: HierarchyPage
    ) -> list[HierarchyRow[Collection]]:
        return self._tree_rows(
            CollectionRow,
            CollectionRow.to_domain,
            COLLECTION_HIERARCHY,
            workspace_id,
            root,
            query,
        )
