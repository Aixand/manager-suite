from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from work_manager.application.queries import Page, PageQuery
from work_manager.core.history import RevisionKind
from work_manager.core.productivity import ProductivityRecord
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.productivity_models import ProductivityRow


@dataclass(slots=True)
class ProductivityRepository:
    _session: Session
    _writes: HistoryWrites

    def productivity_get(
        self, scope: UUID, target: ResourceRef
    ) -> ProductivityRecord | None:
        row = self._session.scalar(
            select(ProductivityRow).where(
                ProductivityRow.workspace_id == scope,
                ProductivityRow.kind == target.kind.value,
                ProductivityRow.id == target.id,
            )
        )
        return row.to_domain() if row is not None else None

    def productivity_by_key(
        self, scope: UUID, kind: ResourceKind, key: str
    ) -> ProductivityRecord | None:
        row = self._session.scalar(
            select(ProductivityRow).where(
                ProductivityRow.workspace_id == scope,
                ProductivityRow.kind == kind.value,
                ProductivityRow.key == key,
            )
        )
        return row.to_domain() if row is not None else None

    def productivity_list(
        self,
        scope: UUID,
        kind: ResourceKind,
        page: PageQuery,
        *,
        state: str | None = None,
        parent: ResourceRef | None = None,
        scheduled_from: datetime | None = None,
        scheduled_until: datetime | None = None,
    ) -> Page[ProductivityRecord]:
        table = ProductivityRow
        statement = select(table).where(
            table.workspace_id == scope, table.kind == kind.value
        )
        if state is not None:
            statement = statement.where(table.state == state)
        if parent is not None:
            statement = statement.where(
                table.parent_kind == parent.kind.value, table.parent_id == parent.id
            )
        if scheduled_from is not None:
            statement = statement.where(table.scheduled_for >= scheduled_from)
        if scheduled_until is not None:
            statement = statement.where(table.scheduled_for <= scheduled_until)
        total = (
            self._session.scalar(select(func.count()).select_from(statement.subquery()))
            or 0
        )
        primary = (
            table.scheduled_for
            if kind is ResourceKind.RECURRENCE_OCCURRENCE
            else table.updated_at
        )
        rows = self._session.scalars(
            statement.order_by(primary.desc(), table.id)
            .limit(page.limit)
            .offset(page.offset)
        )
        return Page([row.to_domain() for row in rows], total, page.limit, page.offset)

    def productivity_add(
        self, value: ProductivityRecord, *, track_history: bool = True
    ) -> None:
        self._session.add(
            ProductivityRow(
                id=value.target.id,
                workspace_id=value.workspace_id,
                kind=value.target.kind.value,
                name=value.name,
                state=value.state,
                key=value.key,
                created_by=value.created_by,
                created_at=value.created_at,
                updated_at=value.updated_at,
                version=value.version,
                content_revision=value.content_revision,
                parent_kind=value.parent.kind.value if value.parent else None,
                parent_id=value.parent.id if value.parent else None,
                parent_revision_kind=RevisionKind.DOMAIN_BASELINE.value
                if value.parent_revision is not None
                else None,
                parent_revision=value.parent_revision,
                scheduled_for=value.scheduled_for,
                correlation_id=value.correlation_id,
                payload=value.payload,
            )
        )
        self._session.flush()
        if track_history:
            self._writes.stage_productivity_snapshot(value.snapshot(), value.payload)

    def productivity_save(self, value: ProductivityRecord, expected: int) -> bool:
        table = ProductivityRow
        changed = self._session.scalar(
            update(table)
            .where(
                table.workspace_id == value.workspace_id,
                table.kind == value.target.kind.value,
                table.id == value.target.id,
                table.version == expected,
            )
            .values(
                name=value.name,
                state=value.state,
                updated_at=value.updated_at,
                version=value.version,
                content_revision=value.content_revision,
                parent_kind=value.parent.kind.value if value.parent else None,
                parent_id=value.parent.id if value.parent else None,
                parent_revision_kind=RevisionKind.DOMAIN_BASELINE.value
                if value.parent_revision is not None
                else None,
                parent_revision=value.parent_revision,
                payload=value.payload,
            )
            .returning(table.id)
        )
        if changed is not None:
            self._writes.stage_productivity_snapshot(value.snapshot(), value.payload)
        return changed is not None

    def productivity_operation_id(self) -> UUID | None:
        return self._writes.operation_id

    def productivity_activity_count(self) -> int:
        return self._writes.activity_count
