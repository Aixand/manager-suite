from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Select, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from work_manager.application.queries import (
    Page,
    PageQuery,
    RelationshipQuery,
    SortDirection,
    SortField,
    Visibility,
    WorkBlockerQuery,
)
from work_manager.core.dependency_graph import RelationshipEdge
from work_manager.core.documents import reference_documents
from work_manager.core.relationships import (
    Relationship,
    RelationshipDirection,
    RelationshipKind,
    WorkBlocker,
)
from work_manager.core.shared import ResourceKind
from work_manager.persistence.hierarchy import COLLECTION_HIERARCHY, WORK_HIERARCHY
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.knowledge_models import KnowledgeRow
from work_manager.persistence.models import (
    RelationshipRow,
    WorkBlockerRow,
    WorkspaceRow,
)
from work_manager.persistence.shared import ReadScope, fetch_page


def work_link_filters(
    link: type[RelationshipRow],
    workspace_id: UUID,
    available_work: Select[UUID] | None,
) -> tuple[ColumnElement[bool], ...]:
    active: tuple[ColumnElement[bool], ...] = (
        link.workspace_id == workspace_id,
        link.deleted_at.is_(None),
    )
    if available_work is not None:
        return (
            *active,
            link.source_id.in_(available_work),
            link.target_id.in_(available_work),
        )
    return active


def available_knowledge_ids(workspace_id: UUID, work: Select[UUID]) -> Select[UUID]:
    collections = COLLECTION_HIERARCHY.available_ids(workspace_id)
    return (
        select(KnowledgeRow.id)
        .where(
            KnowledgeRow.workspace_id == workspace_id,
            KnowledgeRow.deleted_at.is_(None),
            KnowledgeRow.archived_at.is_(None),
            or_(
                KnowledgeRow.work_item_id.is_(None), KnowledgeRow.work_item_id.in_(work)
            ),
            or_(
                KnowledgeRow.collection_id.is_(None),
                KnowledgeRow.collection_id.in_(collections),
            ),
            select(WorkspaceRow.id)
            .where(WorkspaceRow.id == workspace_id, WorkspaceRow.archived_at.is_(None))
            .exists(),
        )
        .correlate(None)
    )


@dataclass(slots=True)
class RelationshipRepository:
    _session: Session
    _writes: HistoryWrites
    _scope: ReadScope

    def relationship_rows(
        self,
        workspace_id: UUID,
        query: RelationshipQuery,
    ) -> Select[RelationshipRow]:
        statement = select(RelationshipRow).where(
            RelationshipRow.workspace_id == workspace_id
        )
        if query.available_only:
            work = WORK_HIERARCHY.available_ids(workspace_id)
            knowledge = available_knowledge_ids(workspace_id, work)
            for kind, identifier in (
                (RelationshipRow.source_kind, RelationshipRow.source_id),
                (RelationshipRow.target_kind, RelationshipRow.target_id),
            ):
                statement = statement.where(
                    or_(
                        (kind == ResourceKind.WORK_ITEM.value) & identifier.in_(work),
                        (kind == ResourceKind.KNOWLEDGE_RECORD.value)
                        & identifier.in_(knowledge),
                    )
                )
        if query.kind is not None:
            statement = statement.where(RelationshipRow.kind == query.kind.value)
        if query.source_id is not None:
            statement = statement.where(RelationshipRow.source_id == query.source_id)
        if query.target_id is not None:
            statement = statement.where(RelationshipRow.target_id == query.target_id)
        if query.work_pair_only:
            statement = statement.where(
                RelationshipRow.source_kind == ResourceKind.WORK_ITEM.value,
                RelationshipRow.target_kind == ResourceKind.WORK_ITEM.value,
            )
        if query.source_kind is not None:
            statement = statement.where(
                RelationshipRow.source_kind == query.source_kind.value
            )
        if query.target_kind is not None:
            statement = statement.where(
                RelationshipRow.target_kind == query.target_kind.value
            )
        for resource_kind, identifier in (
            (ResourceKind.WORK_ITEM, query.work_item_id),
            (ResourceKind.KNOWLEDGE_RECORD, query.knowledge_record_id),
        ):
            if identifier is None:
                continue
            source = (RelationshipRow.source_id == identifier) & (
                RelationshipRow.source_kind == resource_kind.value
            )
            target = (RelationshipRow.target_id == identifier) & (
                RelationshipRow.target_kind == resource_kind.value
            )
            symmetric = RelationshipRow.kind == RelationshipKind.RELATES_TO.value
            if query.direction is RelationshipDirection.OUTGOING:
                condition = source | (target & symmetric)
            elif query.direction is RelationshipDirection.INCOMING:
                condition = target | (source & symmetric)
            else:
                condition = or_(source, target)
            statement = statement.where(condition)
        if query.removal_state is Visibility.ACTIVE:
            statement = statement.where(RelationshipRow.deleted_at.is_(None))
        elif query.removal_state is Visibility.ONLY:
            statement = statement.where(RelationshipRow.deleted_at.is_not(None))
        order = (
            RelationshipRow.updated_at
            if query.sort is SortField.UPDATED_AT
            else RelationshipRow.created_at
        )
        return statement.order_by(
            order.asc() if query.sort_direction is SortDirection.ASC else order.desc(),
            RelationshipRow.id,
        )

    def list_relationships(
        self,
        workspace_id: UUID,
        query: RelationshipQuery,
    ) -> Page[Relationship]:
        return fetch_page(
            self._session,
            self.relationship_rows(workspace_id, query),
            query,
            RelationshipRow.to_domain,
        )

    @contextmanager
    def scan_relationships(
        self, workspace_id: UUID, query: RelationshipQuery
    ) -> Generator[Iterator[Relationship]]:
        statement = self.relationship_rows(workspace_id, query).execution_options(
            yield_per=128
        )
        with closing(self._session.scalars(statement)) as rows:
            yield (row.to_domain() for row in rows)

    def get_relationship(
        self, workspace_id: UUID, relationship_id: UUID
    ) -> Relationship | None:
        row = self._session.scalar(
            select(RelationshipRow).where(
                RelationshipRow.workspace_id == workspace_id,
                RelationshipRow.id == relationship_id,
            )
        )
        return row.to_domain() if row is not None else None

    def relationship_pair(
        self,
        workspace_id: UUID,
        kind: RelationshipKind,
        source_id: UUID,
        target_id: UUID,
        *,
        source_kind: ResourceKind = ResourceKind.WORK_ITEM,
        target_kind: ResourceKind = ResourceKind.WORK_ITEM,
    ) -> Relationship | None:
        statement = (
            select(RelationshipRow)
            .where(
                RelationshipRow.workspace_id == workspace_id,
                RelationshipRow.kind == kind.value,
                RelationshipRow.source_id == source_id,
                RelationshipRow.target_id == target_id,
                RelationshipRow.source_kind == source_kind.value,
                RelationshipRow.target_kind == target_kind.value,
            )
            .order_by(
                RelationshipRow.deleted_at.is_not(None),
                RelationshipRow.created_at,
                RelationshipRow.id,
            )
            .limit(1)
        )
        row = self._session.scalar(statement)
        return row.to_domain() if row is not None else None

    def intake_relationship(
        self,
        workspace_id: UUID,
        item_id: UUID,
        kind: RelationshipKind,
        *,
        incoming: bool = False,
    ) -> Relationship | None:
        query = RelationshipQuery(
            kind=kind,
            work_item_id=item_id,
            work_pair_only=True,
            direction=RelationshipDirection.INCOMING
            if incoming
            else RelationshipDirection.OUTGOING,
        )
        row = self._session.scalar(self.relationship_rows(workspace_id, query).limit(1))
        return row.to_domain() if row is not None else None

    def list_intake_relationships(
        self,
        workspace_id: UUID,
        item_id: UUID,
        kind: RelationshipKind,
        query: PageQuery,
        *,
        incoming: bool = False,
        include_removed: bool = False,
    ) -> Page[Relationship]:
        return self.list_relationships(
            workspace_id,
            RelationshipQuery(
                kind=kind,
                work_item_id=item_id,
                work_pair_only=True,
                direction=RelationshipDirection.INCOMING
                if incoming
                else RelationshipDirection.OUTGOING,
                removal_state=Visibility.ANY if include_removed else Visibility.ACTIVE,
                offset=query.offset,
                limit=query.limit,
            ),
        )

    def relationship_edges(
        self, workspace_id: UUID, kind: RelationshipKind
    ) -> list[RelationshipEdge]:
        statement = (
            select(
                RelationshipRow.id, RelationshipRow.source_id, RelationshipRow.target_id
            )
            .where(
                RelationshipRow.workspace_id == workspace_id,
                RelationshipRow.kind == kind.value,
                RelationshipRow.source_kind == ResourceKind.WORK_ITEM.value,
                RelationshipRow.target_kind == ResourceKind.WORK_ITEM.value,
                RelationshipRow.deleted_at.is_(None),
            )
            .order_by(
                RelationshipRow.source_id, RelationshipRow.target_id, RelationshipRow.id
            )
        )
        return [
            RelationshipEdge(identifier, source, target)
            for identifier, source, target in self._session.execute(statement)
        ]

    def add_relationship(self, relationship: Relationship) -> None:
        self._session.add(
            RelationshipRow(
                id=relationship.id,
                workspace_id=relationship.workspace_id,
                kind=relationship.kind.value,
                source_id=relationship.source.id,
                target_id=relationship.target.id,
                source_kind=relationship.source.kind.value,
                target_kind=relationship.target.kind.value,
                created_at=relationship.created_at,
                updated_at=relationship.updated_at,
                created_by=relationship.created_by,
                description=relationship.description,
                properties=relationship.metadata,
                version=relationship.version,
                deleted_at=relationship.deleted_at,
                reason=relationship.reason,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(relationship)

    def save_relationship(
        self, relationship: Relationship, expected_version: int
    ) -> bool:
        statement = (
            update(RelationshipRow)
            .where(
                RelationshipRow.workspace_id == relationship.workspace_id,
                RelationshipRow.id == relationship.id,
                RelationshipRow.version == expected_version,
            )
            .values(
                updated_at=relationship.updated_at,
                version=relationship.version,
                deleted_at=relationship.deleted_at,
                description=relationship.description,
                properties=relationship.metadata,
                reason=relationship.reason,
            )
            .returning(RelationshipRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, relationship)

    def add_work_blocker(self, blocker: WorkBlocker) -> None:
        self._session.add(
            WorkBlockerRow(
                id=blocker.id,
                workspace_id=blocker.workspace_id,
                work_item_id=blocker.work_item_id,
                title=blocker.title.value,
                description=blocker.description,
                blocker_references=reference_documents(blocker.references),
                created_by=blocker.created_by,
                created_at=blocker.created_at,
                updated_at=blocker.updated_at,
                version=blocker.version,
                resolved_at=blocker.resolved_at,
                resolved_by=blocker.resolved_by,
                resolution_reason=blocker.resolution_reason,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(blocker)

    def get_work_blocker(
        self, workspace_id: UUID, blocker_id: UUID
    ) -> WorkBlocker | None:
        row = self._session.scalar(
            select(WorkBlockerRow).where(
                WorkBlockerRow.workspace_id == workspace_id,
                WorkBlockerRow.id == blocker_id,
            )
        )
        return row.to_domain() if row is not None else None

    def list_work_blockers(
        self, workspace_id: UUID, query: WorkBlockerQuery
    ) -> Page[WorkBlocker]:
        statement = select(WorkBlockerRow).where(
            WorkBlockerRow.workspace_id == workspace_id
        )
        if query.work_item_id is not None:
            statement = statement.where(
                WorkBlockerRow.work_item_id == query.work_item_id
            )
        if query.resolution_state is Visibility.ACTIVE:
            statement = statement.where(WorkBlockerRow.resolved_at.is_(None))
        elif query.resolution_state is Visibility.ONLY:
            statement = statement.where(WorkBlockerRow.resolved_at.is_not(None))
        statement = statement.order_by(
            WorkBlockerRow.created_at.desc(), WorkBlockerRow.id
        )
        return fetch_page(self._session, statement, query, WorkBlockerRow.to_domain)

    def save_work_blocker(self, blocker: WorkBlocker, expected_version: int) -> bool:
        statement = (
            update(WorkBlockerRow)
            .where(
                WorkBlockerRow.workspace_id == blocker.workspace_id,
                WorkBlockerRow.id == blocker.id,
                WorkBlockerRow.version == expected_version,
            )
            .values(
                updated_at=blocker.updated_at,
                version=blocker.version,
                title=blocker.title.value,
                description=blocker.description,
                blocker_references=reference_documents(blocker.references),
                resolved_at=blocker.resolved_at,
                resolved_by=blocker.resolved_by,
                resolution_reason=blocker.resolution_reason,
            )
            .returning(WorkBlockerRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, blocker)
