from collections import defaultdict
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Select, exists, func, select, update
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.selectable import CompoundSelect

from work_manager.application.outcomes.queries import (
    AssessmentQuery,
    CriterionQuery,
    EvidenceQuery,
)
from work_manager.application.queries import Page, PageQuery
from work_manager.core.documents import reference_documents
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import (
    AcceptanceCriterion,
    Assessment,
    CriterionAssessment,
    Evidence,
    EvidenceAssociation,
    OutcomeAcceptance,
    OutcomeAssessment,
    WorkDefinitionBaseline,
    WorkResult,
)
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.outcome_models import (
    AcceptanceRow,
    AssessmentCriterionRow,
    AssessmentEvidenceRow,
    AssessmentRow,
    BaselineCriterionRow,
    BaselineRow,
    CriterionRow,
    EvidenceAssociationRow,
    EvidenceCriterionRow,
    EvidenceRow,
    WorkResultRow,
)
from work_manager.persistence.shared import fetch_page

# The mapped tables use composite workspace references throughout. Domain records
# stay detached, including when several result sets are read in one transaction.


def _assessments_linked_to_evidence(
    scope: UUID, identifier: UUID
) -> CompoundSelect[UUID]:
    direct = (
        select(AssessmentEvidenceRow.assessment_id)
        .join(
            EvidenceAssociationRow,
            EvidenceAssociationRow.id == AssessmentEvidenceRow.association_id,
        )
        .where(
            AssessmentEvidenceRow.workspace_id == scope,
            EvidenceAssociationRow.evidence_id == identifier,
        )
    )
    aggregate = select(AssessmentCriterionRow.assessment_id).where(
        AssessmentCriterionRow.workspace_id == scope,
        AssessmentCriterionRow.criterion_assessment_id.in_(direct),
    )
    return direct.union(aggregate)


@dataclass(slots=True)
class OutcomeRepository:
    _session: Session
    _writes: HistoryWrites

    def list_criteria(
        self, scope: UUID, item: UUID, query: CriterionQuery
    ) -> Page[AcceptanceCriterion]:
        statement = select(CriterionRow).where(
            CriterionRow.workspace_id == scope, CriterionRow.work_item_id == item
        )
        if query.removed_only:
            statement = statement.where(CriterionRow.removed_at.is_not(None))
        elif not query.include_removed:
            statement = statement.where(CriterionRow.removed_at.is_(None))
        if query.required is not None:
            statement = statement.where(CriterionRow.required == query.required)
        return fetch_page(
            self._session,
            statement.order_by(CriterionRow.position, CriterionRow.id),
            query,
            CriterionRow.to_domain,
        )

    def active_criteria(self, scope: UUID, item: UUID) -> list[AcceptanceCriterion]:
        rows = self._session.scalars(
            select(CriterionRow)
            .where(
                CriterionRow.workspace_id == scope,
                CriterionRow.work_item_id == item,
                CriterionRow.removed_at.is_(None),
            )
            .order_by(CriterionRow.position, CriterionRow.id)
        )
        return [row.to_domain() for row in rows]

    def get_criterion(
        self, scope: UUID, identifier: UUID
    ) -> AcceptanceCriterion | None:
        row = self._session.scalar(
            select(CriterionRow).where(
                CriterionRow.workspace_id == scope,
                CriterionRow.id == identifier,
            )
        )
        return row.to_domain() if row is not None else None

    def add_criterion(self, value: AcceptanceCriterion) -> None:
        self._session.add(
            CriterionRow(
                id=value.id,
                workspace_id=value.workspace_id,
                work_item_id=value.work_item_id,
                title=value.title,
                description=value.description,
                required=value.required,
                position=value.position,
                properties=value.metadata,
                created_by=value.created_by,
                created_at=value.created_at,
                updated_at=value.updated_at,
                removed_at=value.removed_at,
                version=value.version,
                criterion_revision=value.criterion_revision,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(value)

    def save_criterion(self, value: AcceptanceCriterion, expected: int) -> bool:
        saved = (
            self._session.scalar(
                update(CriterionRow)
                .where(
                    CriterionRow.workspace_id == value.workspace_id,
                    CriterionRow.id == value.id,
                    CriterionRow.version == expected,
                )
                .values(
                    title=value.title,
                    description=value.description,
                    required=value.required,
                    position=value.position,
                    properties=value.metadata,
                    updated_at=value.updated_at,
                    removed_at=value.removed_at,
                    version=value.version,
                    criterion_revision=value.criterion_revision,
                )
                .returning(CriterionRow.id)
            )
            is not None
        )
        return self._writes.stage_save(saved, value)

    def add_baseline(self, value: WorkDefinitionBaseline) -> None:
        definition = value.definition
        scope, item, revision = (
            value.workspace_id,
            value.work_item_id,
            value.definition_revision,
        )
        self._session.add(
            BaselineRow(
                workspace_id=scope,
                work_item_id=item,
                definition_revision=revision,
                title=definition.title,
                description=definition.description,
                intent=definition.intent,
                expected_outcome=definition.expected_outcome,
                type_id=definition.type_id,
                reference_data=reference_documents(definition.references),
                captured_at=value.captured_at,
                captured_by=value.captured_by,
                criteria_count=len(value.criteria),
            )
        )
        self._session.flush()
        self._session.add_all(
            BaselineCriterionRow(
                workspace_id=scope,
                work_item_id=item,
                definition_revision=revision,
                criterion_id=entry.criterion_id,
                criterion_revision=entry.criterion_revision,
                title=entry.title,
                description=entry.description,
                required=entry.required,
            )
            for entry in value.criteria
        )
        self._session.flush()
        self._writes.stage_baseline(value)

    def get_baseline(
        self, scope: UUID, item: UUID, revision: int
    ) -> WorkDefinitionBaseline | None:
        row = self._session.get(BaselineRow, (scope, item, revision))
        return self._writes.baseline_value(row) if row is not None else None

    def list_baselines(
        self, scope: UUID, item: UUID, page: PageQuery
    ) -> Page[WorkDefinitionBaseline]:
        return fetch_page(
            self._session,
            select(BaselineRow)
            .where(BaselineRow.workspace_id == scope, BaselineRow.work_item_id == item)
            .order_by(BaselineRow.definition_revision.desc()),
            page,
            self._writes.baseline_value,
        )

    def result_sequence(self, scope: UUID, item: UUID) -> int:
        return (
            self._session.scalar(
                select(func.max(WorkResultRow.sequence)).where(
                    WorkResultRow.workspace_id == scope,
                    WorkResultRow.work_item_id == item,
                )
            )
            or 0
        )

    def add_work_result(self, value: WorkResult) -> None:
        self._session.add(
            WorkResultRow(
                id=value.id,
                workspace_id=value.workspace_id,
                work_item_id=value.work_item_id,
                definition_revision=value.definition_revision,
                summary=value.summary,
                details=value.details,
                limitations=list(value.limitations),
                reference_data=reference_documents(value.references),
                reported_by=value.reported_by,
                reported_at=value.reported_at,
                sequence=value.sequence,
                supersedes_id=value.supersedes_id,
                supersession_reason=value.supersession_reason,
            )
        )
        self._session.flush()

    def get_work_result(self, scope: UUID, identifier: UUID) -> WorkResult | None:
        row = self._session.scalar(
            select(WorkResultRow).where(
                WorkResultRow.workspace_id == scope,
                WorkResultRow.id == identifier,
            )
        )
        return row.to_domain() if row is not None else None

    def work_result_superseded(self, scope: UUID, identifier: UUID) -> bool:
        return bool(
            self._session.scalar(
                select(
                    exists().where(
                        WorkResultRow.workspace_id == scope,
                        WorkResultRow.supersedes_id == identifier,
                    )
                )
            )
        )

    def list_work_results(
        self,
        scope: UUID,
        item: UUID,
        revision: int | None,
        page: PageQuery,
        *,
        current: bool = False,
    ) -> Page[WorkResult]:
        statement = select(WorkResultRow).where(
            WorkResultRow.workspace_id == scope,
            WorkResultRow.work_item_id == item,
        )
        if revision is not None:
            statement = statement.where(WorkResultRow.definition_revision == revision)
        if current:
            replacement = aliased(WorkResultRow)
            statement = statement.where(
                ~select(replacement.id)
                .where(
                    replacement.workspace_id == scope,
                    replacement.supersedes_id == WorkResultRow.id,
                )
                .correlate(WorkResultRow)
                .exists()
            )
        return fetch_page(
            self._session,
            statement.order_by(WorkResultRow.sequence.desc()),
            page,
            WorkResultRow.to_domain,
        )

    def add_evidence(self, value: Evidence) -> None:
        self._session.add(
            EvidenceRow(
                id=value.id,
                workspace_id=value.workspace_id,
                work_item_id=value.work_item_id,
                definition_revision=value.definition_revision,
                kind=value.kind.value,
                title=value.title,
                summary=value.summary,
                content=value.content,
                observed_at=value.observed_at,
                recorded_at=value.recorded_at,
                recorded_by=value.recorded_by,
                source_actor_id=value.source_actor_id,
                work_result_id=value.work_result_id,
                claim=value.claim.value if value.claim is not None else None,
                reference_data=reference_documents(value.references),
                properties=value.metadata,
                supporting_evidence_ids=[
                    str(identifier) for identifier in value.supporting_evidence_ids
                ],
                supporting_result_ids=[
                    str(identifier) for identifier in value.supporting_result_ids
                ],
                replaces_evidence_id=value.replaces_evidence_id,
                status=value.status.value,
                version=value.version,
            )
        )
        self._session.flush()
        self._writes.stage_snapshot(value)

    def save_evidence_state(self, value: Evidence, expected: int) -> bool:
        saved = (
            self._session.scalar(
                update(EvidenceRow)
                .where(
                    EvidenceRow.workspace_id == value.workspace_id,
                    EvidenceRow.id == value.id,
                    EvidenceRow.version == expected,
                )
                .values(
                    status=value.status.value,
                    state_changed_at=value.state_changed_at,
                    state_changed_by=value.state_changed_by,
                    state_reason=value.state_reason,
                    version=value.version,
                )
                .returning(EvidenceRow.id)
            )
            is not None
        )
        return self._writes.stage_save(saved, value)

    def add_evidence_association(self, value: EvidenceAssociation) -> None:
        self._session.add(
            EvidenceAssociationRow(
                id=value.id,
                workspace_id=value.workspace_id,
                work_item_id=value.work_item_id,
                definition_revision=value.definition_revision,
                evidence_id=value.evidence_id,
                work_result_id=value.work_result_id,
                associated_by=value.associated_by,
                associated_at=value.associated_at,
                criteria_count=len(value.criterion_ids),
                reason=value.reason,
            )
        )
        self._session.flush()
        self._session.add_all(
            EvidenceCriterionRow(
                association_id=value.id,
                criterion_id=identifier,
                workspace_id=value.workspace_id,
                work_item_id=value.work_item_id,
                definition_revision=value.definition_revision,
            )
            for identifier in value.criterion_ids
        )
        self._session.flush()

    def _association(self, row: EvidenceAssociationRow) -> EvidenceAssociation:
        criteria = self._session.scalars(
            select(EvidenceCriterionRow.criterion_id)
            .where(
                EvidenceCriterionRow.association_id == row.id,
                EvidenceCriterionRow.workspace_id == row.workspace_id,
            )
            .order_by(EvidenceCriterionRow.criterion_id)
        )
        return row.to_domain(tuple(criteria))

    def _evidence(self, row: EvidenceRow) -> Evidence:
        association = self.evidence_association(
            row.workspace_id, row.id, row.definition_revision
        )
        return row.to_domain(
            association.criterion_ids if association is not None else ()
        )

    def get_evidence(self, scope: UUID, identifier: UUID) -> Evidence | None:
        row = self._session.scalar(
            select(EvidenceRow).where(
                EvidenceRow.workspace_id == scope,
                EvidenceRow.id == identifier,
            )
        )
        return self._evidence(row) if row is not None else None

    def get_evidence_association(
        self, scope: UUID, identifier: UUID
    ) -> EvidenceAssociation | None:
        row = self._session.scalar(
            select(EvidenceAssociationRow).where(
                EvidenceAssociationRow.workspace_id == scope,
                EvidenceAssociationRow.id == identifier,
            )
        )
        return self._association(row) if row is not None else None

    def evidence_association(
        self, scope: UUID, evidence: UUID, revision: int
    ) -> EvidenceAssociation | None:
        row = self._session.scalar(
            select(EvidenceAssociationRow).where(
                EvidenceAssociationRow.workspace_id == scope,
                EvidenceAssociationRow.evidence_id == evidence,
                EvidenceAssociationRow.definition_revision == revision,
            )
        )
        return self._association(row) if row is not None else None

    def _evidence_rows(self, scope: UUID, query: EvidenceQuery) -> Select[EvidenceRow]:
        statement = select(EvidenceRow).where(EvidenceRow.workspace_id == scope)
        for column, value in (
            (EvidenceRow.work_item_id, query.work_item_id),
            (EvidenceRow.kind, query.kind),
            (EvidenceRow.status, query.status),
            (EvidenceRow.recorded_by, query.recorded_by),
        ):
            if value is not None:
                statement = statement.where(column == value)
        if query.observed_from is not None:
            statement = statement.where(EvidenceRow.observed_at >= query.observed_from)
        if query.observed_to is not None:
            statement = statement.where(EvidenceRow.observed_at <= query.observed_to)
        return statement

    def list_evidence(self, scope: UUID, query: EvidenceQuery) -> Page[Evidence]:
        statement = self._evidence_rows(scope, query)
        if query.definition_revision is not None:
            statement = statement.where(
                EvidenceRow.definition_revision == query.definition_revision
            )
        if query.criterion_id is not None:
            match = (
                select(EvidenceAssociationRow.id)
                .join(
                    EvidenceCriterionRow,
                    EvidenceCriterionRow.association_id == EvidenceAssociationRow.id,
                )
                .where(
                    EvidenceAssociationRow.workspace_id == scope,
                    EvidenceAssociationRow.evidence_id == EvidenceRow.id,
                    EvidenceCriterionRow.criterion_id == query.criterion_id,
                )
            )
            if query.definition_revision is not None:
                match = match.where(
                    EvidenceAssociationRow.definition_revision
                    == query.definition_revision
                )
            statement = statement.where(match.exists())
        return fetch_page(
            self._session,
            statement.order_by(EvidenceRow.recorded_at.desc(), EvidenceRow.id),
            query,
            self._evidence,
        )

    def list_evidence_for_baseline(
        self,
        scope: UUID,
        item: UUID,
        revision: int,
        query: EvidenceQuery,
        *,
        historical: bool = False,
        include_reassociated_history: bool = True,
    ) -> Page[Evidence]:
        statement = self._evidence_rows(scope, query).where(
            EvidenceRow.work_item_id == item
        )
        link = select(EvidenceAssociationRow.id).where(
            EvidenceAssociationRow.workspace_id == scope,
            EvidenceAssociationRow.evidence_id == EvidenceRow.id,
            EvidenceAssociationRow.definition_revision == revision,
        )
        if query.criterion_id is not None:
            link = link.join(
                EvidenceCriterionRow,
                EvidenceCriterionRow.association_id == EvidenceAssociationRow.id,
            )
            link = link.where(EvidenceCriterionRow.criterion_id == query.criterion_id)
        replacement = aliased(WorkResultRow)
        invalid_result_link = link.where(
            select(replacement.id)
            .where(
                replacement.workspace_id == scope,
                replacement.supersedes_id == EvidenceAssociationRow.work_result_id,
            )
            .correlate(EvidenceAssociationRow)
            .exists()
        )
        if historical:
            if query.definition_revision is not None:
                statement = statement.where(
                    EvidenceRow.definition_revision == query.definition_revision
                )
            if query.criterion_id is not None:
                statement = statement.where(
                    select(EvidenceAssociationRow.id)
                    .join(
                        EvidenceCriterionRow,
                        EvidenceCriterionRow.association_id
                        == EvidenceAssociationRow.id,
                    )
                    .where(
                        EvidenceAssociationRow.workspace_id == scope,
                        EvidenceAssociationRow.evidence_id == EvidenceRow.id,
                        EvidenceCriterionRow.criterion_id == query.criterion_id,
                    )
                    .exists()
                )
            unavailable = (
                ~link.exists()
                | (EvidenceRow.status != "active")
                | invalid_result_link.exists()
            )
            statement = statement.where(
                unavailable | (EvidenceRow.definition_revision != revision)
                if include_reassociated_history
                else unavailable
            )
        else:
            statement = statement.where(link.exists())
            if query.current_availability:
                statement = statement.where(
                    EvidenceRow.status == "active", ~invalid_result_link.exists()
                )
        return fetch_page(
            self._session,
            statement.order_by(EvidenceRow.recorded_at.desc(), EvidenceRow.id),
            query,
            self._evidence,
        )

    def add_assessment(self, value: Assessment) -> None:
        fields = {
            "id": value.id,
            "workspace_id": value.workspace_id,
            "work_item_id": value.work_item_id,
            "definition_revision": value.definition_revision,
            "result": value.result.value,
            "rationale": value.rationale,
            "assessed_at": value.assessed_at,
            "assessed_by": value.assessed_by,
            "sequence": value.sequence,
            "previous_assessment_id": value.previous_assessment_id,
        }
        criterion = isinstance(value, CriterionAssessment)
        self._session.add(
            AssessmentRow(
                **fields,
                kind="criterion" if criterion else "outcome",
                criterion_id=value.criterion_id if criterion else None,
                criterion_revision=value.criterion_revision if criterion else None,
                summary="" if criterion else value.summary,
                work_result_id=None if criterion else value.work_result_id,
                criteria_count=0 if criterion else len(value.criterion_assessment_ids),
                evidence_count=len(value.evidence_association_ids),
            )
        )
        self._session.flush()
        self._session.add_all(
            AssessmentEvidenceRow(
                workspace_id=value.workspace_id,
                work_item_id=value.work_item_id,
                definition_revision=value.definition_revision,
                assessment_id=value.id,
                association_id=identifier,
            )
            for identifier in value.evidence_association_ids
        )
        if isinstance(value, OutcomeAssessment):
            self._session.add_all(
                AssessmentCriterionRow(
                    workspace_id=value.workspace_id,
                    work_item_id=value.work_item_id,
                    definition_revision=value.definition_revision,
                    assessment_id=value.id,
                    criterion_assessment_id=identifier,
                )
                for identifier in value.criterion_assessment_ids
            )
        self._session.flush()

    def _assessment(self, row: AssessmentRow) -> Assessment:
        return self._assessments([row])[0]

    def _assessments(self, rows: list[AssessmentRow]) -> list[Assessment]:
        identifiers = [row.id for row in rows]
        evidence: dict[UUID, list[tuple[UUID, UUID]]] = defaultdict(list)
        criteria: dict[UUID, list[UUID]] = defaultdict(list)
        for owner, identifier, association in self._session.execute(
            select(
                AssessmentEvidenceRow.assessment_id,
                EvidenceAssociationRow.evidence_id,
                EvidenceAssociationRow.id,
            )
            .join(
                EvidenceAssociationRow,
                EvidenceAssociationRow.id == AssessmentEvidenceRow.association_id,
            )
            .where(AssessmentEvidenceRow.assessment_id.in_(identifiers))
            .order_by(EvidenceAssociationRow.evidence_id)
        ):
            evidence[owner].append((identifier, association))
        for owner, selected in self._session.execute(
            select(
                AssessmentCriterionRow.assessment_id,
                AssessmentCriterionRow.criterion_assessment_id,
            )
            .where(AssessmentCriterionRow.assessment_id.in_(identifiers))
            .order_by(AssessmentCriterionRow.criterion_assessment_id)
        ):
            criteria[owner].append(selected)
        return [
            row.to_domain(tuple(evidence[row.id]), tuple(criteria[row.id]))
            for row in rows
        ]

    def get_assessment(self, scope: UUID, identifier: UUID) -> Assessment | None:
        row = self._session.scalar(
            select(AssessmentRow).where(
                AssessmentRow.workspace_id == scope,
                AssessmentRow.id == identifier,
            )
        )
        return self._assessment(row) if row is not None else None

    def _assessment_rows(
        self, scope: UUID, query: AssessmentQuery
    ) -> Select[AssessmentRow]:
        statement = select(AssessmentRow).where(AssessmentRow.workspace_id == scope)
        for column, value in (
            (AssessmentRow.work_item_id, query.work_item_id),
            (AssessmentRow.definition_revision, query.definition_revision),
            (AssessmentRow.criterion_id, query.criterion_id),
            (AssessmentRow.kind, query.kind),
            (AssessmentRow.result, query.result),
        ):
            if value is not None:
                statement = statement.where(column == value)
        return statement

    def list_assessments(self, scope: UUID, query: AssessmentQuery) -> Page[Assessment]:
        rows = self._assessment_rows(scope, query).order_by(
            AssessmentRow.assessed_at.desc(), AssessmentRow.id
        )
        total = (
            self._session.scalar(
                select(func.count()).select_from(rows.order_by(None).subquery())
            )
            or 0
        )
        data = self._assessments(
            list(self._session.scalars(rows.limit(query.limit).offset(query.offset)))
        )
        return Page(data, total, query.limit, query.offset)

    def latest_assessment(
        self,
        scope: UUID,
        item: UUID,
        revision: int,
        target_criterion: UUID | None,
    ) -> Assessment | None:
        row = self._session.scalar(
            select(AssessmentRow)
            .where(
                AssessmentRow.workspace_id == scope,
                AssessmentRow.work_item_id == item,
                AssessmentRow.definition_revision == revision,
                AssessmentRow.criterion_id == target_criterion,
            )
            .order_by(AssessmentRow.sequence.desc())
            .limit(1)
        )
        return self._assessment(row) if row is not None else None

    def latest_work_assessments(
        self, scope: UUID, item: UUID, revision: int
    ) -> list[Assessment]:
        # Keep the most recent period per target, including one historical
        # assessment when no assessment exists at the current definition.
        ranked = (
            select(
                AssessmentRow.id,
                func.row_number()
                .over(
                    partition_by=AssessmentRow.criterion_id,
                    order_by=(
                        AssessmentRow.definition_revision.desc(),
                        AssessmentRow.sequence.desc(),
                    ),
                )
                .label("rank"),
            )
            .where(
                AssessmentRow.workspace_id == scope,
                AssessmentRow.work_item_id == item,
                AssessmentRow.definition_revision <= revision,
            )
            .subquery()
        )
        selected = select(ranked.c.id).where(ranked.c.rank == 1)
        return self._assessments(
            list(
                self._session.scalars(
                    select(AssessmentRow).where(
                        AssessmentRow.workspace_id == scope,
                        AssessmentRow.id.in_(selected),
                    )
                )
            )
        )

    def add_acceptance(self, value: OutcomeAcceptance) -> None:
        self._session.add(
            AcceptanceRow(
                id=value.id,
                workspace_id=value.workspace_id,
                work_item_id=value.work_item_id,
                definition_revision=value.definition_revision,
                decision=value.decision.value,
                reason=value.reason,
                outcome_assessment_id=value.outcome_assessment_id,
                work_result_id=value.work_result_id,
                previous_acceptance_id=value.previous_acceptance_id,
                decided_at=value.decided_at,
                decided_by=value.decided_by,
                sequence=value.sequence,
                exception=outcome_document(value.exception)
                if value.exception is not None
                else None,
            )
        )
        self._session.flush()

    def latest_acceptance(self, scope: UUID, item: UUID) -> OutcomeAcceptance | None:
        row = self._session.scalar(
            select(AcceptanceRow)
            .where(
                AcceptanceRow.workspace_id == scope,
                AcceptanceRow.work_item_id == item,
            )
            .order_by(AcceptanceRow.sequence.desc())
            .limit(1)
        )
        return row.to_domain() if row is not None else None

    def list_acceptances(
        self, scope: UUID, item: UUID, page: PageQuery
    ) -> Page[OutcomeAcceptance]:
        return fetch_page(
            self._session,
            select(AcceptanceRow)
            .where(
                AcceptanceRow.workspace_id == scope,
                AcceptanceRow.work_item_id == item,
            )
            .order_by(AcceptanceRow.sequence.desc()),
            page,
            AcceptanceRow.to_domain,
        )

    def assessment_evidence_impact(
        self,
        scope: UUID,
        identifier: UUID,
        page: PageQuery,
    ) -> Page[Assessment]:
        statement = (
            select(AssessmentRow)
            .where(
                AssessmentRow.workspace_id == scope,
                AssessmentRow.id.in_(
                    _assessments_linked_to_evidence(scope, identifier)
                ),
            )
            .order_by(AssessmentRow.assessed_at.desc(), AssessmentRow.id)
        )
        return fetch_page(self._session, statement, page, self._assessment)

    def acceptance_evidence_impact(
        self,
        scope: UUID,
        identifier: UUID,
        page: PageQuery,
    ) -> Page[OutcomeAcceptance]:
        statement = (
            select(AcceptanceRow)
            .where(
                AcceptanceRow.workspace_id == scope,
                AcceptanceRow.outcome_assessment_id.in_(
                    _assessments_linked_to_evidence(scope, identifier)
                ),
            )
            .order_by(AcceptanceRow.decided_at.desc(), AcceptanceRow.id)
        )
        return fetch_page(self._session, statement, page, AcceptanceRow.to_domain)

    def work_result_impact(
        self,
        scope: UUID,
        identifier: UUID,
        page: PageQuery,
    ) -> tuple[Page[Evidence], Page[Assessment], Page[OutcomeAcceptance]]:
        links = select(EvidenceAssociationRow.id).where(
            EvidenceAssociationRow.workspace_id == scope,
            EvidenceAssociationRow.work_result_id == identifier,
        )
        evidence_ids = links.with_only_columns(EvidenceAssociationRow.evidence_id)
        evidence = (
            select(EvidenceRow)
            .where(EvidenceRow.workspace_id == scope, EvidenceRow.id.in_(evidence_ids))
            .order_by(EvidenceRow.recorded_at.desc(), EvidenceRow.id)
        )
        criterion = select(AssessmentEvidenceRow.assessment_id).where(
            AssessmentEvidenceRow.workspace_id == scope,
            AssessmentEvidenceRow.association_id.in_(links),
        )
        aggregate = select(AssessmentCriterionRow.assessment_id).where(
            AssessmentCriterionRow.workspace_id == scope,
            AssessmentCriterionRow.criterion_assessment_id.in_(criterion),
        )
        direct = select(AssessmentRow.id).where(
            AssessmentRow.workspace_id == scope,
            AssessmentRow.work_result_id == identifier,
        )
        assessment_ids = criterion.union(aggregate, direct)
        assessments = (
            select(AssessmentRow)
            .where(
                AssessmentRow.workspace_id == scope,
                AssessmentRow.id.in_(assessment_ids),
            )
            .order_by(AssessmentRow.assessed_at.desc(), AssessmentRow.id)
        )
        accepted = (
            select(AcceptanceRow)
            .where(
                AcceptanceRow.workspace_id == scope,
                (AcceptanceRow.work_result_id == identifier)
                | AcceptanceRow.outcome_assessment_id.in_(assessment_ids),
            )
            .order_by(AcceptanceRow.decided_at.desc(), AcceptanceRow.id)
        )
        return (
            fetch_page(self._session, evidence, page, self._evidence),
            fetch_page(self._session, assessments, page, self._assessment),
            fetch_page(self._session, accepted, page, AcceptanceRow.to_domain),
        )
