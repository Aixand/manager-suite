from datetime import datetime
from typing import TYPE_CHECKING, TypedDict
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from work_manager.application.validation import ExternalReferenceInput, to_references
from work_manager.core.outcomes import (
    AcceptanceCriterion,
    AcceptanceDecision,
    Assessment,
    AssessmentKind,
    BaselineCriterion,
    CriterionAssessment,
    CriterionResult,
    Evidence,
    EvidenceAssociation,
    EvidenceClaim,
    EvidenceKind,
    EvidenceState,
    OutcomeAcceptance,
    OutcomeAssessment,
    OutcomeResult,
    VerificationSummary,
    WorkDefinition,
    WorkDefinitionBaseline,
    WorkResult,
)
from work_manager.persistence.models import Base, optional_stored_utc, stored_utc

if TYPE_CHECKING:
    from work_manager.core.shared import JsonObject
else:
    JsonObject = dict[str, object]

_REFS = TypeAdapter(list[ExternalReferenceInput])
_VERIFICATION = TypeAdapter(VerificationSummary)
BASELINE = ("workspace_id", "work_item_id", "definition_revision")


def scoped_fk(column: str, table: str, name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["workspace_id", column],
        [f"{table}.workspace_id", f"{table}.id"],
        name=name,
    )


def baseline_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        BASELINE,
        [f"work_definition_baselines.{c}" for c in BASELINE],
        name=f"fk_{table}_baseline",
    )


def baseline_record_fk(
    column: str,
    table: str,
    name: str,
) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        [*BASELINE, column],
        [f"{table}.{c}" for c in (*BASELINE, "id")],
        name=name,
    )


class BaselineRow(Base):
    __tablename__ = "work_definition_baselines"
    __table_args__ = (
        scoped_fk("work_item_id", "work_items", "fk_definition_work"),
        scoped_fk("captured_by", "actors", "fk_definition_capture_actor"),
        scoped_fk("type_id", "work_types", "fk_definition_type"),
        CheckConstraint(
            "definition_revision >= 1 AND criteria_count >= 0",
            name="ck_baseline_revision",
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    work_item_id: Mapped[UUID] = mapped_column(primary_key=True)
    definition_revision: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    intent: Mapped[str | None] = mapped_column(Text)
    expected_outcome: Mapped[str | None] = mapped_column(Text)
    type_id: Mapped[UUID]
    reference_data: Mapped[list[object]] = mapped_column("reference_data", JSON)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    captured_by: Mapped[UUID | None]
    criteria_count: Mapped[int]

    def to_domain(
        self, criteria: tuple[BaselineCriterion, ...]
    ) -> WorkDefinitionBaseline:
        return WorkDefinitionBaseline(
            self.workspace_id,
            self.work_item_id,
            self.definition_revision,
            WorkDefinition(
                self.title,
                self.description,
                self.intent,
                self.expected_outcome,
                self.type_id,
                to_references(_REFS.validate_python(self.reference_data)),
            ),
            criteria,
            stored_utc(self.captured_at),
            self.captured_by,
        )


class CriterionRow(Base):
    __tablename__ = "acceptance_criteria"
    __table_args__ = (
        scoped_fk("work_item_id", "work_items", "fk_criterion_work"),
        scoped_fk("created_by", "actors", "fk_criterion_creator"),
        UniqueConstraint(
            "workspace_id", "work_item_id", "id", name="uq_criterion_scope"
        ),
        UniqueConstraint("workspace_id", "id", name="uq_criterion_activity_scope"),
        CheckConstraint(
            "version >= criterion_revision AND criterion_revision >= 1",
            name="ck_criterion_versions",
        ),
        CheckConstraint("length(trim(title)) > 0", name="ck_criterion_title"),
        Index(
            "ix_criterion_work_order",
            "workspace_id",
            "work_item_id",
            "removed_at",
            "position",
            "id",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    work_item_id: Mapped[UUID]
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    required: Mapped[bool]
    position: Mapped[str] = mapped_column(Text)
    properties: Mapped[JsonObject] = mapped_column("metadata", JSON)
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int]
    criterion_revision: Mapped[int]

    def to_domain(self) -> AcceptanceCriterion:
        return AcceptanceCriterion(
            id=self.id,
            workspace_id=self.workspace_id,
            work_item_id=self.work_item_id,
            title=self.title,
            description=self.description,
            required=self.required,
            position=self.position,
            metadata=self.properties,
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            removed_at=optional_stored_utc(self.removed_at),
            version=self.version,
            criterion_revision=self.criterion_revision,
        )


class BaselineCriterionRow(Base):
    __tablename__ = "baseline_criteria"
    __table_args__ = (
        baseline_fk("baseline_criteria"),
        ForeignKeyConstraint(
            ["workspace_id", "work_item_id", "criterion_id"],
            [
                "acceptance_criteria.workspace_id",
                "acceptance_criteria.work_item_id",
                "acceptance_criteria.id",
            ],
            name="fk_baseline_criterion_identity",
        ),
        UniqueConstraint(
            *BASELINE,
            "criterion_id",
            "criterion_revision",
            name="uq_baseline_criterion_revision",
        ),
        CheckConstraint(
            "criterion_revision >= 1", name="ck_baseline_criterion_revision"
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    work_item_id: Mapped[UUID] = mapped_column(primary_key=True)
    definition_revision: Mapped[int] = mapped_column(primary_key=True)
    criterion_id: Mapped[UUID] = mapped_column(primary_key=True)
    criterion_revision: Mapped[int]
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    required: Mapped[bool]

    def to_domain(self) -> BaselineCriterion:
        return BaselineCriterion(
            self.criterion_id,
            self.criterion_revision,
            self.title,
            self.description,
            self.required,
        )


class _OutcomeRecord:
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    work_item_id: Mapped[UUID]
    definition_revision: Mapped[int]


class WorkResultRow(_OutcomeRecord, Base):
    __tablename__ = "work_results"
    __table_args__ = (
        baseline_fk("result"),
        scoped_fk("reported_by", "actors", "fk_result_actor"),
        scoped_fk("supersedes_id", "work_results", "fk_result_supersedes"),
        UniqueConstraint("workspace_id", "id", name="uq_result_scope"),
        UniqueConstraint(*BASELINE, "id", name="uq_result_definition"),
        UniqueConstraint(
            "workspace_id", "work_item_id", "sequence", name="uq_result_sequence"
        ),
        UniqueConstraint("workspace_id", "supersedes_id", name="uq_result_replacement"),
        Index("ix_result_baseline", *BASELINE, "sequence"),
        CheckConstraint(
            "sequence >= 1 AND length(trim(summary)) > 0", name="ck_result_content"
        ),
        CheckConstraint(
            "(supersedes_id IS NULL AND supersession_reason IS NULL) OR "
            "(supersedes_id IS NOT NULL AND supersedes_id <> id "
            "AND coalesce(length(trim(supersession_reason)), 0)>0)",
            name="ck_result_replacement",
        ),
    )
    summary: Mapped[str] = mapped_column(Text)
    details: Mapped[str] = mapped_column(Text)
    limitations: Mapped[list[str]] = mapped_column(JSON)
    reference_data: Mapped[list[object]] = mapped_column(JSON)
    reported_by: Mapped[UUID]
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sequence: Mapped[int]
    supersedes_id: Mapped[UUID | None]
    supersession_reason: Mapped[str | None] = mapped_column(Text)

    def to_domain(self) -> WorkResult:
        return WorkResult(
            id=self.id,
            workspace_id=self.workspace_id,
            work_item_id=self.work_item_id,
            definition_revision=self.definition_revision,
            summary=self.summary,
            details=self.details,
            limitations=tuple(self.limitations),
            reported_by=self.reported_by,
            reported_at=stored_utc(self.reported_at),
            sequence=self.sequence,
            references=to_references(_REFS.validate_python(self.reference_data)),
            supersedes_id=self.supersedes_id,
            supersession_reason=self.supersession_reason,
        )


class EvidenceRow(_OutcomeRecord, Base):
    __tablename__ = "evidence"
    __table_args__ = (
        baseline_fk("evidence"),
        scoped_fk("recorded_by", "actors", "fk_evidence_recorder"),
        scoped_fk("source_actor_id", "actors", "fk_evidence_source_actor"),
        scoped_fk("state_changed_by", "actors", "fk_evidence_state_actor"),
        scoped_fk("replaces_evidence_id", "evidence", "fk_evidence_replacement"),
        baseline_record_fk("work_result_id", "work_results", "fk_evidence_work_result"),
        UniqueConstraint("workspace_id", "id", name="uq_evidence_scope"),
        UniqueConstraint("workspace_id", "work_item_id", "id", name="uq_evidence_work"),
        Index("ix_evidence_definition", *BASELINE, "recorded_at", "id"),
        Index("ix_evidence_kind", "workspace_id", "kind"),
        Index("ix_evidence_state", "workspace_id", "status"),
        Index("ix_evidence_actor", "workspace_id", "recorded_by"),
        Index("ix_evidence_observation", "workspace_id", "observed_at", "id"),
        CheckConstraint(
            "kind IN ('test_result','inspection','review','measurement','artifact',"
            "'demonstration','observation','external_report','attestation','other')",
            name="ck_evidence_kind",
        ),
        CheckConstraint(
            "claim IN ('supporting','contradictory','inconclusive')",
            name="ck_evidence_claim",
        ),
        CheckConstraint(
            "(status = 'active' AND state_changed_at IS NULL "
            "AND state_changed_by IS NULL "
            "AND state_reason IS NULL) OR (status IN ('withdrawn','invalidated') "
            "AND state_changed_at IS NOT NULL AND state_changed_by IS NOT NULL "
            "AND coalesce(length(trim(state_reason)),0)>0)",
            name="ck_evidence_state",
        ),
        CheckConstraint(
            "length(trim(title)) > 0 AND version >= 1 AND (length(trim(summary)) > 0 "
            "OR length(trim(content)) > 0 OR json_array_length(reference_data) > 0)",
            name="ck_evidence_content",
        ),
    )
    kind: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    claim: Mapped[str | None] = mapped_column(Text)
    reference_data: Mapped[list[object]] = mapped_column(JSON)
    supporting_evidence_ids: Mapped[list[str]] = mapped_column(JSON)
    supporting_result_ids: Mapped[list[str]] = mapped_column(JSON)
    source_actor_id: Mapped[UUID | None]
    work_result_id: Mapped[UUID | None]
    replaces_evidence_id: Mapped[UUID | None]
    properties: Mapped[JsonObject] = mapped_column("metadata", JSON)
    recorded_by: Mapped[UUID]
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text)
    state_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_changed_by: Mapped[UUID | None]
    state_reason: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int]

    def to_domain(self, criterion_ids: tuple[UUID, ...]) -> Evidence:
        return Evidence(
            id=self.id,
            workspace_id=self.workspace_id,
            work_item_id=self.work_item_id,
            definition_revision=self.definition_revision,
            kind=EvidenceKind(self.kind),
            title=self.title,
            summary=self.summary,
            content=self.content,
            claim=EvidenceClaim(self.claim) if self.claim is not None else None,
            references=to_references(_REFS.validate_python(self.reference_data)),
            criterion_ids=criterion_ids,
            metadata=self.properties,
            source_actor_id=self.source_actor_id,
            supporting_evidence_ids=tuple(
                UUID(value) for value in self.supporting_evidence_ids
            ),
            supporting_result_ids=tuple(
                UUID(value) for value in self.supporting_result_ids
            ),
            work_result_id=self.work_result_id,
            replaces_evidence_id=self.replaces_evidence_id,
            recorded_at=stored_utc(self.recorded_at),
            recorded_by=self.recorded_by,
            observed_at=optional_stored_utc(self.observed_at),
            status=EvidenceState(self.status),
            state_changed_at=optional_stored_utc(self.state_changed_at),
            state_changed_by=self.state_changed_by,
            state_reason=self.state_reason,
            version=self.version,
        )


class EvidenceAssociationRow(_OutcomeRecord, Base):
    __tablename__ = "evidence_associations"
    __table_args__ = (
        baseline_fk("evidence_association"),
        ForeignKeyConstraint(
            ["workspace_id", "work_item_id", "evidence_id"],
            ["evidence.workspace_id", "evidence.work_item_id", "evidence.id"],
            name="fk_association_evidence",
        ),
        scoped_fk("associated_by", "actors", "fk_evidence_association_actor"),
        baseline_record_fk("work_result_id", "work_results", "fk_association_result"),
        UniqueConstraint(*BASELINE, "evidence_id", name="uq_evidence_association"),
        UniqueConstraint(*BASELINE, "id", name="uq_association_definition"),
        Index("ix_evidence_association_target", *BASELINE, "associated_at", "id"),
        Index("ix_evidence_association_record", "workspace_id", "evidence_id"),
    )
    evidence_id: Mapped[UUID]
    work_result_id: Mapped[UUID | None]
    associated_by: Mapped[UUID]
    associated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    criteria_count: Mapped[int]
    reason: Mapped[str | None] = mapped_column(Text)

    def to_domain(self, criterion_ids: tuple[UUID, ...]) -> EvidenceAssociation:
        return EvidenceAssociation(
            self.id,
            self.workspace_id,
            self.work_item_id,
            self.definition_revision,
            self.evidence_id,
            self.work_result_id,
            criterion_ids,
            stored_utc(self.associated_at),
            self.associated_by,
            self.reason,
        )


class EvidenceCriterionRow(Base):
    __tablename__ = "evidence_criteria"
    __table_args__ = (
        baseline_record_fk(
            "association_id",
            "evidence_associations",
            "fk_evidence_criterion_association",
        ),
        ForeignKeyConstraint(
            [*BASELINE, "criterion_id"],
            [f"baseline_criteria.{c}" for c in (*BASELINE, "criterion_id")],
            name="fk_evidence_baseline_criterion",
        ),
        Index(
            "ix_evidence_criterion", "workspace_id", "criterion_id", "association_id"
        ),
    )
    association_id: Mapped[UUID] = mapped_column(primary_key=True)
    criterion_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    work_item_id: Mapped[UUID]
    definition_revision: Mapped[int]


class _EvaluationFields(TypedDict):
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    definition_revision: int
    rationale: str
    assessed_by: UUID
    assessed_at: datetime
    sequence: int
    previous_assessment_id: UUID | None
    evidence_ids: tuple[UUID, ...]
    evidence_association_ids: tuple[UUID, ...]


class AssessmentRow(_OutcomeRecord, Base):
    __tablename__ = "outcome_evaluations"
    __table_args__ = (
        baseline_fk("evaluation"),
        scoped_fk("assessed_by", "actors", "fk_evaluation_actor"),
        baseline_record_fk(
            "work_result_id", "work_results", "fk_evaluation_work_result"
        ),
        baseline_record_fk(
            "previous_assessment_id", "outcome_evaluations", "fk_evaluation_previous"
        ),
        ForeignKeyConstraint(
            [*BASELINE, "criterion_id", "criterion_revision"],
            [
                f"baseline_criteria.{c}"
                for c in (*BASELINE, "criterion_id", "criterion_revision")
            ],
            name="fk_evaluation_exact_criterion",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_evaluation_scope"),
        UniqueConstraint(*BASELINE, "id", name="uq_evaluation_definition"),
        UniqueConstraint(
            "workspace_id", "previous_assessment_id", name="uq_evaluation_next"
        ),
        Index(
            "uq_criterion_evaluation_sequence",
            *BASELINE,
            "criterion_id",
            "sequence",
            unique=True,
            sqlite_where=text("kind = 'criterion'"),
        ),
        Index(
            "uq_outcome_evaluation_sequence",
            *BASELINE,
            "sequence",
            unique=True,
            sqlite_where=text("kind = 'outcome'"),
        ),
        Index(
            "ix_evaluation_work_time",
            "workspace_id",
            "work_item_id",
            "assessed_at",
            "id",
        ),
        CheckConstraint(
            "sequence >= 1 AND length(trim(rationale)) > 0",
            name="ck_evaluation_content",
        ),
        CheckConstraint(
            "(kind = 'criterion' AND criterion_id IS NOT NULL AND criterion_revision"
            " IS NOT NULL AND work_result_id IS NULL AND result IN "
            "('satisfied','unsatisfied','inconclusive','not_applicable')) OR "
            "(kind = 'outcome' AND criterion_id IS NULL AND criterion_revision IS NULL "
            "AND result IN ('achieved','partially_achieved',"
            "'not_achieved','inconclusive'))",
            name="ck_evaluation_type",
        ),
    )
    kind: Mapped[str] = mapped_column(Text)
    result: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    criterion_id: Mapped[UUID | None]
    criterion_revision: Mapped[int | None]
    work_result_id: Mapped[UUID | None]
    previous_assessment_id: Mapped[UUID | None]
    assessed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    assessed_by: Mapped[UUID]
    sequence: Mapped[int]
    evidence_count: Mapped[int]
    criteria_count: Mapped[int]

    def to_domain(
        self,
        evidence: tuple[tuple[UUID, UUID], ...],
        criteria: tuple[UUID, ...],
    ) -> Assessment:
        common: _EvaluationFields = {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "work_item_id": self.work_item_id,
            "definition_revision": self.definition_revision,
            "rationale": self.rationale,
            "assessed_by": self.assessed_by,
            "assessed_at": stored_utc(self.assessed_at),
            "sequence": self.sequence,
            "previous_assessment_id": self.previous_assessment_id,
            "evidence_ids": tuple(value for value, _ in evidence),
            "evidence_association_ids": tuple(link for _, link in evidence),
        }
        if self.kind == AssessmentKind.CRITERION.value:
            assert self.criterion_id is not None and self.criterion_revision is not None
            return CriterionAssessment(
                **common,
                criterion_id=self.criterion_id,
                criterion_revision=self.criterion_revision,
                result=CriterionResult(self.result),
            )
        return OutcomeAssessment(
            **common,
            result=OutcomeResult(self.result),
            summary=self.summary,
            work_result_id=self.work_result_id,
            criterion_assessment_ids=criteria,
        )


class AssessmentEvidenceRow(Base):
    __tablename__ = "evaluation_evidence"
    __table_args__ = (
        baseline_record_fk(
            "assessment_id", "outcome_evaluations", "fk_assessment_evidence_owner"
        ),
        baseline_record_fk(
            "association_id",
            "evidence_associations",
            "fk_assessment_evidence_assertion",
        ),
        Index(
            "ix_assessment_evidence_reference",
            "workspace_id",
            "association_id",
            "assessment_id",
        ),
    )
    assessment_id: Mapped[UUID] = mapped_column(primary_key=True)
    association_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    work_item_id: Mapped[UUID]
    definition_revision: Mapped[int]


class AssessmentCriterionRow(Base):
    __tablename__ = "evaluation_criteria"
    __table_args__ = (
        baseline_record_fk(
            "assessment_id", "outcome_evaluations", "fk_assessment_criteria_owner"
        ),
        baseline_record_fk(
            "criterion_assessment_id",
            "outcome_evaluations",
            "fk_assessment_criteria_reference",
        ),
        Index(
            "ix_assessment_in_aggregate",
            "workspace_id",
            "criterion_assessment_id",
            "assessment_id",
        ),
        CheckConstraint(
            "assessment_id <> criterion_assessment_id", name="ck_evaluation_no_self"
        ),
    )
    assessment_id: Mapped[UUID] = mapped_column(primary_key=True)
    criterion_assessment_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    work_item_id: Mapped[UUID]
    definition_revision: Mapped[int]


class AcceptanceRow(_OutcomeRecord, Base):
    __tablename__ = "outcome_acceptances"
    __table_args__ = (
        baseline_fk("acceptance"),
        scoped_fk("decided_by", "actors", "fk_acceptance_actor"),
        baseline_record_fk(
            "outcome_assessment_id", "outcome_evaluations", "fk_acceptance_assessment"
        ),
        baseline_record_fk("work_result_id", "work_results", "fk_acceptance_result"),
        scoped_fk(
            "previous_acceptance_id", "outcome_acceptances", "fk_acceptance_previous"
        ),
        UniqueConstraint("workspace_id", "id", name="uq_acceptance_scope"),
        UniqueConstraint(
            "workspace_id", "work_item_id", "sequence", name="uq_acceptance_sequence"
        ),
        UniqueConstraint(
            "workspace_id", "previous_acceptance_id", name="uq_acceptance_next"
        ),
        Index("ix_acceptance_definition", *BASELINE, "sequence"),
        Index("ix_acceptance_time", "workspace_id", "decided_at", "id"),
        CheckConstraint(
            "decision IN ('accepted','rejected','withdrawn') AND sequence >= 1 AND "
            "((decision = 'accepted' AND exception IS NULL "
            "AND outcome_assessment_id IS NOT NULL) OR "
            "((decision <> 'accepted' OR exception IS NOT NULL) "
            "AND coalesce(length(trim(reason)),0) > 0))",
            name="ck_acceptance_decision",
        ),
    )
    decision: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    outcome_assessment_id: Mapped[UUID | None]
    work_result_id: Mapped[UUID | None]
    previous_acceptance_id: Mapped[UUID | None]
    decided_by: Mapped[UUID]
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sequence: Mapped[int]
    exception: Mapped[JsonObject | None] = mapped_column(JSON(none_as_null=True))

    def to_domain(self) -> OutcomeAcceptance:
        return OutcomeAcceptance(
            id=self.id,
            workspace_id=self.workspace_id,
            work_item_id=self.work_item_id,
            definition_revision=self.definition_revision,
            decision=AcceptanceDecision(self.decision),
            decided_by=self.decided_by,
            decided_at=stored_utc(self.decided_at),
            sequence=self.sequence,
            reason=self.reason,
            outcome_assessment_id=self.outcome_assessment_id,
            work_result_id=self.work_result_id,
            previous_acceptance_id=self.previous_acceptance_id,
            exception=_VERIFICATION.validate_python(self.exception)
            if self.exception is not None
            else None,
        )
