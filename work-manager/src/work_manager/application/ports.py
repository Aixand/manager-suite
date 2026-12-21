from collections.abc import Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from work_manager.application.history.queries import HistoryQuery
from work_manager.application.knowledge.queries import KnowledgeQuery
from work_manager.application.knowledge.results import (
    ApplicabilityOptions,
    ApplicableKnowledge,
    KnowledgeSummary,
)
from work_manager.application.outcomes.queries import (
    AssessmentQuery,
    CriterionQuery,
    EvidenceQuery,
)
from work_manager.application.queries import (
    AccountabilityQuery,
    ActorQuery,
    AssignmentQuery,
    CollectionQuery,
    HierarchyPage,
    HierarchyRow,
    Page,
    PageQuery,
    RelationshipQuery,
    ResourceQuery,
    TemporalEvaluation,
    WorkBlockerQuery,
    WorkItemQuery,
)
from work_manager.core.accountability import (
    AccountabilityIssue,
    AncestorResponsibility,
    Assignment,
    AssignmentRole,
    ExternalIdentity,
)
from work_manager.core.coordination import (
    BlockerReason,
    DependencyCounts,
    DependencyInfo,
    DependencySummary,
    PrerequisiteOverride,
)
from work_manager.core.dependency_graph import RelationshipEdge
from work_manager.core.discovery import (
    QueryExpression,
    ResourceFamily,
    SearchDocument,
    SearchIndexIntegrity,
)
from work_manager.core.events import (
    DomainEvent,
    EventFilter,
    EventOutboxEntry,
    EventStreamState,
    EventSubscription,
    StoredConsumerPosition,
    SubscriptionAuditEntry,
    SubscriptionState,
)
from work_manager.core.history import HistoryIntegrity, Revision, RevisionKind, Snapshot
from work_manager.core.history_links import HistoryLink, RecordedDocument
from work_manager.core.intake import IntakeSummary
from work_manager.core.knowledge import DecisionRevision, KnowledgeRecord
from work_manager.core.labels import Label, LabelLink
from work_manager.core.lifecycle import (
    LifecycleConfiguration,
    LifecycleSummary,
    StatusTransition,
)
from work_manager.core.organization import (
    Collection,
    MemberEntry,
    Membership,
    RankedResource,
)
from work_manager.core.outcomes import (
    AcceptanceCriterion,
    Assessment,
    Evidence,
    EvidenceAssociation,
    OutcomeAcceptance,
    WorkDefinitionBaseline,
    WorkResult,
)
from work_manager.core.planning import (
    CalendarEntry,
    CalendarEventKind,
    PlanningConflict,
    TimelineEntry,
)
from work_manager.core.planning_metrics import PlanningSample
from work_manager.core.productivity import ProductivityRecord
from work_manager.core.relationships import (
    RelatedWork,
    Relationship,
    RelationshipKind,
    WorkBlocker,
)
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    Actor,
    JsonObject,
    ResourceKind,
    ResourceRef,
    Workspace,
    WorkspaceDefaults,
)
from work_manager.core.work import StatusDefinition, WorkItem, WorkType
from work_manager.core.workload import WorkloadSample


@dataclass(frozen=True, slots=True)
class CreationKey:
    operation: str
    scope: str
    caller: str
    key: str


@dataclass(frozen=True, slots=True)
class CreationResult:
    fingerprint: str
    resource_id: UUID
    resource_ids: tuple[UUID, ...] = ()


class RequestScope(Protocol):
    @property
    def allows_history(self) -> bool: ...
    def check_request_deadline(self) -> None: ...
    def batch_entry(self) -> AbstractContextManager[None]: ...


class PortabilityStore(Protocol):
    def seed_portable_history(
        self, scope: UUID, actor: UUID, at: datetime, *, independent: bool
    ) -> None: ...
    def hydrate_portable_workspace(
        self, resources: dict[str, list[JsonObject]]
    ) -> None: ...
    def add_import_receipt(
        self, scope: UUID, package_id: UUID, event: DomainEvent, result: JsonObject
    ) -> None: ...
    def import_receipt(self, scope: UUID, identifier: UUID) -> JsonObject | None: ...
    def portability_collisions(
        self, scope: UUID, identities: dict[str, tuple[UUID, ...]]
    ) -> frozenset[tuple[str, str]]: ...
    def portability_catalog(
        self, scope: UUID, families: frozenset[str], maximum: int
    ) -> dict[str, list[JsonObject]]: ...


class EventStore(Protocol):
    def add_domain_event(
        self, event: DomainEvent, activity_id: UUID | None = None
    ) -> None: ...
    def event_stream(self, scope: UUID) -> EventStreamState: ...
    def domain_event(
        self, scope: UUID, identifier: UUID
    ) -> EventOutboxEntry | None: ...
    def event_scan_window(
        self, scope: UUID, after: int, through: int, limit: int
    ) -> int: ...
    def scan_domain_events(
        self, scope: UUID, after: int, through: int, filters: EventFilter, limit: int
    ) -> tuple[EventOutboxEntry, ...]: ...
    def event_subscription(
        self, scope: UUID, identifier: UUID
    ) -> EventSubscription | None: ...
    def event_subscriptions(
        self,
        scope: UUID,
        state: SubscriptionState | None,
        limit: int,
        offset: int,
        *,
        available_only: bool = False,
    ) -> tuple[EventSubscription, ...]: ...
    def add_event_subscription(
        self, value: EventSubscription, position: StoredConsumerPosition
    ) -> None: ...
    def save_event_subscription(
        self, value: EventSubscription, expected: int
    ) -> bool: ...
    def event_position(self, subscription: UUID) -> StoredConsumerPosition: ...
    def save_event_position(
        self, value: StoredConsumerPosition, expected: int
    ) -> bool: ...
    def record_subscription_change(self, audit: SubscriptionAuditEntry) -> None: ...


class DiscoveryStore(Protocol):
    def discovery_cut(self, scope: UUID) -> tuple[int, bytes]: ...
    def discovery_candidates(
        self,
        scope: UUID,
        family: ResourceFamily,
        expression: QueryExpression,
        *,
        identifiers: tuple[UUID, ...] | None = None,
    ) -> AbstractContextManager[Iterator[UUID]]: ...
    def discovery_document(
        self, scope: UUID, ref: ResourceRef
    ) -> JsonObject | None: ...
    def discovery_work_documents(
        self, scope: UUID, identifiers: tuple[UUID, ...]
    ) -> dict[UUID, tuple[JsonObject, bool]]: ...
    def discovery_label(self, scope: UUID, identifier: UUID) -> Label | None: ...
    def discovery_label_by_key(self, scope: UUID, key: str) -> Label | None: ...
    def discovery_add_label(self, value: Label) -> None: ...
    def discovery_save_label(self, value: Label, expected: int) -> bool: ...
    def discovery_label_link(
        self, scope: UUID, label: UUID, target: ResourceRef
    ) -> LabelLink | None: ...
    def discovery_add_label_link(self, value: LabelLink) -> None: ...
    def discovery_save_label_link(self, value: LabelLink, expected: int) -> bool: ...
    def discovery_label_links(
        self,
        scope: UUID,
        page: PageQuery,
        *,
        target: ResourceRef | None = None,
        label_id: UUID | None = None,
        historical: bool = False,
    ) -> Page[LabelLink]: ...
    def scan_label_links(
        self, scope: UUID, label_id: UUID, *, historical: bool = False
    ) -> AbstractContextManager[Iterator[LabelLink]]: ...
    def discovery_active_labels(
        self, scope: UUID, target: ResourceRef
    ) -> tuple[UUID, ...]: ...
    def discovery_search_documents(
        self,
        scope: UUID,
        match: str,
        families: tuple[ResourceFamily, ...],
    ) -> AbstractContextManager[Iterator[SearchDocument]]: ...
    def discovery_index_integrity(self, scope: UUID) -> SearchIndexIntegrity: ...
    def discovery_rebuild_index(self, scope: UUID) -> SearchIndexIntegrity: ...


class ProductivityStore(Protocol):
    def productivity_get(
        self, scope: UUID, target: ResourceRef
    ) -> ProductivityRecord | None: ...
    def productivity_by_key(
        self, scope: UUID, kind: ResourceKind, key: str
    ) -> ProductivityRecord | None: ...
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
    ) -> Page[ProductivityRecord]: ...
    def productivity_add(
        self, value: ProductivityRecord, *, track_history: bool = True
    ) -> None: ...
    def productivity_save(self, value: ProductivityRecord, expected: int) -> bool: ...
    def productivity_operation_id(self) -> UUID | None: ...
    def productivity_activity_count(self) -> int: ...


class HistoryStore(Protocol):
    def history_target_exists(self, scope: UUID, target: ResourceRef) -> bool: ...
    def history_current(self, scope: UUID, target: ResourceRef) -> Snapshot | None: ...
    def history_revision(self, scope: UUID, identifier: UUID) -> Revision | None: ...
    def history_revisions(
        self,
        scope: UUID,
        target: ResourceRef | None,
        query: HistoryQuery,
        *,
        targets: tuple[ResourceRef, ...] | None = None,
    ) -> Page[Revision]: ...
    def history_revision_number(
        self,
        scope: UUID,
        target: ResourceRef,
        kind: RevisionKind,
        number: int | None,
        *,
        before: int | None = None,
        as_of: datetime | None = None,
        first: bool = False,
    ) -> Revision | None: ...
    def history_activity(
        self,
        scope: UUID,
        query: HistoryQuery,
        targets: tuple[ResourceRef, ...] | None = None,
        *,
        touched: bool = False,
        participant: UUID | None = None,
        occurred_order: bool = False,
    ) -> Page[ActivityEvent]: ...
    def history_document(
        self,
        scope: UUID,
        target: ResourceRef,
        at: datetime | None = None,
    ) -> RecordedDocument | None: ...
    def history_neighbors(
        self,
        scope: UUID,
        target: ResourceRef,
        at: datetime | None,
        limit: int,
        *,
        structural_only: bool = False,
    ) -> tuple[HistoryLink, ...]: ...
    def audit_history(self, scope: UUID, limit: int) -> HistoryIntegrity: ...
    def history_storage_bytes(self, scope: UUID) -> tuple[int, int]: ...


class OutcomeStore(Protocol):
    def list_criteria(
        self, scope: UUID, item: UUID, query: CriterionQuery
    ) -> Page[AcceptanceCriterion]: ...
    def active_criteria(self, scope: UUID, item: UUID) -> list[AcceptanceCriterion]: ...
    def get_criterion(
        self, scope: UUID, identifier: UUID
    ) -> AcceptanceCriterion | None: ...
    def add_criterion(self, value: AcceptanceCriterion) -> None: ...
    def save_criterion(self, value: AcceptanceCriterion, expected: int) -> bool: ...
    def add_baseline(self, value: WorkDefinitionBaseline) -> None: ...
    def get_baseline(
        self, scope: UUID, item: UUID, revision: int
    ) -> WorkDefinitionBaseline | None: ...
    def list_baselines(
        self, scope: UUID, item: UUID, page: PageQuery
    ) -> Page[WorkDefinitionBaseline]: ...
    def result_sequence(self, scope: UUID, item: UUID) -> int: ...
    def add_work_result(self, value: WorkResult) -> None: ...
    def get_work_result(self, scope: UUID, identifier: UUID) -> WorkResult | None: ...
    def work_result_superseded(self, scope: UUID, identifier: UUID) -> bool: ...
    def list_work_results(
        self,
        scope: UUID,
        item: UUID,
        revision: int | None,
        page: PageQuery,
        *,
        current: bool = False,
    ) -> Page[WorkResult]: ...
    def add_evidence(self, value: Evidence) -> None: ...
    def save_evidence_state(self, value: Evidence, expected: int) -> bool: ...
    def add_evidence_association(self, value: EvidenceAssociation) -> None: ...
    def get_evidence(self, scope: UUID, identifier: UUID) -> Evidence | None: ...
    def get_evidence_association(
        self, scope: UUID, identifier: UUID
    ) -> EvidenceAssociation | None: ...
    def evidence_association(
        self, scope: UUID, evidence: UUID, revision: int
    ) -> EvidenceAssociation | None: ...
    def list_evidence(self, scope: UUID, query: EvidenceQuery) -> Page[Evidence]: ...
    def list_evidence_for_baseline(
        self,
        scope: UUID,
        item: UUID,
        revision: int,
        query: EvidenceQuery,
        *,
        historical: bool = False,
        include_reassociated_history: bool = True,
    ) -> Page[Evidence]: ...
    def add_assessment(self, value: Assessment) -> None: ...
    def get_assessment(self, scope: UUID, identifier: UUID) -> Assessment | None: ...
    def list_assessments(
        self, scope: UUID, query: AssessmentQuery
    ) -> Page[Assessment]: ...
    def latest_assessment(
        self,
        scope: UUID,
        item: UUID,
        revision: int,
        target_criterion: UUID | None,
    ) -> Assessment | None: ...
    def latest_work_assessments(
        self, scope: UUID, item: UUID, revision: int
    ) -> list[Assessment]: ...
    def add_acceptance(self, value: OutcomeAcceptance) -> None: ...
    def latest_acceptance(
        self, scope: UUID, item: UUID
    ) -> OutcomeAcceptance | None: ...
    def list_acceptances(
        self, scope: UUID, item: UUID, page: PageQuery
    ) -> Page[OutcomeAcceptance]: ...
    def acceptance_evidence_impact(
        self,
        scope: UUID,
        identifier: UUID,
        page: PageQuery,
    ) -> Page[OutcomeAcceptance]: ...
    def assessment_evidence_impact(
        self,
        scope: UUID,
        identifier: UUID,
        page: PageQuery,
    ) -> Page[Assessment]: ...
    def work_result_impact(
        self,
        scope: UUID,
        identifier: UUID,
        page: PageQuery,
    ) -> tuple[Page[Evidence], Page[Assessment], Page[OutcomeAcceptance]]: ...


class KnowledgeStore(Protocol):
    def add_knowledge(self, record: KnowledgeRecord) -> None: ...
    def get_knowledge(
        self, scope: UUID, identifier: UUID
    ) -> KnowledgeRecord | None: ...
    def save_knowledge(
        self, record: KnowledgeRecord, expected_version: int
    ) -> bool: ...
    def list_knowledge(
        self, scope: UUID, query: KnowledgeQuery
    ) -> Page[KnowledgeRecord]: ...
    def applicable_knowledge(
        self,
        scope: UUID,
        item: WorkItem,
        query: KnowledgeQuery,
        options: ApplicabilityOptions,
        *,
        record_id: UUID | None = None,
    ) -> Page[ApplicableKnowledge]: ...
    def knowledge_related_work(
        self,
        scope: UUID,
        query: RelationshipQuery,
        visibility: HierarchyPage,
    ) -> Page[RelatedWork]: ...
    def knowledge_summary(
        self, scope: UUID, query: KnowledgeQuery
    ) -> KnowledgeSummary: ...
    def add_decision_revision(self, value: DecisionRevision) -> None: ...
    def get_decision_revision(
        self, scope: UUID, record_id: UUID, revision: int
    ) -> DecisionRevision | None: ...
    def list_decision_revisions(
        self, scope: UUID, record_id: UUID, page: PageQuery
    ) -> Page[DecisionRevision]: ...


class ActorStore(Protocol):
    def actor_by_key(self, scope: UUID, key: str) -> Actor | None: ...
    def actors_by_id(
        self, scope: UUID, identifiers: tuple[UUID, ...]
    ) -> dict[UUID, Actor]: ...
    def list_actors(self, scope: UUID, query: ActorQuery) -> Page[Actor]: ...
    def save_actor(self, actor: Actor, expected_version: int) -> bool: ...
    def save_system_actor(self, scope: UUID, actor_id: UUID) -> None: ...
    def external_identity(
        self, scope: UUID, namespace: str, external_id: str
    ) -> ExternalIdentity | None: ...
    def list_external_identities(
        self, scope: UUID, actor_id: UUID, query: PageQuery
    ) -> Page[ExternalIdentity]: ...
    def add_external_identity(self, value: ExternalIdentity) -> None: ...
    def remove_external_identity(self, value: ExternalIdentity) -> None: ...
    def add_actor(self, actor: Actor) -> None: ...
    def get_actor(self, actor_id: UUID) -> Actor | None: ...


class AssignmentStore(Protocol):
    def add_assignment(self, value: Assignment) -> None: ...
    def save_assignment(self, value: Assignment, expected_version: int) -> bool: ...
    def get_assignment(self, scope: UUID, assignment_id: UUID) -> Assignment | None: ...
    def active_assignment(
        self,
        scope: UUID,
        work_item_id: UUID,
        role: AssignmentRole,
        actor_id: UUID | None,
    ) -> Assignment | None: ...
    def list_assignments(
        self, scope: UUID, query: AssignmentQuery
    ) -> Page[Assignment]: ...
    def actor_activity(
        self, scope: UUID, actor_id: UUID, query: PageQuery, *, include_targeted: bool
    ) -> Page[ActivityEvent]: ...
    def assignment_activity(
        self, scope: UUID, assignment_id: UUID, query: PageQuery
    ) -> Page[ActivityEvent]: ...
    def workload_rows(
        self,
        scope: UUID,
        work: WorkItemQuery,
        evaluation: TemporalEvaluation,
        pause_id: UUID,
    ) -> Iterator[WorkloadSample]: ...
    def accountability_issues(
        self,
        scope: UUID,
        work: WorkItemQuery,
        query: AccountabilityQuery,
        *,
        item_id: UUID | None = None,
    ) -> Page[AccountabilityIssue]: ...
    def affected_resources(
        self,
        scope: UUID,
        work: WorkItemQuery,
        query: PageQuery,
    ) -> tuple[Page[UUID], Page[UUID]]: ...
    def ancestor_responsibilities(
        self,
        scope: UUID,
        item_id: UUID,
        query: HierarchyPage,
        max_depth: int,
    ) -> tuple[Page[AncestorResponsibility], bool]: ...


class LifecycleStore(Protocol):
    def status_by_key(
        self, workspace_id: UUID, key: str
    ) -> StatusDefinition | None: ...
    def save_status(self, status: StatusDefinition, expected_version: int) -> bool: ...
    def add_lifecycle_config(self, config: LifecycleConfiguration) -> None: ...
    def get_lifecycle_config(
        self, workspace_id: UUID
    ) -> LifecycleConfiguration | None: ...
    def save_lifecycle_config(self, config: LifecycleConfiguration) -> None: ...
    def add_transition(self, rule: StatusTransition) -> None: ...
    def get_transition(
        self, workspace_id: UUID, transition_id: UUID
    ) -> StatusTransition | None: ...
    def save_transition(
        self, rule: StatusTransition, expected_version: int
    ) -> bool: ...
    def list_transitions(
        self,
        workspace_id: UUID,
        query: PageQuery,
        source_id: UUID | None,
        target_id: UUID | None,
        *,
        include_inactive: bool,
        include_removed: bool,
    ) -> Page[StatusTransition]: ...
    def active_transitions(
        self, workspace_id: UUID, source_id: UUID, target_id: UUID | None = None
    ) -> list[StatusTransition]: ...
    def lifecycle_events(
        self, workspace_id: UUID, item_id: UUID, query: PageQuery, *, descending: bool
    ) -> Page[ActivityEvent]: ...
    def lifecycle_summary(
        self, workspace_id: UUID, query: WorkItemQuery
    ) -> LifecycleSummary: ...
    def add_status(self, status: StatusDefinition) -> None: ...
    def list_statuses(self, workspace_id: UUID) -> list[StatusDefinition]: ...
    def get_status(
        self, workspace_id: UUID, status_id: UUID
    ) -> StatusDefinition | None: ...


class RelationshipStore(Protocol):
    def intake_summary(
        self, workspace_id: UUID, query: WorkItemQuery
    ) -> IntakeSummary: ...
    def intake_relationship(
        self,
        workspace_id: UUID,
        item_id: UUID,
        kind: RelationshipKind,
        *,
        incoming: bool = False,
    ) -> Relationship | None: ...
    def list_intake_relationships(
        self,
        workspace_id: UUID,
        item_id: UUID,
        kind: RelationshipKind,
        query: PageQuery,
        *,
        incoming: bool = False,
        include_removed: bool = False,
    ) -> Page[Relationship]: ...
    def get_relationship(
        self, workspace_id: UUID, relationship_id: UUID
    ) -> Relationship | None: ...
    def list_relationships(
        self, workspace_id: UUID, query: RelationshipQuery
    ) -> Page[Relationship]: ...
    def scan_relationships(
        self, workspace_id: UUID, query: RelationshipQuery
    ) -> AbstractContextManager[Iterator[Relationship]]: ...
    def relationship_pair(
        self,
        workspace_id: UUID,
        kind: RelationshipKind,
        source_id: UUID,
        target_id: UUID,
        *,
        source_kind: ResourceKind = ResourceKind.WORK_ITEM,
        target_kind: ResourceKind = ResourceKind.WORK_ITEM,
    ) -> Relationship | None: ...
    def relationship_edges(
        self, workspace_id: UUID, kind: RelationshipKind
    ) -> list[RelationshipEdge]: ...
    def add_relationship(self, relationship: Relationship) -> None: ...
    def save_relationship(
        self, relationship: Relationship, expected_version: int
    ) -> bool: ...
    def add_work_blocker(self, blocker: WorkBlocker) -> None: ...
    def get_work_blocker(
        self, workspace_id: UUID, blocker_id: UUID
    ) -> WorkBlocker | None: ...
    def list_work_blockers(
        self, workspace_id: UUID, query: WorkBlockerQuery
    ) -> Page[WorkBlocker]: ...
    def save_work_blocker(
        self, blocker: WorkBlocker, expected_version: int
    ) -> bool: ...


class DependencyStore(Protocol):
    def prerequisite_issue(
        self,
        workspace_id: UUID,
        item_id: UUID,
        override: PrerequisiteOverride | None = None,
    ) -> BlockerReason | None: ...
    def unsatisfied_prerequisite_ids(
        self,
        workspace_id: UUID,
        item_ids: tuple[UUID, ...],
    ) -> set[UUID]: ...
    def dependency_readiness_for_items(
        self,
        workspace_id: UUID,
        item_ids: tuple[UUID, ...],
        *,
        available_only: bool = False,
    ) -> dict[UUID, bool]: ...
    def dependency_counts(
        self, workspace_id: UUID, work_item_id: UUID, *, available_only: bool = False
    ) -> DependencyCounts: ...
    def prerequisite_issue_counts(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
    ) -> dict[BlockerReason, int]: ...
    def list_dependency_details(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        page: PageQuery,
        *,
        incoming: bool = False,
        unsatisfied_only: bool = False,
        available_only: bool = False,
    ) -> Page[DependencyInfo]: ...
    def dependency_summary(
        self, workspace_id: UUID, query: WorkItemQuery
    ) -> DependencySummary: ...


class PlanningStore(Protocol):
    def planning_samples(
        self,
        workspace_id: UUID,
        query: WorkItemQuery,
    ) -> Iterator[PlanningSample]: ...
    def planning_conflicts(
        self,
        workspace_id: UUID,
        item_id: UUID,
        page: PageQuery,
        *,
        include_local: bool = False,
        edge_ids: tuple[UUID, ...] | None = None,
    ) -> Page[PlanningConflict]: ...
    def calendar_entries(
        self,
        workspace_id: UUID,
        query: WorkItemQuery,
        page: PageQuery,
        kinds: tuple[CalendarEventKind, ...],
        bounds: tuple[datetime, datetime] | None,
        zone: ZoneInfo,
    ) -> Page[CalendarEntry]: ...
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
    ) -> Page[TimelineEntry]: ...
    def list_planning_activity(
        self,
        workspace_id: UUID,
        item_id: UUID,
        query: PageQuery,
        *,
        field: str | None = None,
        event: ActivityType | None = None,
        latest_first: bool = False,
    ) -> Page[ActivityEvent]: ...


class OrganizationStore(Protocol):
    def add_collection(self, value: Collection) -> None: ...
    def get_collection(
        self, workspace_id: UUID, collection_id: UUID
    ) -> Collection | None: ...
    def save_collection(self, value: Collection, expected_version: int) -> bool: ...
    def list_collections(
        self, workspace_id: UUID, query: CollectionQuery
    ) -> Page[Collection]: ...
    def add_membership(self, value: Membership) -> None: ...
    def get_membership(
        self, workspace_id: UUID, membership_id: UUID
    ) -> Membership | None: ...
    def membership_for(
        self, workspace_id: UUID, collection_id: UUID, work_item_id: UUID
    ) -> Membership | None: ...
    def save_membership(self, value: Membership, expected_version: int) -> bool: ...
    def list_members(
        self,
        workspace_id: UUID,
        query: HierarchyPage,
        *,
        collection_id: UUID | None = None,
        work_item_id: UUID | None = None,
        membership_id: UUID | None = None,
    ) -> Page[MemberEntry]: ...
    def effective_archive(
        self, kind: ResourceKind, workspace_id: UUID, resource_id: UUID
    ) -> bool: ...
    def is_ancestor(
        self, kind: ResourceKind, workspace_id: UUID, ancestor: UUID, resource_id: UUID
    ) -> bool: ...
    def has_live_descendants(
        self, kind: ResourceKind, workspace_id: UUID, resource_id: UUID
    ) -> bool: ...
    def last_position(
        self, kind: ResourceKind, workspace_id: UUID, group_id: UUID | None
    ) -> str | None: ...
    def ranked(
        self, kind: ResourceKind, workspace_id: UUID, group_id: UUID | None
    ) -> list[RankedResource]: ...
    def work_navigation(
        self,
        workspace_id: UUID,
        root: UUID,
        query: HierarchyPage,
        *,
        ancestors: bool = False,
    ) -> Page[WorkItem]: ...
    def collection_navigation(
        self,
        workspace_id: UUID,
        root: UUID,
        query: HierarchyPage,
        *,
        ancestors: bool = False,
    ) -> Page[Collection]: ...
    def work_tree_rows(
        self, workspace_id: UUID, root: UUID | None, query: HierarchyPage
    ) -> list[HierarchyRow[WorkItem]]: ...
    def collection_tree_rows(
        self, workspace_id: UUID, root: UUID | None, query: HierarchyPage
    ) -> list[HierarchyRow[Collection]]: ...


class WorkspaceLookup(Protocol):
    def get_workspace(self, workspace_id: UUID) -> Workspace | None: ...


class WorkspaceStore(WorkspaceLookup, Protocol):
    def default_workspace_id(self) -> UUID | None: ...
    def set_default_workspace(self, workspace_id: UUID) -> None: ...
    def add_workspace(self, workspace: Workspace) -> None: ...
    def save_workspace(self, workspace: Workspace, expected_version: int) -> bool: ...
    def list_workspaces(self, query: ResourceQuery) -> Page[Workspace]: ...
    def add_defaults(self, defaults: WorkspaceDefaults) -> None: ...
    def get_defaults(self, workspace_id: UUID) -> WorkspaceDefaults | None: ...


class WorkItemStore(Protocol):
    def count_work_items(self, workspace_id: UUID, query: WorkItemQuery) -> int: ...
    def work_type_by_key(self, workspace_id: UUID, key: str) -> WorkType | None: ...
    def add_work_type(self, work_type: WorkType) -> None: ...
    def list_work_types(self, workspace_id: UUID) -> list[WorkType]: ...
    def get_work_type(self, workspace_id: UUID, type_id: UUID) -> WorkType | None: ...
    def work_items_by_ids(
        self, workspace_id: UUID, item_ids: tuple[UUID, ...]
    ) -> dict[UUID, WorkItem]: ...
    def add_work_item(self, item: WorkItem) -> None: ...
    def get_work_item(self, workspace_id: UUID, item_id: UUID) -> WorkItem | None: ...
    def save_work_item(self, item: WorkItem, expected_version: int) -> bool: ...
    def list_work_items(
        self, workspace_id: UUID, query: WorkItemQuery
    ) -> Page[WorkItem]: ...


class ActivityStore(Protocol):
    def add_activity(self, event: ActivityEvent) -> None: ...
    def list_activity(
        self, workspace_id: UUID, query: PageQuery, target: ResourceRef | None
    ) -> Page[ActivityEvent]: ...


class CreationStore(Protocol):
    def get_creation(self, key: CreationKey) -> CreationResult | None: ...
    def add_creation(self, key: CreationKey, result: CreationResult) -> None: ...


class ItemMutationStore(
    ActivityStore, LifecycleStore, OutcomeStore, WorkItemStore, Protocol
): ...


class DefinitionMutationStore(
    ActivityStore, OrganizationStore, OutcomeStore, WorkItemStore, Protocol
): ...


class ProductivityContextStore(ProductivityStore, WorkspaceStore, Protocol): ...


class WorkspaceItemStore(WorkItemStore, WorkspaceStore, Protocol): ...


class KnowledgeRelationshipStore(KnowledgeStore, RelationshipStore, Protocol): ...


class HierarchyLifecycleStore(
    LifecycleStore, OrganizationStore, WorkItemStore, Protocol
): ...


class KnowledgeContextStore(
    KnowledgeStore, OrganizationStore, RelationshipStore, WorkItemStore, Protocol
): ...


class OrganizationMutationStore(ActivityStore, OrganizationStore, Protocol): ...


class CallerStore(ActorStore, WorkspaceStore, Protocol): ...


class KnowledgeLinkStore(KnowledgeStore, WorkItemStore, Protocol): ...


class HierarchyStore(OrganizationStore, WorkItemStore, Protocol): ...


class OutcomeContextStore(OutcomeStore, WorkItemStore, Protocol): ...


class ResponsibilityStore(ActorStore, AssignmentStore, Protocol): ...


class EventContextStore(ActorStore, EventStore, WorkspaceStore, Protocol): ...


class KnowledgeMutationStore(ActivityStore, KnowledgeStore, Protocol): ...


class ProductivityMutationStore(ActivityStore, ProductivityStore, Protocol): ...


class OutcomeMutationStore(ActivityStore, OutcomeStore, Protocol): ...


class RelationshipMutationStore(ActivityStore, RelationshipStore, Protocol): ...


class LifecycleMutationStore(ActivityStore, LifecycleStore, Protocol): ...


class DependencyContextStore(DependencyStore, RelationshipStore, Protocol): ...


class WorkRepository(
    RequestScope,
    PortabilityStore,
    EventStore,
    DiscoveryStore,
    ProductivityStore,
    HistoryStore,
    OutcomeStore,
    KnowledgeStore,
    ActorStore,
    AssignmentStore,
    LifecycleStore,
    RelationshipStore,
    DependencyStore,
    PlanningStore,
    OrganizationStore,
    WorkspaceStore,
    WorkItemStore,
    ActivityStore,
    CreationStore,
    Protocol,
):
    """Aggregate for multi-capability transactions and bound application calls."""


class Storage(Protocol):
    def initialize(self) -> AbstractContextManager[WorkRepository]: ...
    def transaction(
        self, *, write: bool = False
    ) -> AbstractContextManager[WorkRepository]: ...
