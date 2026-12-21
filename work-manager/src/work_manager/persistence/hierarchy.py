from dataclasses import dataclass
from typing import cast
from uuid import UUID

from sqlalchemy import Select, String, Table, func, literal, select
from sqlalchemy import cast as sql_cast
from sqlalchemy.sql import ColumnElement
from sqlalchemy.sql.selectable import CTE, FromClause

from work_manager.application.queries import HierarchyPage, Visibility
from work_manager.persistence.models import Base, WorkspaceRow


def visibility(
    predicate: ColumnElement[bool], state: Visibility
) -> tuple[ColumnElement[bool], ...]:
    if state is Visibility.ANY:
        return ()
    return (predicate if state is Visibility.ONLY else ~predicate,)


@dataclass(frozen=True, slots=True)
class Hierarchy:
    table: Table
    parent: str
    ordering: str

    def available_ids(self, workspace_id: UUID) -> Select[UUID]:
        source = self.table
        identifier = cast(ColumnElement[UUID], source.c.id)
        return select(identifier).where(
            source.c.workspace_id == workspace_id,
            *self.visible(source, workspace_id, HierarchyPage()),
        )

    def archived_ids(self, workspace_id: UUID) -> CTE:
        source = self.table
        archived = (
            select(source.c.id.label("id"))
            .where(
                source.c.workspace_id == workspace_id, source.c.archived_at.is_not(None)
            )
            .cte(recursive=True)
        )
        child = source.alias()
        return archived.union(
            select(child.c.id)
            .join(archived, child.c[self.parent] == archived.c.id)
            .where(child.c.workspace_id == workspace_id)
        )

    def effective_archive(
        self, row: FromClause, workspace_id: UUID, archived: CTE | None = None
    ) -> ColumnElement[bool]:
        archive_set = (
            archived if archived is not None else self.archived_ids(workspace_id)
        )
        archived_workspace = (
            select(WorkspaceRow.id)
            .where(
                WorkspaceRow.id == workspace_id, WorkspaceRow.archived_at.is_not(None)
            )
            .exists()
        )
        return row.c.id.in_(select(archive_set.c.id)) | archived_workspace

    def visible(
        self,
        row: FromClause,
        workspace_id: UUID,
        query: HierarchyPage,
        archived: CTE | None = None,
    ) -> tuple[ColumnElement[bool], ...]:
        archive_filter = (
            ()
            if query.archive_state is Visibility.ANY
            else visibility(
                self.effective_archive(row, workspace_id, archived), query.archive_state
            )
        )
        return (
            *archive_filter,
            *visibility(row.c.deleted_at.is_not(None), query.deletion_state),
        )

    def _key(self, row: FromClause) -> ColumnElement[str]:
        column = row.c[self.ordering]
        # Hex keeps prefix names and arbitrary UTF-8 text ordered in the SQL DFS path.
        key = sql_cast(func.hex(column), String) if self.ordering == "name" else column
        return key + literal("!") + sql_cast(row.c.id, String)

    def walk(
        self,
        workspace_id: UUID,
        seed_id: UUID | None,
        *,
        ancestors: bool = False,
        max_depth: int | None = None,
        tree_visibility: HierarchyPage | None = None,
        archived: CTE | None = None,
    ) -> CTE:
        root = self.table.alias()
        node = self.table.alias()
        root_trail = literal("/") + sql_cast(root.c.id, String) + literal("/")
        seed = (
            root.c.id == seed_id
            if seed_id is not None
            else root.c[self.parent].is_(None)
        )
        root_conditions = (
            self.visible(root, workspace_id, tree_visibility, archived)
            if tree_visibility is not None
            else ()
        )
        walk = (
            select(
                root.c.id.label("id"),
                root.c[self.parent].label("parent_id"),
                literal(0).label("depth"),
                self._key(root).label("path"),
                root_trail.label("visited"),
            )
            .where(root.c.workspace_id == workspace_id, seed, *root_conditions)
            .cte(recursive=True)
        )
        node_id = sql_cast(node.c.id, String) + literal("/")
        step = (
            select(
                node.c.id,
                node.c[self.parent],
                walk.c.depth + 1,
                walk.c.path + literal("/") + self._key(node),
                walk.c.visited + node_id,
            )
            .join(
                walk,
                node.c.id == walk.c.parent_id
                if ancestors
                else node.c[self.parent] == walk.c.id,
            )
            .where(
                node.c.workspace_id == workspace_id,
                func.instr(walk.c.visited, literal("/") + node_id) == 0,
            )
        )
        if max_depth is not None:
            step = step.where(walk.c.depth < max_depth)
        if tree_visibility is not None:
            step = step.where(
                *self.visible(node, workspace_id, tree_visibility, archived)
            )
        return walk.union_all(step)

    def direct_count(
        self,
        parent_id: ColumnElement[UUID],
        workspace_id: UUID,
        query: HierarchyPage,
        archived: CTE | None = None,
    ) -> ColumnElement[int]:
        child = self.table.alias()
        return (
            select(func.count())
            .select_from(child)
            .where(
                child.c.workspace_id == workspace_id,
                child.c[self.parent] == parent_id,
                *self.visible(child, workspace_id, query, archived),
            )
            .correlate_except(child)
            .scalar_subquery()
        )


WORK_HIERARCHY = Hierarchy(Base.metadata.tables["work_items"], "parent_id", "position")
COLLECTION_HIERARCHY = Hierarchy(
    Base.metadata.tables["collections"], "parent_collection_id", "name"
)


def item_id(walk: CTE) -> ColumnElement[UUID]:
    return cast(ColumnElement[UUID], walk.c.id)
