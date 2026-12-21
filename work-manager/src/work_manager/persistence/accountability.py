from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Select, delete, or_, select, update
from sqlalchemy.orm import Session

from work_manager.application.queries import (
    ActorQuery,
    AssignmentQuery,
    Page,
    PageQuery,
    SortDirection,
    SortField,
)
from work_manager.core.accountability import (
    Assignment,
    AssignmentRole,
    AssignmentState,
    ExternalIdentity,
)
from work_manager.core.shared import ActivityEvent, Actor, ResourceKind
from work_manager.persistence.accountability_views import available_actor_ids
from work_manager.persistence.hierarchy import WORK_HIERARCHY
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.models import (
    ActivityRow,
    ActorRow,
    AssignmentRow,
    DefaultsRow,
    ExternalIdentityRow,
)
from work_manager.persistence.shared import ReadScope, fetch_page


@dataclass(slots=True)
class AccountabilityRepository:
    _session: Session
    _writes: HistoryWrites
    _scope: ReadScope

    def actor_by_key(self, scope: UUID, key: str) -> Actor | None:
        row = self._session.scalar(
            select(ActorRow).where(ActorRow.workspace_id == scope, ActorRow.key == key)
        )
        return row.to_domain() if row is not None else None

    def actors_by_id(
        self, scope: UUID, identifiers: tuple[UUID, ...]
    ) -> dict[UUID, Actor]:
        if not identifiers:
            return {}
        rows = self._session.scalars(
            select(ActorRow).where(
                ActorRow.workspace_id == scope,
                ActorRow.id.in_(identifiers),
            )
        )
        return {row.id: row.to_domain() for row in rows}

    def list_actors(self, scope: UUID, query: ActorQuery) -> Page[Actor]:
        statement = select(ActorRow).where(ActorRow.workspace_id == scope)
        if query.key is not None:
            statement = statement.where(ActorRow.key == query.key)
        if query.kind is not None:
            statement = statement.where(ActorRow.kind == query.kind.value)
        if query.active is not None:
            statement = statement.where(ActorRow.active.is_(query.active))
        if not self._scope.allows_history:
            statement = statement.where(ActorRow.active.is_(True))
        field = {
            SortField.CREATED_AT: ActorRow.created_at,
            SortField.UPDATED_AT: ActorRow.updated_at,
            SortField.NAME: ActorRow.name,
        }[query.sort]
        order = field.asc() if query.direction is SortDirection.ASC else field.desc()
        return fetch_page(
            self._session,
            statement.order_by(order, ActorRow.id),
            query,
            ActorRow.to_domain,
        )

    def save_actor(self, actor: Actor, expected_version: int) -> bool:
        statement = (
            update(ActorRow)
            .where(
                ActorRow.workspace_id == actor.workspace_id,
                ActorRow.id == actor.id,
                ActorRow.version == expected_version,
            )
            .values(
                name=actor.name.value,
                description=actor.description,
                properties=actor.metadata,
                active=actor.active,
                updated_at=actor.updated_at,
                version=actor.version,
            )
            .returning(ActorRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, actor)

    def save_system_actor(self, scope: UUID, actor_id: UUID) -> None:
        self._session.execute(
            update(DefaultsRow)
            .where(
                DefaultsRow.workspace_id == scope,
            )
            .values(system_actor_id=actor_id)
        )

    def external_identity(
        self, scope: UUID, namespace: str, external_id: str
    ) -> ExternalIdentity | None:
        row = self._session.get(ExternalIdentityRow, (scope, namespace, external_id))
        return row.to_domain() if row is not None else None

    def list_external_identities(
        self, scope: UUID, actor_id: UUID, query: PageQuery
    ) -> Page[ExternalIdentity]:
        statement = (
            select(ExternalIdentityRow)
            .where(
                ExternalIdentityRow.workspace_id == scope,
                ExternalIdentityRow.actor_id == actor_id,
            )
            .order_by(ExternalIdentityRow.namespace, ExternalIdentityRow.external_id)
        )
        return fetch_page(
            self._session, statement, query, ExternalIdentityRow.to_domain
        )

    def add_external_identity(self, value: ExternalIdentity) -> None:
        self._session.add(
            ExternalIdentityRow(
                workspace_id=value.workspace_id,
                actor_id=value.actor_id,
                namespace=value.namespace,
                external_id=value.external_id,
            )
        )
        self._session.flush()

    def remove_external_identity(self, value: ExternalIdentity) -> None:
        self._session.execute(
            delete(ExternalIdentityRow).where(
                ExternalIdentityRow.workspace_id == value.workspace_id,
                ExternalIdentityRow.actor_id == value.actor_id,
                ExternalIdentityRow.namespace == value.namespace,
                ExternalIdentityRow.external_id == value.external_id,
            )
        )

    def add_assignment(self, value: Assignment) -> None:
        self._session.add(
            AssignmentRow(
                id=value.id,
                workspace_id=value.workspace_id,
                work_item_id=value.work_item_id,
                actor_id=value.actor_id,
                role=value.role.value,
                created_by=value.created_by,
                created_at=value.created_at,
                updated_at=value.updated_at,
                version=value.version,
                delegated_from_assignment_id=value.delegated_from_assignment_id,
                properties=value.metadata,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(value)

    def save_assignment(self, value: Assignment, expected_version: int) -> bool:
        statement = (
            update(AssignmentRow)
            .where(
                AssignmentRow.workspace_id == value.workspace_id,
                AssignmentRow.id == value.id,
                AssignmentRow.version == expected_version,
            )
            .values(
                properties=value.metadata,
                updated_at=value.updated_at,
                version=value.version,
                ended_at=value.ended_at,
                ended_by=value.ended_by,
                end_reason=value.end_reason,
            )
            .returning(AssignmentRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, value)

    def get_assignment(self, scope: UUID, assignment_id: UUID) -> Assignment | None:
        row = self._session.scalar(
            select(AssignmentRow).where(
                AssignmentRow.workspace_id == scope,
                AssignmentRow.id == assignment_id,
            )
        )
        return row.to_domain() if row is not None else None

    def active_assignment(
        self,
        scope: UUID,
        work_item_id: UUID,
        role: AssignmentRole,
        actor_id: UUID | None,
    ) -> Assignment | None:
        query = AssignmentQuery(work_item_id=work_item_id, role=role, actor_id=actor_id)
        row = self._session.scalar(self._assignment_rows(scope, query).limit(1))
        return row.to_domain() if row is not None else None

    def _assignment_rows(
        self, scope: UUID, query: AssignmentQuery
    ) -> Select[AssignmentRow]:
        statement = select(AssignmentRow).where(AssignmentRow.workspace_id == scope)
        for column, identifier in (
            (AssignmentRow.work_item_id, query.work_item_id),
            (AssignmentRow.actor_id, query.actor_id),
        ):
            if identifier is not None:
                statement = statement.where(column == identifier)
        if query.role is not None:
            statement = statement.where(AssignmentRow.role == query.role.value)
        if query.excluded_roles:
            statement = statement.where(
                AssignmentRow.role.not_in(
                    tuple(role.value for role in query.excluded_roles)
                )
            )
        if query.actor_kind is not None:
            statement = statement.join(
                ActorRow, ActorRow.id == AssignmentRow.actor_id
            ).where(
                ActorRow.workspace_id == scope,
                ActorRow.kind == query.actor_kind.value,
            )
        if query.state is AssignmentState.ACTIVE:
            statement = statement.where(AssignmentRow.ended_at.is_(None))
        elif query.state is AssignmentState.ENDED:
            statement = statement.where(AssignmentRow.ended_at.is_not(None))
        field = {
            SortField.CREATED_AT: AssignmentRow.created_at,
            SortField.UPDATED_AT: AssignmentRow.updated_at,
            SortField.ENDED_AT: AssignmentRow.ended_at,
        }[query.sort]
        order = field.asc() if query.direction is SortDirection.ASC else field.desc()
        return statement.order_by(order.nulls_last(), AssignmentRow.id)

    def list_assignments(self, scope: UUID, query: AssignmentQuery) -> Page[Assignment]:
        statement = self._assignment_rows(scope, query)
        if query.available_only:
            statement = statement.where(
                AssignmentRow.ended_at.is_(None),
                AssignmentRow.actor_id.in_(available_actor_ids(scope)),
                AssignmentRow.work_item_id.in_(WORK_HIERARCHY.available_ids(scope)),
            )
        return fetch_page(self._session, statement, query, AssignmentRow.to_domain)

    def actor_activity(
        self, scope: UUID, actor_id: UUID, query: PageQuery, *, include_targeted: bool
    ) -> Page[ActivityEvent]:
        matches = ActivityRow.actor_id == actor_id
        if include_targeted:
            matches = or_(
                matches,
                (ActivityRow.target_kind == ResourceKind.ACTOR.value)
                & (ActivityRow.target_id == actor_id),
            )
        statement = (
            select(ActivityRow)
            .where(ActivityRow.workspace_id == scope, matches)
            .order_by(
                ActivityRow.occurred_at.desc(),
                ActivityRow.id,
            )
        )
        return fetch_page(self._session, statement, query, ActivityRow.to_domain)

    def assignment_activity(
        self, scope: UUID, assignment_id: UUID, query: PageQuery
    ) -> Page[ActivityEvent]:
        snapshots = ActivityRow.changes["responsibility"]
        identifier = str(assignment_id)
        statement = (
            select(ActivityRow)
            .where(
                ActivityRow.workspace_id == scope,
                or_(
                    (ActivityRow.target_kind == ResourceKind.ASSIGNMENT.value)
                    & (ActivityRow.target_id == assignment_id),
                    snapshots["before"]["id"].as_string() == identifier,
                    snapshots["after"]["id"].as_string() == identifier,
                ),
            )
            .order_by(ActivityRow.occurred_at.desc(), ActivityRow.id)
        )
        return fetch_page(self._session, statement, query, ActivityRow.to_domain)
