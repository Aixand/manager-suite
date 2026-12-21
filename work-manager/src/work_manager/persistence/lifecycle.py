from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Select, select, update
from sqlalchemy.orm import Session

from work_manager.application.queries import Page, PageQuery
from work_manager.core.lifecycle import (
    LIFECYCLE_EVENTS,
    LifecycleConfiguration,
    StatusTransition,
)
from work_manager.core.shared import ActivityEvent, ResourceKind
from work_manager.core.work import StatusDefinition
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.models import (
    ActivityRow,
    DefaultsRow,
    StatusRow,
    StatusTransitionRow,
    WorkspaceLifecycleRow,
    WorkspaceRow,
)
from work_manager.persistence.shared import fetch_page


@dataclass(slots=True)
class LifecycleRepository:
    _session: Session
    _writes: HistoryWrites

    def add_status(self, status: StatusDefinition) -> None:
        self._session.add(
            StatusRow(
                id=status.id,
                workspace_id=status.workspace_id,
                key=status.key,
                name=status.name,
                category=status.category.value,
                active=status.active,
                description=status.description,
                position=status.position,
                color=status.color,
                properties=status.metadata,
                version=status.version,
                created_at=status.created_at,
                updated_at=status.updated_at,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(status)

    def list_statuses(self, workspace_id: UUID) -> list[StatusDefinition]:
        statement = (
            select(StatusRow)
            .where(StatusRow.workspace_id == workspace_id)
            .order_by(StatusRow.position, StatusRow.key, StatusRow.id)
        )
        return [row.to_domain() for row in self._session.scalars(statement)]

    def get_status(
        self, workspace_id: UUID, status_id: UUID
    ) -> StatusDefinition | None:
        statement = select(StatusRow).where(
            StatusRow.workspace_id == workspace_id, StatusRow.id == status_id
        )
        row = self._session.scalar(statement)
        return row.to_domain() if row is not None else None

    def status_by_key(self, workspace_id: UUID, key: str) -> StatusDefinition | None:
        statement = select(StatusRow).where(
            StatusRow.workspace_id == workspace_id, StatusRow.key == key
        )
        row = self._session.scalar(statement)
        return row.to_domain() if row is not None else None

    def save_status(self, status: StatusDefinition, expected_version: int) -> bool:
        statement = (
            update(StatusRow)
            .where(
                StatusRow.workspace_id == status.workspace_id,
                StatusRow.id == status.id,
                StatusRow.version == expected_version,
            )
            .values(
                name=status.name,
                description=status.description,
                position=status.position,
                color=status.color,
                properties=status.metadata,
                active=status.active,
                version=status.version,
                updated_at=status.updated_at,
            )
            .returning(StatusRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, status)

    def add_lifecycle_config(self, config: LifecycleConfiguration) -> None:
        defaults = config.defaults
        self._session.add(
            WorkspaceLifecycleRow(
                workspace_id=config.workspace_id,
                mode=config.mode.value,
                start_status_id=defaults.start_status_id,
                pause_status_id=defaults.pause_status_id,
                resume_status_id=defaults.resume_status_id,
                completion_status_id=defaults.completion_status_id,
                cancellation_status_id=defaults.cancellation_status_id,
                reopen_status_id=defaults.reopen_status_id,
            )
        )
        self._session.flush()

    def get_lifecycle_config(self, workspace_id: UUID) -> LifecycleConfiguration | None:
        statement = (
            select(WorkspaceLifecycleRow, DefaultsRow.status_id, WorkspaceRow.version)
            .join(
                DefaultsRow,
                DefaultsRow.workspace_id == WorkspaceLifecycleRow.workspace_id,
            )
            .join(WorkspaceRow, WorkspaceRow.id == WorkspaceLifecycleRow.workspace_id)
            .where(WorkspaceLifecycleRow.workspace_id == workspace_id)
        )
        row = self._session.execute(statement).one_or_none()
        if row is None:
            return None
        config, initial, version = row
        return config.to_domain(initial, version)

    def save_lifecycle_config(self, config: LifecycleConfiguration) -> None:
        defaults = config.defaults
        self._session.execute(
            update(WorkspaceLifecycleRow)
            .where(WorkspaceLifecycleRow.workspace_id == config.workspace_id)
            .values(
                mode=config.mode.value,
                start_status_id=defaults.start_status_id,
                pause_status_id=defaults.pause_status_id,
                resume_status_id=defaults.resume_status_id,
                completion_status_id=defaults.completion_status_id,
                cancellation_status_id=defaults.cancellation_status_id,
                reopen_status_id=defaults.reopen_status_id,
            )
        )
        self._session.execute(
            update(DefaultsRow)
            .where(DefaultsRow.workspace_id == config.workspace_id)
            .values(status_id=defaults.initial_status_id)
        )

    def add_transition(self, rule: StatusTransition) -> None:
        self._session.add(
            StatusTransitionRow(
                id=rule.id,
                workspace_id=rule.workspace_id,
                from_status_id=rule.from_status_id,
                to_status_id=rule.to_status_id,
                name=rule.name,
                description=rule.description,
                active=rule.active,
                reason_required=rule.reason_required,
                version=rule.version,
                created_at=rule.created_at,
                updated_at=rule.updated_at,
                removed_at=rule.removed_at,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(rule)

    def get_transition(
        self, workspace_id: UUID, transition_id: UUID
    ) -> StatusTransition | None:
        row = self._session.scalar(
            select(StatusTransitionRow).where(
                StatusTransitionRow.workspace_id == workspace_id,
                StatusTransitionRow.id == transition_id,
            )
        )
        return row.to_domain() if row is not None else None

    def save_transition(self, rule: StatusTransition, expected_version: int) -> bool:
        statement = (
            update(StatusTransitionRow)
            .where(
                StatusTransitionRow.workspace_id == rule.workspace_id,
                StatusTransitionRow.id == rule.id,
                StatusTransitionRow.version == expected_version,
            )
            .values(
                name=rule.name,
                description=rule.description,
                active=rule.active,
                reason_required=rule.reason_required,
                version=rule.version,
                updated_at=rule.updated_at,
                removed_at=rule.removed_at,
            )
            .returning(StatusTransitionRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, rule)

    def _transitions(
        self,
        workspace_id: UUID,
        source_id: UUID | None,
        target_id: UUID | None,
        *,
        include_inactive: bool,
        include_removed: bool,
    ) -> Select[StatusTransitionRow]:
        statement = select(StatusTransitionRow).where(
            StatusTransitionRow.workspace_id == workspace_id
        )
        if source_id is not None:
            statement = statement.where(StatusTransitionRow.from_status_id == source_id)
        if target_id is not None:
            statement = statement.where(StatusTransitionRow.to_status_id == target_id)
        if not include_inactive:
            statement = statement.where(StatusTransitionRow.active.is_(True))
        if not include_removed:
            statement = statement.where(StatusTransitionRow.removed_at.is_(None))
        return statement.order_by(
            StatusTransitionRow.created_at, StatusTransitionRow.id
        )

    def list_transitions(
        self,
        workspace_id: UUID,
        query: PageQuery,
        source_id: UUID | None,
        target_id: UUID | None,
        *,
        include_inactive: bool,
        include_removed: bool,
    ) -> Page[StatusTransition]:
        statement = self._transitions(
            workspace_id,
            source_id,
            target_id,
            include_inactive=include_inactive,
            include_removed=include_removed,
        )
        return fetch_page(
            self._session, statement, query, StatusTransitionRow.to_domain
        )

    def active_transitions(
        self, workspace_id: UUID, source_id: UUID, target_id: UUID | None = None
    ) -> list[StatusTransition]:
        statement = self._transitions(
            workspace_id,
            source_id,
            target_id,
            include_inactive=False,
            include_removed=False,
        )
        return [row.to_domain() for row in self._session.scalars(statement)]

    def lifecycle_events(
        self, workspace_id: UUID, item_id: UUID, query: PageQuery, *, descending: bool
    ) -> Page[ActivityEvent]:
        statement = select(ActivityRow).where(
            ActivityRow.workspace_id == workspace_id,
            ActivityRow.target_kind == ResourceKind.WORK_ITEM.value,
            ActivityRow.target_id == item_id,
            ActivityRow.event_type.in_(
                tuple(event.value for event in LIFECYCLE_EVENTS)
            ),
        )
        version = ActivityRow.changes["lifecycle"]["version"].as_integer()
        columns = (ActivityRow.occurred_at, version, ActivityRow.id)
        order = [column.desc() if descending else column.asc() for column in columns]
        return fetch_page(
            self._session, statement.order_by(*order), query, ActivityRow.to_domain
        )
