from collections import Counter
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import cast
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Select, case, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql import ColumnElement
from typing_extensions import TypedDict

from work_manager.application.access import RequestContext, VerifiedCaller
from work_manager.application.ports import CreationKey, CreationResult
from work_manager.application.queries import (
    AccountabilityQuery,
    HierarchyPage,
    LeafKind,
    Page,
    PageQuery,
    ResourceQuery,
    SortDirection,
    SortField,
    TemporalEvaluation,
    Visibility,
    WorkItemQuery,
)
from work_manager.core.accountability import AccountabilityIssue, AncestorResponsibility
from work_manager.core.coordination import DependencySummary
from work_manager.core.documents import provenance_document, reference_documents
from work_manager.core.event_publication import publish_activity
from work_manager.core.events import DomainEvent
from work_manager.core.history import activity_history_document
from work_manager.core.intake import IntakeSummary
from work_manager.core.lifecycle import LifecycleSummary
from work_manager.core.planning import (
    CalendarEntry,
    CalendarEventKind,
    Planning,
    PlanningConflict,
    TimelineEntry,
)
from work_manager.core.planning_metrics import PlanningSample
from work_manager.core.productivity import PRODUCTIVITY_KINDS
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    Actor,
    ResourceKind,
    ResourceRef,
    Workspace,
    WorkspaceDefaults,
)
from work_manager.core.work import (
    Disposition,
    Maturity,
    Origin,
    StatusCategory,
    WorkItem,
    WorkType,
)
from work_manager.core.workload import WorkloadSample
from work_manager.persistence.access_models import OperationAttributionRow
from work_manager.persistence.access_repository import AccessRepository
from work_manager.persistence.accountability import AccountabilityRepository
from work_manager.persistence.accountability_views import (
    accountability_issues,
    affected_resources,
    ancestor_responsibilities,
    filter_assignments,
    workload_rows,
)
from work_manager.persistence.dependencies import (
    DependencyRepository,
    dependency_predicates,
    filter_coordination,
)
from work_manager.persistence.discovery import DiscoveryRepository
from work_manager.persistence.errors import storage_error
from work_manager.persistence.events import EventRepository
from work_manager.persistence.hierarchy import (
    COLLECTION_HIERARCHY,
    WORK_HIERARCHY,
    item_id,
)
from work_manager.persistence.history_reads import HistoryReads
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.knowledge import KnowledgeRepository
from work_manager.persistence.lifecycle import LifecycleRepository
from work_manager.persistence.models import (
    ActivityRow,
    ActorRow,
    CollectionRow,
    CreationRow,
    DefaultsRow,
    InstallationRow,
    MembershipRow,
    StatusRow,
    WorkItemRow,
    WorkspaceRow,
    WorkTypeRow,
)
from work_manager.persistence.organization import OrganizationRepository
from work_manager.persistence.outcomes import OutcomeRepository
from work_manager.persistence.planning import filter_planning, planning_order
from work_manager.persistence.planning_views import (
    calendar_entries,
    planning_conflicts,
    planning_samples,
    timeline_entries,
)
from work_manager.persistence.portability_catalog import PortabilityCatalogRepository
from work_manager.persistence.productivity import ProductivityRepository
from work_manager.persistence.relationships import RelationshipRepository
from work_manager.persistence.shared import ReadScope, fetch_page


def _visibility(
    column: InstrumentedAttribute[datetime | None], state: Visibility
) -> tuple[ColumnElement[bool], ...]:
    if state is Visibility.ANY:
        return ()
    if state is Visibility.ONLY:
        return (column.is_not(None),)
    return (column.is_(None),)


class _PlanningColumns(TypedDict):
    priority: str
    planned_start_at: datetime | None
    planned_end_at: datetime | None
    due_at: datetime | None
    estimated_minutes: int | None
    actual_minutes: int | None
    progress_percent: int | None
    progress_reported_at: datetime | None
    progress_reported_by: UUID | None
    progress_note: str | None


def _planning_columns(item: WorkItem) -> _PlanningColumns:
    planning = item.planning or Planning()
    progress = item.progress
    return {
        "priority": planning.priority.value,
        "planned_start_at": planning.planned_start_at,
        "planned_end_at": planning.planned_end_at,
        "due_at": planning.due_at,
        "estimated_minutes": planning.estimated_minutes,
        "actual_minutes": planning.actual_minutes,
        "progress_percent": progress.percent if progress else None,
        "progress_reported_at": progress.reported_at if progress else None,
        "progress_reported_by": progress.reported_by if progress else None,
        "progress_note": progress.note if progress else None,
    }


class SqlAlchemyWorkRepository:
    """One transaction, with a fresh history buffer for each public savepoint."""

    @property
    def allows_history(self) -> bool:
        return self._scope.allows_history

    def __init__(self, session: Session) -> None:
        self._session = session
        self._scope = ReadScope()
        self._writes = HistoryWrites(session)
        self._organization = OrganizationRepository(session, self._writes)
        self._lifecycle = LifecycleRepository(session, self._writes)
        self._relationships = RelationshipRepository(session, self._writes, self._scope)
        self._dependencies = DependencyRepository(session)
        self._accountability = AccountabilityRepository(
            session, self._writes, self._scope
        )
        self._knowledge = KnowledgeRepository(
            session, self._writes, self._scope, self._relationships
        )
        self._outcomes = OutcomeRepository(session, self._writes)
        self._productivity = ProductivityRepository(session, self._writes)
        self._reads = HistoryReads(
            session, self._writes, self._outcomes, self._productivity
        )
        self._discovery = DiscoveryRepository(session, self._reads, self._outcomes)
        self._events = EventRepository(session)
        self._portability = PortabilityCatalogRepository(
            session,
            self._writes,
            self._reads,
            self._outcomes,
            self._knowledge,
            self._lifecycle,
            self.add_domain_event,
        )

        # Publish only the aggregate transaction contract. Each operation stays bound
        # to the collaborator that owns its session and dependencies.
        self.assert_history_recorded = self._writes.assert_history_recorded

        self.add_collection = self._organization.add_collection
        self.get_collection = self._organization.get_collection
        self.save_collection = self._organization.save_collection
        self.list_collections = self._organization.list_collections
        self.add_membership = self._organization.add_membership
        self.get_membership = self._organization.get_membership
        self.membership_for = self._organization.membership_for
        self.save_membership = self._organization.save_membership
        self.list_members = self._organization.list_members
        self.effective_archive = self._organization.effective_archive
        self.is_ancestor = self._organization.is_ancestor
        self.has_live_descendants = self._organization.has_live_descendants
        self.last_position = self._organization.last_position
        self.ranked = self._organization.ranked
        self.work_navigation = self._organization.work_navigation
        self.collection_navigation = self._organization.collection_navigation
        self.work_tree_rows = self._organization.work_tree_rows
        self.collection_tree_rows = self._organization.collection_tree_rows

        self.add_status = self._lifecycle.add_status
        self.list_statuses = self._lifecycle.list_statuses
        self.get_status = self._lifecycle.get_status
        self.status_by_key = self._lifecycle.status_by_key
        self.save_status = self._lifecycle.save_status
        self.add_lifecycle_config = self._lifecycle.add_lifecycle_config
        self.get_lifecycle_config = self._lifecycle.get_lifecycle_config
        self.save_lifecycle_config = self._lifecycle.save_lifecycle_config
        self.add_transition = self._lifecycle.add_transition
        self.get_transition = self._lifecycle.get_transition
        self.save_transition = self._lifecycle.save_transition
        self.list_transitions = self._lifecycle.list_transitions
        self.active_transitions = self._lifecycle.active_transitions
        self.lifecycle_events = self._lifecycle.lifecycle_events

        self.list_relationships = self._relationships.list_relationships
        self.scan_relationships = self._relationships.scan_relationships
        self.get_relationship = self._relationships.get_relationship
        self.relationship_pair = self._relationships.relationship_pair
        self.intake_relationship = self._relationships.intake_relationship
        self.list_intake_relationships = self._relationships.list_intake_relationships
        self.relationship_edges = self._relationships.relationship_edges
        self.add_relationship = self._relationships.add_relationship
        self.save_relationship = self._relationships.save_relationship
        self.add_work_blocker = self._relationships.add_work_blocker
        self.get_work_blocker = self._relationships.get_work_blocker
        self.list_work_blockers = self._relationships.list_work_blockers
        self.save_work_blocker = self._relationships.save_work_blocker

        self.prerequisite_issue = self._dependencies.prerequisite_issue
        self.unsatisfied_prerequisite_ids = (
            self._dependencies.unsatisfied_prerequisite_ids
        )
        self.dependency_readiness_for_items = (
            self._dependencies.dependency_readiness_for_items
        )
        self.dependency_counts = self._dependencies.dependency_counts
        self.prerequisite_issue_counts = self._dependencies.prerequisite_issue_counts
        self.list_dependency_details = self._dependencies.list_dependency_details

        self.actor_by_key = self._accountability.actor_by_key
        self.actors_by_id = self._accountability.actors_by_id
        self.list_actors = self._accountability.list_actors
        self.save_actor = self._accountability.save_actor
        self.save_system_actor = self._accountability.save_system_actor
        self.external_identity = self._accountability.external_identity
        self.list_external_identities = self._accountability.list_external_identities
        self.add_external_identity = self._accountability.add_external_identity
        self.remove_external_identity = self._accountability.remove_external_identity
        self.add_assignment = self._accountability.add_assignment
        self.save_assignment = self._accountability.save_assignment
        self.get_assignment = self._accountability.get_assignment
        self.active_assignment = self._accountability.active_assignment
        self.list_assignments = self._accountability.list_assignments
        self.actor_activity = self._accountability.actor_activity
        self.assignment_activity = self._accountability.assignment_activity

        self.add_knowledge = self._knowledge.add_knowledge
        self.get_knowledge = self._knowledge.get_knowledge
        self.save_knowledge = self._knowledge.save_knowledge
        self.list_knowledge = self._knowledge.list_knowledge
        self.add_decision_revision = self._knowledge.add_decision_revision
        self.get_decision_revision = self._knowledge.get_decision_revision
        self.list_decision_revisions = self._knowledge.list_decision_revisions
        self.applicable_knowledge = self._knowledge.applicable_knowledge
        self.knowledge_summary = self._knowledge.knowledge_summary
        self.knowledge_related_work = self._knowledge.knowledge_related_work

        self.list_criteria = self._outcomes.list_criteria
        self.active_criteria = self._outcomes.active_criteria
        self.get_criterion = self._outcomes.get_criterion
        self.add_criterion = self._outcomes.add_criterion
        self.save_criterion = self._outcomes.save_criterion
        self.add_baseline = self._outcomes.add_baseline
        self.get_baseline = self._outcomes.get_baseline
        self.list_baselines = self._outcomes.list_baselines
        self.result_sequence = self._outcomes.result_sequence
        self.add_work_result = self._outcomes.add_work_result
        self.get_work_result = self._outcomes.get_work_result
        self.work_result_superseded = self._outcomes.work_result_superseded
        self.list_work_results = self._outcomes.list_work_results
        self.add_evidence = self._outcomes.add_evidence
        self.save_evidence_state = self._outcomes.save_evidence_state
        self.add_evidence_association = self._outcomes.add_evidence_association
        self.get_evidence = self._outcomes.get_evidence
        self.get_evidence_association = self._outcomes.get_evidence_association
        self.evidence_association = self._outcomes.evidence_association
        self.list_evidence = self._outcomes.list_evidence
        self.list_evidence_for_baseline = self._outcomes.list_evidence_for_baseline
        self.add_assessment = self._outcomes.add_assessment
        self.get_assessment = self._outcomes.get_assessment
        self.list_assessments = self._outcomes.list_assessments
        self.latest_assessment = self._outcomes.latest_assessment
        self.latest_work_assessments = self._outcomes.latest_work_assessments
        self.add_acceptance = self._outcomes.add_acceptance
        self.latest_acceptance = self._outcomes.latest_acceptance
        self.list_acceptances = self._outcomes.list_acceptances
        self.assessment_evidence_impact = self._outcomes.assessment_evidence_impact
        self.acceptance_evidence_impact = self._outcomes.acceptance_evidence_impact
        self.work_result_impact = self._outcomes.work_result_impact

        self.productivity_get = self._productivity.productivity_get
        self.productivity_by_key = self._productivity.productivity_by_key
        self.productivity_list = self._productivity.productivity_list
        self.productivity_add = self._productivity.productivity_add
        self.productivity_save = self._productivity.productivity_save
        self.productivity_operation_id = self._productivity.productivity_operation_id
        self.productivity_activity_count = (
            self._productivity.productivity_activity_count
        )

        self.audit_history = self._reads.audit_history
        self.history_storage_bytes = self._reads.history_storage_bytes
        self.history_document = self._reads.history_document
        self.history_neighbors = self._reads.history_neighbors
        self.history_current = self._reads.history_current
        self.history_revision = self._reads.history_revision
        self.history_revisions = self._reads.history_revisions
        self.history_revision_number = self._reads.history_revision_number
        self.history_activity = self._reads.history_activity

        self.discovery_cut = self._discovery.discovery_cut
        self.discovery_candidates = self._discovery.discovery_candidates
        self.discovery_document = self._discovery.discovery_document
        self.discovery_work_documents = self._discovery.discovery_work_documents
        self.history_target_exists = self._discovery.history_target_exists
        self.discovery_label = self._discovery.discovery_label
        self.discovery_label_by_key = self._discovery.discovery_label_by_key
        self.discovery_add_label = self._discovery.discovery_add_label
        self.discovery_save_label = self._discovery.discovery_save_label
        self.discovery_label_link = self._discovery.discovery_label_link
        self.discovery_add_label_link = self._discovery.discovery_add_label_link
        self.discovery_save_label_link = self._discovery.discovery_save_label_link
        self.discovery_label_links = self._discovery.discovery_label_links
        self.scan_label_links = self._discovery.scan_label_links
        self.discovery_active_labels = self._discovery.discovery_active_labels
        self.discovery_search_documents = self._discovery.discovery_search_documents
        self.discovery_index_integrity = self._discovery.discovery_index_integrity
        self.discovery_rebuild_index = self._discovery.discovery_rebuild_index

        self.event_stream = self._events.event_stream
        self.domain_event = self._events.domain_event
        self.event_scan_window = self._events.event_scan_window
        self.scan_domain_events = self._events.scan_domain_events
        self.event_subscription = self._events.event_subscription
        self.event_subscriptions = self._events.event_subscriptions
        self.add_event_subscription = self._events.add_event_subscription
        self.save_event_subscription = self._events.save_event_subscription
        self.event_position = self._events.event_position
        self.save_event_position = self._events.save_event_position
        self.record_subscription_change = self._events.record_subscription_change

        self.seed_portable_history = self._portability.seed_portable_history
        self.hydrate_portable_workspace = self._portability.hydrate_portable_workspace
        self.portability_collisions = self._portability.portability_collisions
        self.add_import_receipt = self._portability.add_import_receipt
        self.import_receipt = self._portability.import_receipt
        self.portability_catalog = self._portability.portability_catalog

    _public_caller: tuple[VerifiedCaller, RequestContext] | None = None
    _attributed_operation: UUID | None = None
    _deadline_check: Callable[[], None] | None = None

    def bind_deadline_check(self, check: Callable[[], None]) -> None:
        self._deadline_check = check

    def check_request_deadline(self) -> None:
        if self._deadline_check is not None:
            self._deadline_check()

    def access_repository(self) -> AccessRepository:
        return AccessRepository(self._session)

    def bind_public_caller(
        self,
        caller: VerifiedCaller,
        request: RequestContext,
        *,
        allow_history: bool,
    ) -> None:
        self._public_caller = caller, request
        self._scope.allows_history = allow_history

    @contextmanager
    def public_write(self) -> Generator["SqlAlchemyWorkRepository", None, None]:
        # The facade can catch a rollback request and return a typed result.
        # A savepoint gives that rollback its own transaction and history state.
        try:
            with self._session.begin_nested():
                repository = SqlAlchemyWorkRepository(self._session)
                repository._public_caller = self._public_caller
                repository._scope.allows_history = self._scope.allows_history
                repository._deadline_check = self._deadline_check
                yield repository
                repository.assert_history_recorded()
        except SQLAlchemyError as exc:
            raise storage_error(exc) from exc

    def _attribute_public_operation(self, operation_id: UUID | None) -> None:
        if (
            self._public_caller is None
            or operation_id is None
            or operation_id == self._attributed_operation
        ):
            return
        caller, request = self._public_caller
        self._session.add(
            OperationAttributionRow(
                operation_id=operation_id,
                principal_id=caller.principal.id,
                credential_id=caller.credential_id,
                request_id=request.request_id,
            )
        )
        self._attributed_operation = operation_id

    def add_domain_event(
        self, event: DomainEvent, activity_id: UUID | None = None
    ) -> None:
        self._events.add_domain_event(event, activity_id)
        self._attribute_public_operation(event.operation_id)

    @contextmanager
    def batch_entry(self) -> Generator[None, None, None]:
        try:
            yield
            self._session.flush()
        except SQLAlchemyError as exc:
            raise storage_error(exc) from exc

    def default_workspace_id(self) -> UUID | None:
        row = self._session.get(InstallationRow, 1)
        return row.default_workspace_id if row is not None else None

    def set_default_workspace(self, workspace_id: UUID) -> None:
        self._session.add(InstallationRow(id=1, default_workspace_id=workspace_id))

    def add_workspace(self, workspace: Workspace) -> None:
        self._session.add(
            WorkspaceRow(
                id=workspace.id,
                name=workspace.name.value,
                description=workspace.description,
                created_at=workspace.created_at,
                updated_at=workspace.updated_at,
                created_by=workspace.created_by,
                version=workspace.version,
                archived_at=workspace.archived_at,
                properties=workspace.metadata,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(workspace)

    def get_workspace(self, workspace_id: UUID) -> Workspace | None:
        row = self._session.get(WorkspaceRow, workspace_id)
        return row.to_domain() if row is not None else None

    def save_workspace(self, workspace: Workspace, expected_version: int) -> bool:
        statement = (
            update(WorkspaceRow)
            .where(
                WorkspaceRow.id == workspace.id,
                WorkspaceRow.version == expected_version,
            )
            .values(
                name=workspace.name.value,
                description=workspace.description,
                properties=workspace.metadata,
                updated_at=workspace.updated_at,
                archived_at=workspace.archived_at,
                version=workspace.version,
            )
            .returning(WorkspaceRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, workspace)

    def list_workspaces(self, query: ResourceQuery) -> Page[Workspace]:
        fields = {
            SortField.CREATED_AT: WorkspaceRow.created_at,
            SortField.UPDATED_AT: WorkspaceRow.updated_at,
            SortField.NAME: WorkspaceRow.name,
        }
        column = fields[query.sort]
        order = column.asc() if query.direction is SortDirection.ASC else column.desc()
        statement = (
            select(WorkspaceRow)
            .where(*_visibility(WorkspaceRow.archived_at, query.archive_state))
            .order_by(order, WorkspaceRow.id)
        )
        return fetch_page(self._session, statement, query, WorkspaceRow.to_domain)

    def add_actor(self, actor: Actor) -> None:
        self._session.add(
            ActorRow(
                id=actor.id,
                workspace_id=actor.workspace_id,
                key=actor.key,
                description=actor.description,
                name=actor.name.value,
                kind=actor.kind.value,
                external_ref=actor.external_ref,
                active=actor.active,
                created_at=actor.created_at,
                updated_at=actor.updated_at,
                version=actor.version,
                properties=actor.metadata,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(actor)

    def get_actor(self, actor_id: UUID) -> Actor | None:
        row = self._session.get(ActorRow, actor_id)
        return row.to_domain() if row is not None else None

    def add_work_type(self, work_type: WorkType) -> None:
        self._session.add(
            WorkTypeRow(
                id=work_type.id,
                workspace_id=work_type.workspace_id,
                key=work_type.key,
                name=work_type.name,
                active=work_type.active,
            )
        )

    def list_work_types(self, workspace_id: UUID) -> list[WorkType]:
        statement = (
            select(WorkTypeRow)
            .where(WorkTypeRow.workspace_id == workspace_id)
            .order_by(WorkTypeRow.key)
        )
        return [row.to_domain() for row in self._session.scalars(statement)]

    def get_work_type(self, workspace_id: UUID, type_id: UUID) -> WorkType | None:
        row = self._session.scalar(
            select(WorkTypeRow).where(
                WorkTypeRow.id == type_id, WorkTypeRow.workspace_id == workspace_id
            )
        )
        return row.to_domain() if row is not None else None

    def work_type_by_key(self, workspace_id: UUID, key: str) -> WorkType | None:
        row = self._session.scalar(
            select(WorkTypeRow).where(
                WorkTypeRow.workspace_id == workspace_id, WorkTypeRow.key == key
            )
        )
        return row.to_domain() if row is not None else None

    def add_defaults(self, defaults: WorkspaceDefaults) -> None:
        self._session.flush()
        self._session.add(
            DefaultsRow(
                workspace_id=defaults.workspace_id,
                system_actor_id=defaults.system_actor_id,
                work_type_id=defaults.work_type_id,
                status_id=defaults.status_id,
            )
        )
        self._session.flush()

    def get_defaults(self, workspace_id: UUID) -> WorkspaceDefaults | None:
        row = self._session.get(DefaultsRow, workspace_id)
        return row.to_domain() if row is not None else None

    def add_work_item(self, item: WorkItem) -> None:
        provenance = provenance_document(item.provenance)
        provenance.pop("source_work_item_id", None)
        provenance.pop("source_actor_id", None)
        provenance.pop("origin", None)
        self._session.add(
            WorkItemRow(
                id=item.id,
                workspace_id=item.workspace_id,
                title=item.title.value,
                type_id=item.type_id,
                status_id=item.status_id,
                created_by=item.created_by,
                created_at=item.created_at,
                updated_at=item.updated_at,
                description=item.description,
                intent=item.intent,
                expected_outcome=item.expected_outcome,
                version=item.version,
                definition_revision=item.definition_revision,
                maturity=item.maturity.value,
                disposition=item.disposition.value,
                parent_id=item.parent_id,
                position=item.position,
                archived_at=item.archived_at,
                deleted_at=item.deleted_at,
                properties=item.metadata,
                provenance=provenance,
                origin=item.provenance.origin.value,
                work_references=reference_documents(item.references),
                source_work_item_id=item.provenance.source_work_item_id,
                source_actor_id=item.provenance.source_actor_id,
                **_planning_columns(item),
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(item)

    def get_work_item(self, workspace_id: UUID, item_id: UUID) -> WorkItem | None:
        row = self._session.scalar(
            select(WorkItemRow).where(
                WorkItemRow.workspace_id == workspace_id, WorkItemRow.id == item_id
            )
        )
        return row.to_domain() if row is not None else None

    def work_items_by_ids(
        self,
        workspace_id: UUID,
        item_ids: tuple[UUID, ...],
    ) -> dict[UUID, WorkItem]:
        items: dict[UUID, WorkItem] = {}
        for offset in range(0, len(item_ids), 500):
            statement = select(WorkItemRow).where(
                WorkItemRow.workspace_id == workspace_id,
                WorkItemRow.id.in_(item_ids[offset : offset + 500]),
            )
            items.update(
                (row.id, row.to_domain()) for row in self._session.scalars(statement)
            )
        return items

    def save_work_item(self, item: WorkItem, expected_version: int) -> bool:
        deferral = item.deferral
        statement = (
            update(WorkItemRow)
            .where(
                WorkItemRow.workspace_id == item.workspace_id,
                WorkItemRow.id == item.id,
                WorkItemRow.version == expected_version,
            )
            .values(
                **_planning_columns(item),
                title=item.title.value,
                description=item.description,
                parent_id=item.parent_id,
                position=item.position,
                type_id=item.type_id,
                status_id=item.status_id,
                started_at=item.started_at,
                completed_at=item.completed_at,
                cancelled_at=item.cancelled_at,
                status_changed_at=item.status_changed_at,
                maturity=item.maturity.value,
                disposition=item.disposition.value,
                work_references=reference_documents(item.references),
                deferred_at=deferral.deferred_at if deferral else None,
                deferred_by=deferral.deferred_by if deferral else None,
                deferral_reason=deferral.reason if deferral else None,
                deferral_review_at=deferral.review_at if deferral else None,
                intent=item.intent,
                expected_outcome=item.expected_outcome,
                properties=item.metadata,
                updated_at=item.updated_at,
                version=item.version,
                definition_revision=item.definition_revision,
                archived_at=item.archived_at,
                deleted_at=item.deleted_at,
            )
            .returning(WorkItemRow.id)
        )
        saved = self._session.scalar(statement) is not None
        return self._writes.stage_save(saved, item)

    def _filtered_work_items(
        self, workspace_id: UUID, query: WorkItemQuery
    ) -> Select[WorkItemRow]:
        statement = select(WorkItemRow).where(
            WorkItemRow.workspace_id == workspace_id,
            *WORK_HIERARCHY.visible(
                WORK_HIERARCHY.table,
                workspace_id,
                HierarchyPage(
                    archive_state=query.archive_state,
                    deletion_state=query.deletion_state,
                ),
            ),
        )
        if query.type_id is not None:
            statement = statement.where(WorkItemRow.type_id == query.type_id)
        if query.status_id is not None:
            statement = statement.where(WorkItemRow.status_id == query.status_id)
        if query.title is not None:
            statement = statement.where(WorkItemRow.title == query.title)
        if query.created_from is not None:
            statement = statement.where(WorkItemRow.created_at >= query.created_from)
        if query.created_to is not None:
            statement = statement.where(WorkItemRow.created_at <= query.created_to)
        if query.updated_from is not None:
            statement = statement.where(WorkItemRow.updated_at >= query.updated_from)
        if query.updated_to is not None:
            statement = statement.where(WorkItemRow.updated_at <= query.updated_to)
        if query.root_only or query.parent_filtered:
            statement = statement.where(
                WorkItemRow.parent_id == (None if query.root_only else query.parent_id)
            )
        if query.type_key is not None:
            statement = statement.where(
                select(WorkTypeRow.id)
                .where(
                    WorkTypeRow.workspace_id == workspace_id,
                    WorkTypeRow.key == query.type_key,
                    WorkTypeRow.id == WorkItemRow.type_id,
                )
                .exists()
            )
        if query.ancestor_id is not None:
            walk = WORK_HIERARCHY.walk(
                workspace_id, query.ancestor_id, max_depth=query.max_depth
            )
            statement = statement.where(
                WorkItemRow.id.in_(
                    select(item_id(walk)).where(walk.c.depth >= query.min_depth)
                )
            )
        if query.leaf_kind is not None:
            child_query = (
                HierarchyPage(archive_state=Visibility.ANY)
                if query.leaf_kind is LeafKind.STRUCTURAL
                else query.leaf_visibility
                or HierarchyPage(
                    archive_state=query.archive_state,
                    deletion_state=query.deletion_state,
                )
            )
            statement = statement.where(
                WORK_HIERARCHY.direct_count(
                    WorkItemRow.__table__.c.id, workspace_id, child_query
                )
                == 0
            )
        if query.collection_id is not None:
            membership = (
                select(MembershipRow.id)
                .join(CollectionRow, CollectionRow.id == MembershipRow.collection_id)
                .where(
                    MembershipRow.workspace_id == workspace_id,
                    CollectionRow.workspace_id == workspace_id,
                    MembershipRow.collection_id == query.collection_id,
                    MembershipRow.work_item_id == WorkItemRow.id,
                )
            )
            if query.archive_state is Visibility.ACTIVE:
                membership = membership.where(
                    MembershipRow.archived_at.is_(None),
                    ~COLLECTION_HIERARCHY.effective_archive(
                        COLLECTION_HIERARCHY.table, workspace_id
                    ),
                )
            if query.deletion_state is Visibility.ACTIVE:
                membership = membership.where(
                    MembershipRow.deleted_at.is_(None),
                    CollectionRow.deleted_at.is_(None),
                )
            statement = statement.where(membership.exists())
        if query.origin is not None:
            statement = statement.where(WorkItemRow.origin == query.origin.value)
        if query.maturity is not None:
            statement = statement.where(WorkItemRow.maturity == query.maturity.value)
        if query.disposition is not None:
            statement = statement.where(
                WorkItemRow.disposition == query.disposition.value
            )
        if query.source_work_item_id is not None:
            statement = statement.where(
                WorkItemRow.source_work_item_id == query.source_work_item_id
            )
        if query.source_actor_id is not None:
            statement = statement.where(
                WorkItemRow.source_actor_id == query.source_actor_id
            )
        if query.review_from is not None:
            statement = statement.where(
                WorkItemRow.deferral_review_at >= query.review_from
            )
        if query.review_to is not None:
            statement = statement.where(
                WorkItemRow.deferral_review_at <= query.review_to
            )
        for column, start, end in (
            (WorkItemRow.started_at, query.started_from, query.started_to),
            (WorkItemRow.completed_at, query.completed_from, query.completed_to),
            (WorkItemRow.cancelled_at, query.cancelled_from, query.cancelled_to),
            (
                WorkItemRow.status_changed_at,
                query.status_changed_from,
                query.status_changed_to,
            ),
        ):
            if start is not None:
                statement = statement.where(column >= start)
            if end is not None:
                statement = statement.where(column <= end)
        if (
            query.status_key is not None
            or query.lifecycle_category is not None
            or query.terminal is not None
            or not query.include_terminal
        ):
            status = select(StatusRow.id).where(StatusRow.workspace_id == workspace_id)
            if query.status_key is not None:
                status = status.where(StatusRow.key == query.status_key)
            if query.lifecycle_category is not None:
                status = status.where(
                    StatusRow.category == query.lifecycle_category.value
                )
            terminal = StatusRow.category.in_(
                (StatusCategory.COMPLETED.value, StatusCategory.CANCELLED.value)
            )
            if query.terminal is not None:
                status = status.where(terminal if query.terminal else ~terminal)
            if not query.include_terminal:
                status = status.where(~terminal)
            statement = statement.where(WorkItemRow.status_id.in_(status))
        coordinated = filter_coordination(
            statement, workspace_id, query, available_only=not self.allows_history
        )
        planned = filter_planning(
            coordinated, workspace_id, query, available_only=not self.allows_history
        )
        return filter_assignments(
            planned, workspace_id, query, available_only=not self.allows_history
        )

    def list_work_items(
        self, workspace_id: UUID, query: WorkItemQuery
    ) -> Page[WorkItem]:
        statement = self._filtered_work_items(workspace_id, query)
        priorities = planning_order(query)
        if priorities is not None:
            return fetch_page(
                self._session,
                statement.order_by(*priorities, WorkItemRow.id),
                query,
                WorkItemRow.to_domain,
            )
        fields = {
            SortField.CREATED_AT: WorkItemRow.created_at,
            SortField.UPDATED_AT: WorkItemRow.updated_at,
            SortField.TITLE: WorkItemRow.title,
            SortField.POSITION: WorkItemRow.position,
        }
        column = fields[query.sort]
        order = column.asc() if query.direction is SortDirection.ASC else column.desc()
        return fetch_page(
            self._session,
            statement.order_by(order, WorkItemRow.id),
            query,
            WorkItemRow.to_domain,
        )

    def workload_rows(
        self,
        scope: UUID,
        work: WorkItemQuery,
        evaluation: TemporalEvaluation,
        pause_id: UUID,
    ) -> Iterator[WorkloadSample]:
        return workload_rows(
            self._session,
            self._filtered_work_items(scope, work),
            scope,
            evaluation,
            pause_id,
            actor_id=work.actor_id,
            actor_kind=work.actor_kind,
            available_only=not self.allows_history,
        )

    def accountability_issues(
        self,
        scope: UUID,
        work: WorkItemQuery,
        query: AccountabilityQuery,
        *,
        item_id: UUID | None = None,
    ) -> Page[AccountabilityIssue]:
        statement = self._filtered_work_items(scope, work)
        if item_id is not None:
            statement = statement.where(WorkItemRow.id == item_id)
        return accountability_issues(self._session, statement, scope, query)

    def affected_resources(
        self,
        scope: UUID,
        work: WorkItemQuery,
        query: PageQuery,
    ) -> tuple[Page[UUID], Page[UUID]]:
        return affected_resources(
            self._session, self._filtered_work_items(scope, work), scope, query
        )

    def ancestor_responsibilities(
        self,
        scope: UUID,
        item_id: UUID,
        query: HierarchyPage,
        max_depth: int,
    ) -> tuple[Page[AncestorResponsibility], bool]:
        return ancestor_responsibilities(
            self._session, scope, item_id, query, max_depth
        )

    def count_work_items(self, workspace_id: UUID, query: WorkItemQuery) -> int:
        statement = self._filtered_work_items(workspace_id, query).with_only_columns(
            WorkItemRow.id
        )
        return (
            self._session.scalar(select(func.count()).select_from(statement.subquery()))
            or 0
        )

    def planning_samples(
        self,
        workspace_id: UUID,
        query: WorkItemQuery,
    ) -> Iterator[PlanningSample]:
        return planning_samples(
            self._session,
            self._filtered_work_items(workspace_id, query),
            workspace_id,
            available_only=not self.allows_history,
        )

    def planning_conflicts(
        self,
        workspace_id: UUID,
        item_id: UUID,
        page: PageQuery,
        *,
        include_local: bool = False,
        edge_ids: tuple[UUID, ...] | None = None,
    ) -> Page[PlanningConflict]:
        return planning_conflicts(
            self._session,
            workspace_id,
            item_id,
            page,
            include_local=include_local,
            edge_ids=edge_ids,
            available_only=not self.allows_history,
        )

    def calendar_entries(
        self,
        workspace_id: UUID,
        query: WorkItemQuery,
        page: PageQuery,
        kinds: tuple[CalendarEventKind, ...],
        bounds: tuple[datetime, datetime] | None,
        zone: ZoneInfo,
    ) -> Page[CalendarEntry]:
        return calendar_entries(
            self._session,
            self._filtered_work_items(workspace_id, query),
            workspace_id,
            page,
            kinds,
            bounds,
            zone,
        )

    def timeline_entries(
        self,
        workspace_id: UUID,
        query: WorkItemQuery,
        page: PageQuery,
        kinds: tuple[CalendarEventKind, ...],
        bounds: tuple[datetime, datetime] | None,
        zone: ZoneInfo,
        *,
        include_undated: bool,
    ) -> Page[TimelineEntry]:
        return timeline_entries(
            self._session,
            self._filtered_work_items(workspace_id, query),
            workspace_id,
            page,
            kinds,
            bounds,
            zone,
            include_undated=include_undated,
        )

    def add_activity(self, event: ActivityEvent) -> None:
        event = self._writes.prepare_activity(event)
        self._session.add(
            ActivityRow(
                id=event.id,
                workspace_id=event.workspace_id,
                target_kind=event.target.kind.value,
                target_id=event.target.id,
                target_work_item_id=event.target.id
                if event.target.kind is ResourceKind.WORK_ITEM
                else None,
                target_collection_id=event.target.id
                if event.target.kind is ResourceKind.COLLECTION
                else None,
                target_membership_id=event.target.id
                if event.target.kind is ResourceKind.MEMBERSHIP
                else None,
                target_status_definition_id=event.target.id
                if event.target.kind is ResourceKind.STATUS_DEFINITION
                else None,
                target_status_transition_id=event.target.id
                if event.target.kind is ResourceKind.STATUS_TRANSITION
                else None,
                target_relationship_id=event.target.id
                if event.target.kind is ResourceKind.RELATIONSHIP
                else None,
                target_work_blocker_id=event.target.id
                if event.target.kind is ResourceKind.WORK_BLOCKER
                else None,
                target_actor_id=event.target.id
                if event.target.kind is ResourceKind.ACTOR
                else None,
                target_assignment_id=event.target.id
                if event.target.kind is ResourceKind.ASSIGNMENT
                else None,
                target_knowledge_record_id=event.target.id
                if event.target.kind is ResourceKind.KNOWLEDGE_RECORD
                else None,
                target_acceptance_criterion_id=event.target.id
                if event.target.kind is ResourceKind.ACCEPTANCE_CRITERION
                else None,
                target_work_result_id=event.target.id
                if event.target.kind is ResourceKind.WORK_RESULT
                else None,
                target_evidence_id=event.target.id
                if event.target.kind is ResourceKind.EVIDENCE
                else None,
                target_criterion_assessment_id=event.target.id
                if event.target.kind is ResourceKind.CRITERION_ASSESSMENT
                else None,
                target_outcome_assessment_id=event.target.id
                if event.target.kind is ResourceKind.OUTCOME_ASSESSMENT
                else None,
                target_outcome_acceptance_id=event.target.id
                if event.target.kind is ResourceKind.OUTCOME_ACCEPTANCE
                else None,
                target_label_id=event.target.id
                if event.target.kind is ResourceKind.LABEL
                else None,
                target_label_link_id=event.target.id
                if event.target.kind is ResourceKind.LABEL_LINK
                else None,
                target_productivity_id=event.target.id
                if event.target.kind in PRODUCTIVITY_KINDS
                else None,
                event_type=event.event_type.value,
                actor_id=event.actor_id,
                occurred_at=event.occurred_at,
                changes=event.changes,
                reason=event.reason,
                correlation_id=event.correlation_id,
                operation_id=event.operation_id,
                operation_index=event.operation_index,
                recorded_at=event.recorded_at,
                history_details=activity_history_document(event),
                restored_from_revision_id=event.restored_from_revision_id,
                history_correction=event.correction,
                source_actor_id=event.source_actor_id,
            )
        )
        public_event = publish_activity(event)
        if public_event is not None:
            self.add_domain_event(public_event, event.id)
        else:
            self._attribute_public_operation(event.operation_id)

    def list_activity(
        self, workspace_id: UUID, query: PageQuery, target: ResourceRef | None
    ) -> Page[ActivityEvent]:
        statement = select(ActivityRow).where(ActivityRow.workspace_id == workspace_id)
        if target is not None:
            matches = (ActivityRow.target_kind == target.kind.value) & (
                ActivityRow.target_id == target.id
            )
            if target.kind is ResourceKind.RELATIONSHIP:
                # Intake events retain their original work-item target.
                link = ActivityRow.changes["relationship_id"]
                relationship_id = str(target.id)
                matches |= (
                    (ActivityRow.target_kind == ResourceKind.WORK_ITEM.value)
                    & ActivityRow.event_type.in_(
                        (
                            ActivityType.WORK_ITEM_DUPLICATE_MARKED.value,
                            ActivityType.WORK_ITEM_DUPLICATE_UNMARKED.value,
                            ActivityType.WORK_ITEM_SUPERSEDED.value,
                            ActivityType.WORK_ITEM_SUPERSESSION_REMOVED.value,
                        )
                    )
                    & (
                        (link["before"].as_string() == relationship_id)
                        | (link["after"].as_string() == relationship_id)
                    )
                )
                matches |= (
                    ActivityRow.event_type == ActivityType.DEPENDENCY_REPLACED.value
                ) & (
                    ActivityRow.changes["replacement"]["after"]["id"].as_string()
                    == relationship_id
                )
            statement = statement.where(matches)
        statement = statement.order_by(ActivityRow.occurred_at.desc(), ActivityRow.id)
        return fetch_page(self._session, statement, query, ActivityRow.to_domain)

    def list_planning_activity(
        self,
        workspace_id: UUID,
        item_id: UUID,
        query: PageQuery,
        *,
        field: str | None = None,
        event: ActivityType | None = None,
        latest_first: bool = False,
    ) -> Page[ActivityEvent]:
        statement = select(ActivityRow).where(
            ActivityRow.workspace_id == workspace_id,
            ActivityRow.target_kind == ResourceKind.WORK_ITEM.value,
            ActivityRow.target_id == item_id,
        )
        if field is not None:
            statement = statement.where(
                func.json_type(ActivityRow.changes, f"$.{field}").is_not(None)
            )
        if event is not None:
            statement = statement.where(ActivityRow.event_type == event.value)
        order = (
            ActivityRow.occurred_at,
            ActivityRow.changes["version"]["after"].as_integer(),
            ActivityRow.id,
        )
        return fetch_page(
            self._session,
            statement.order_by(
                *(column.desc() if latest_first else column.asc() for column in order)
            ),
            query,
            ActivityRow.to_domain,
        )

    def get_creation(self, key: CreationKey) -> CreationResult | None:
        row = self._session.get(
            CreationRow,
            (key.operation, key.scope, key.caller, key.key),
        )
        if row is None:
            return None
        return CreationResult(
            row.fingerprint,
            row.resource_id,
            tuple(UUID(value) for value in row.resource_ids or ()),
        )

    def add_creation(self, key: CreationKey, result: CreationResult) -> None:
        self._session.add(
            CreationRow(
                operation=key.operation,
                scope=key.scope,
                caller=key.caller,
                key=key.key,
                fingerprint=result.fingerprint,
                resource_id=result.resource_id,
                resource_ids=[str(value) for value in result.resource_ids]
                if result.resource_ids
                else None,
            )
        )

    def intake_summary(self, workspace_id: UUID, query: WorkItemQuery) -> IntakeSummary:
        items = self._filtered_work_items(workspace_id, query).subquery()
        disposition = cast(ColumnElement[str], items.c.disposition)
        maturity = cast(ColumnElement[str], items.c.maturity)
        origin = cast(ColumnElement[str], items.c.origin)
        statement = (
            select(disposition, maturity, origin, WorkTypeRow.key, func.count())
            .select_from(items)
            .join(
                WorkTypeRow,
                (WorkTypeRow.id == items.c.type_id)
                & (WorkTypeRow.workspace_id == workspace_id),
            )
            .group_by(disposition, maturity, origin, WorkTypeRow.key)
        )
        by_disposition: Counter[Disposition] = Counter()
        by_maturity: Counter[Maturity] = Counter()
        by_origin: Counter[Origin] = Counter()
        by_type: Counter[str] = Counter()
        for (
            disposition_text,
            maturity_text,
            origin_text,
            type_key,
            total,
        ) in self._session.execute(statement):
            by_disposition[Disposition(disposition_text)] += total
            by_maturity[Maturity(maturity_text)] += total
            by_origin[Origin(origin_text)] += total
            by_type[type_key] += total
        return IntakeSummary(
            sum(by_type.values()),
            dict(by_disposition),
            dict(by_maturity),
            dict(by_origin),
            dict(by_type),
        )

    def lifecycle_summary(
        self, workspace_id: UUID, query: WorkItemQuery
    ) -> LifecycleSummary:
        items = self._filtered_work_items(workspace_id, query).subquery()
        statement = (
            select(StatusRow.category, func.count())
            .select_from(items)
            .join(
                StatusRow,
                (StatusRow.id == items.c.status_id)
                & (StatusRow.workspace_id == workspace_id),
            )
            .group_by(StatusRow.category)
        )
        counts = {
            StatusCategory(category): count
            for category, count in self._session.execute(statement)
        }
        return LifecycleSummary(
            pending=counts.get(StatusCategory.PENDING, 0),
            active=counts.get(StatusCategory.ACTIVE, 0),
            completed=counts.get(StatusCategory.COMPLETED, 0),
            cancelled=counts.get(StatusCategory.CANCELLED, 0),
        )

    def dependency_summary(
        self, workspace_id: UUID, query: WorkItemQuery
    ) -> DependencySummary:
        items = self._filtered_work_items(workspace_id, query).subquery()
        predicates = dependency_predicates(
            workspace_id,
            cast(ColumnElement[UUID], items.c.id),
            available_only=not self.allows_history,
        )
        total, ready, prerequisites, dependents, unsatisfied, explicit = (
            self._session.execute(
                select(
                    func.count(),
                    func.count(case((predicates.ready, 1))),
                    func.count(case((predicates.has_prerequisites, 1))),
                    func.count(case((predicates.has_dependents, 1))),
                    func.count(case((predicates.unsatisfied, 1))),
                    func.count(case((predicates.explicitly_blocked, 1))),
                ).select_from(items)
            ).one()
        )
        return DependencySummary(
            total,
            ready,
            total - ready,
            prerequisites,
            dependents,
            unsatisfied,
            explicit,
        )
