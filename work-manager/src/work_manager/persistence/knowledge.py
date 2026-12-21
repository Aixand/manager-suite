from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from work_manager.application.knowledge.queries import KnowledgeQuery
from work_manager.application.knowledge.results import (
    ApplicabilityOptions,
    ApplicableKnowledge,
    KnowledgeSummary,
)
from work_manager.application.queries import (
    HierarchyPage,
    Page,
    PageQuery,
    RelationshipQuery,
    SortDirection,
    SortField,
    Visibility,
)
from work_manager.core.documents import provenance_document, reference_documents
from work_manager.core.knowledge import (
    AssumptionAssessment,
    AssumptionDetails,
    DecisionDetails,
    DecisionRevision,
    DecisionStatus,
    KnowledgeKind,
    KnowledgeRecord,
    RiskDetails,
    RiskStatus,
    ScopeKind,
)
from work_manager.core.knowledge_documents import detail_content, scope_document
from work_manager.core.relationships import RelatedWork
from work_manager.core.shared import ResourceKind
from work_manager.core.work import WorkItem
from work_manager.persistence.hierarchy import WORK_HIERARCHY
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.knowledge_applicability import applicable_knowledge
from work_manager.persistence.knowledge_models import DecisionRevisionRow, KnowledgeRow
from work_manager.persistence.models import RelationshipRow, WorkItemRow
from work_manager.persistence.relationships import (
    RelationshipRepository,
    available_knowledge_ids,
)
from work_manager.persistence.shared import ReadScope, fetch_page


def _knowledge_columns(record: KnowledgeRecord) -> dict[str, object]:
    scope = record.scope
    structured = detail_content(record.details)
    decision = record.details if isinstance(record.details, DecisionDetails) else None
    assumption = (
        record.details if isinstance(record.details, AssumptionDetails) else None
    )
    risk = record.details if isinstance(record.details, RiskDetails) else None
    structured.pop("decision_type", None)
    structured.pop("review_at", None)
    return {
        "title": record.title.value,
        "content": record.content,
        "summary": record.summary,
        "scope_kind": scope.kind.value,
        "work_item_id": scope.resource_id
        if scope.kind is ScopeKind.WORK_ITEM
        else None,
        "collection_id": scope.resource_id
        if scope.kind is ScopeKind.COLLECTION
        else None,
        "external_scope": scope_document(scope).get("reference"),
        "details": structured,
        "references": reference_documents(record.references),
        "properties": record.metadata,
        "decision_type": decision.decision_type.value if decision else None,
        "decision_status": decision.status.value if decision else None,
        "accepted_by": decision.accepted_by if decision else None,
        "accepted_at": decision.accepted_at if decision else None,
        "accepted_content_revision": decision.accepted_content_revision
        if decision
        else None,
        "rejected_by": decision.rejected_by if decision else None,
        "rejected_at": decision.rejected_at if decision else None,
        "rejection_reason": decision.rejection_reason if decision else None,
        "assessment": assumption.assessment.value if assumption else None,
        "assessed_by": assumption.assessed_by if assumption else None,
        "assessed_at": assumption.assessed_at if assumption else None,
        "assessment_reason": assumption.assessment_reason if assumption else None,
        "review_at": assumption.review_at if assumption else None,
        "risk_status": risk.status.value if risk else None,
        "updated_at": record.updated_at,
        "archived_at": record.archived_at,
        "deleted_at": record.deleted_at,
        "version": record.version,
        "content_revision": record.content_revision,
    }


def _linked(
    statement: Select[KnowledgeRow],
    scope: UUID,
    kind: ResourceKind,
    identifier: UUID,
    *,
    available_only: bool,
) -> Select[KnowledgeRow]:
    row = aliased(RelationshipRow)
    subject = ResourceKind.KNOWLEDGE_RECORD.value
    outgoing = (
        (row.source_kind == subject)
        & (row.source_id == KnowledgeRow.id)
        & (row.target_kind == kind.value)
        & (row.target_id == identifier)
    )
    incoming = (
        (row.target_kind == subject)
        & (row.target_id == KnowledgeRow.id)
        & (row.source_kind == kind.value)
        & (row.source_id == identifier)
    )
    if available_only:
        work = WORK_HIERARCHY.available_ids(scope)
        knowledge = available_knowledge_ids(scope, work)
        endpoints = work if kind is ResourceKind.WORK_ITEM else knowledge
        outgoing &= row.target_id.in_(endpoints)
        incoming &= row.source_id.in_(endpoints)
        statement = statement.where(KnowledgeRow.id.in_(knowledge))
    return statement.where(
        select(row.id)
        .where(
            row.workspace_id == scope,
            row.deleted_at.is_(None),
            outgoing | incoming,
        )
        .correlate(KnowledgeRow)
        .exists()
    )


def knowledge_rows(
    scope: UUID, query: KnowledgeQuery, *, available_only: bool = False
) -> Select[KnowledgeRow]:
    statement = select(KnowledgeRow).where(KnowledgeRow.workspace_id == scope)
    for column, value in (
        (KnowledgeRow.kind, query.kind),
        (KnowledgeRow.decision_type, query.decision_type),
        (KnowledgeRow.decision_status, query.decision_status),
        (KnowledgeRow.scope_kind, query.scope_kind),
        (KnowledgeRow.assessment, query.assessment),
        (KnowledgeRow.risk_status, query.risk_status),
        (KnowledgeRow.source_work_item_id, query.source_work_item_id),
        (KnowledgeRow.created_by, query.created_by),
        (KnowledgeRow.title, query.title),
    ):
        if value is not None:
            statement = statement.where(column == value)
    if query.scope_resource_id is not None:
        statement = statement.where(
            or_(
                KnowledgeRow.work_item_id == query.scope_resource_id,
                KnowledgeRow.collection_id == query.scope_resource_id,
                (KnowledgeRow.scope_kind == ScopeKind.WORKSPACE.value)
                & (KnowledgeRow.workspace_id == query.scope_resource_id),
            )
        )
    if query.scope_reference is not None:
        reference = query.scope_reference
        statement = statement.where(
            KnowledgeRow.scope_kind == ScopeKind.EXTERNAL_RESOURCE.value,
            KnowledgeRow.external_scope["uri"].as_string() == reference.uri,
            KnowledgeRow.external_scope["revision"]
            .as_string()
            .is_not_distinct_from(reference.revision),
            KnowledgeRow.external_scope["anchor"]
            .as_string()
            .is_not_distinct_from(reference.anchor),
        )
    if query.archive_state is Visibility.ACTIVE:
        archive = KnowledgeRow.archived_at.is_(None)
        if query.include_governing_archived:
            archive = or_(
                archive, KnowledgeRow.decision_status == DecisionStatus.ACCEPTED.value
            )
        statement = statement.where(archive)
    elif query.archive_state is Visibility.ONLY:
        statement = statement.where(KnowledgeRow.archived_at.is_not(None))
    if query.deletion_state is Visibility.ACTIVE:
        statement = statement.where(KnowledgeRow.deleted_at.is_(None))
    elif query.deletion_state is Visibility.ONLY:
        statement = statement.where(KnowledgeRow.deleted_at.is_not(None))
    for column, start, end in (
        (KnowledgeRow.created_at, query.created_from, query.created_to),
        (KnowledgeRow.updated_at, query.updated_from, query.updated_to),
        (KnowledgeRow.review_at, query.review_from, query.review_to),
    ):
        if start is not None:
            statement = statement.where(column >= start)
        if end is not None:
            statement = statement.where(column <= end)
    if query.related_work_item_id is not None:
        statement = _linked(
            statement,
            scope,
            ResourceKind.WORK_ITEM,
            query.related_work_item_id,
            available_only=available_only,
        )
    if query.related_knowledge_id is not None:
        statement = _linked(
            statement,
            scope,
            ResourceKind.KNOWLEDGE_RECORD,
            query.related_knowledge_id,
            available_only=available_only,
        )
    if query.text is not None:
        needle = query.text.lower()
        statement = statement.where(
            or_(
                func.lower(KnowledgeRow.title).contains(needle, autoescape=True),
                func.lower(KnowledgeRow.content).contains(needle, autoescape=True),
            )
        )
    return statement


def sort_knowledge(
    statement: Select[KnowledgeRow], query: KnowledgeQuery
) -> Select[KnowledgeRow]:
    column = {
        SortField.CREATED_AT: KnowledgeRow.created_at,
        SortField.UPDATED_AT: KnowledgeRow.updated_at,
        SortField.TITLE: KnowledgeRow.title,
    }[query.sort]
    order = column.asc() if query.direction is SortDirection.ASC else column.desc()
    return statement.order_by(order, KnowledgeRow.id)


@dataclass(slots=True)
class KnowledgeRepository:
    _session: Session
    _writes: HistoryWrites
    _scope: ReadScope
    _relationships: RelationshipRepository

    def add_knowledge(self, record: KnowledgeRecord) -> None:
        self._session.add(
            KnowledgeRow(
                **_knowledge_columns(record),
                id=record.id,
                workspace_id=record.workspace_id,
                kind=record.kind.value,
                created_by=record.created_by,
                created_at=record.created_at,
                provenance=provenance_document(record.provenance),
                source_work_item_id=record.provenance.source_work_item_id,
                source_actor_id=record.provenance.source_actor_id,
                source_knowledge_record_id=record.provenance.source_knowledge_record_id,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(record)

    def get_knowledge(self, scope: UUID, identifier: UUID) -> KnowledgeRecord | None:
        value = self._session.scalar(
            select(KnowledgeRow).where(
                KnowledgeRow.workspace_id == scope,
                KnowledgeRow.id == identifier,
            )
        )
        return value.to_domain() if value is not None else None

    def save_knowledge(self, record: KnowledgeRecord, expected_version: int) -> bool:
        saved = (
            self._session.scalar(
                update(KnowledgeRow)
                .where(
                    KnowledgeRow.workspace_id == record.workspace_id,
                    KnowledgeRow.id == record.id,
                    KnowledgeRow.version == expected_version,
                )
                .values(**_knowledge_columns(record))
                .returning(KnowledgeRow.id)
            )
            is not None
        )
        return self._writes.stage_save(saved, record)

    def list_knowledge(
        self, scope: UUID, query: KnowledgeQuery
    ) -> Page[KnowledgeRecord]:
        return fetch_page(
            self._session,
            sort_knowledge(
                knowledge_rows(
                    scope, query, available_only=not self._scope.allows_history
                ),
                query,
            ),
            query,
            KnowledgeRow.to_domain,
        )

    def add_decision_revision(self, value: DecisionRevision) -> None:
        self._session.add(
            DecisionRevisionRow(
                workspace_id=value.workspace_id,
                record_id=value.record_id,
                content_revision=value.content_revision,
                snapshot=value.snapshot,
                recorded_by=value.recorded_by,
                recorded_at=value.recorded_at,
                reason=value.reason,
            )
        )
        self._session.flush()

    def get_decision_revision(
        self, scope: UUID, record_id: UUID, revision: int
    ) -> DecisionRevision | None:
        value = self._session.get(DecisionRevisionRow, (scope, record_id, revision))
        return value.to_domain() if value is not None else None

    def list_decision_revisions(
        self, scope: UUID, record_id: UUID, page: PageQuery
    ) -> Page[DecisionRevision]:
        return fetch_page(
            self._session,
            select(DecisionRevisionRow)
            .where(
                DecisionRevisionRow.workspace_id == scope,
                DecisionRevisionRow.record_id == record_id,
            )
            .order_by(DecisionRevisionRow.content_revision.desc()),
            page,
            DecisionRevisionRow.to_domain,
        )

    def applicable_knowledge(
        self,
        scope: UUID,
        item: WorkItem,
        query: KnowledgeQuery,
        options: ApplicabilityOptions,
        *,
        record_id: UUID | None = None,
    ) -> Page[ApplicableKnowledge]:
        return applicable_knowledge(
            self._session,
            sort_knowledge(
                knowledge_rows(
                    scope, query, available_only=not self._scope.allows_history
                ),
                query,
            ),
            scope,
            item,
            query,
            options,
            record_id=record_id,
        )

    def knowledge_summary(self, scope: UUID, query: KnowledgeQuery) -> KnowledgeSummary:
        items = knowledge_rows(
            scope, query, available_only=not self._scope.allows_history
        ).subquery()
        totals = self._session.execute(
            select(
                items.c.kind,
                items.c.decision_status,
                items.c.assessment,
                items.c.risk_status,
                func.count(),
            ).group_by(
                items.c.kind,
                items.c.decision_status,
                items.c.assessment,
                items.c.risk_status,
            )
        )
        total = 0
        kinds: dict[KnowledgeKind, int] = {}
        decisions: dict[DecisionStatus, int] = {}
        assumptions: dict[AssumptionAssessment, int] = {}
        risks: dict[RiskStatus, int] = {}
        for kind, status, assessment, risk, count in totals:
            record_kind = KnowledgeKind(kind)
            total += count
            kinds[record_kind] = kinds.get(record_kind, 0) + count
            if status is not None:
                state = DecisionStatus(status)
                decisions[state] = decisions.get(state, 0) + count
            if assessment is not None:
                result = AssumptionAssessment(assessment)
                assumptions[result] = assumptions.get(result, 0) + count
            if risk is not None:
                risk_state = RiskStatus(risk)
                risks[risk_state] = risks.get(risk_state, 0) + count
        return KnowledgeSummary(total, kinds, decisions, assumptions, risks)

    def knowledge_related_work(
        self,
        scope: UUID,
        query: RelationshipQuery,
        visibility: HierarchyPage,
    ) -> Page[RelatedWork]:
        rows = (
            self._relationships.relationship_rows(scope, query)
            .where(
                RelationshipRow.source_kind == "knowledge_record",
                RelationshipRow.target_kind == "work_item",
            )
            .join(
                WorkItemRow,
                (WorkItemRow.workspace_id == scope)
                & (WorkItemRow.id == RelationshipRow.target_id),
            )
            .where(*WORK_HIERARCHY.visible(WORK_HIERARCHY.table, scope, visibility))
        )
        ranked = (
            rows.order_by(None)
            .with_only_columns(
                RelationshipRow.id.label("id"),
                func.row_number()
                .over(
                    partition_by=RelationshipRow.target_id,
                    order_by=(RelationshipRow.created_at.desc(), RelationshipRow.id),
                )
                .label("position"),
            )
            .subquery()
        )
        rows = rows.where(
            RelationshipRow.id.in_(select(ranked.c.id).where(ranked.c.position == 1))
        )
        total = (
            self._session.scalar(
                select(func.count()).select_from(rows.order_by(None).subquery())
            )
            or 0
        )
        values = self._session.execute(
            rows.add_columns(WorkItemRow).limit(query.limit).offset(query.offset)
        )
        return Page(
            [
                RelatedWork(relation.to_domain(), work.to_domain())
                for relation, work in values
            ],
            total,
            query.limit,
            query.offset,
        )
