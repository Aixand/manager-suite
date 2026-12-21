from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from work_manager.core.shared import JsonObject, empty_metadata
from work_manager.core.work import ExternalReference, WorkItem


@dataclass(frozen=True, slots=True)
class WorkDefinition:
    title: str
    description: str
    intent: str | None
    expected_outcome: str | None
    type_id: UUID
    references: tuple[ExternalReference, ...]

    @classmethod
    def from_item(cls, item: WorkItem) -> "WorkDefinition":
        return cls(
            item.title.value,
            item.description,
            item.intent,
            item.expected_outcome,
            item.type_id,
            item.references,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class AcceptanceCriterion:
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    title: str
    description: str
    required: bool
    position: str
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    version: int = 1
    criterion_revision: int = 1
    removed_at: datetime | None = None
    metadata: JsonObject = field(default_factory=empty_metadata)


@dataclass(frozen=True, slots=True)
class BaselineCriterion:
    criterion_id: UUID
    criterion_revision: int
    title: str
    description: str
    required: bool


@dataclass(frozen=True, slots=True)
class WorkDefinitionBaseline:
    workspace_id: UUID
    work_item_id: UUID
    definition_revision: int
    definition: WorkDefinition
    criteria: tuple[BaselineCriterion, ...]
    captured_at: datetime
    captured_by: UUID | None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkResult:
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    definition_revision: int
    summary: str
    reported_by: UUID
    reported_at: datetime
    sequence: int
    details: str = ""
    limitations: tuple[str, ...] = ()
    references: tuple[ExternalReference, ...] = ()
    supersedes_id: UUID | None = None
    supersession_reason: str | None = None


class EvidenceKind(StrEnum):
    TEST_RESULT = "test_result"
    INSPECTION = "inspection"
    REVIEW = "review"
    MEASUREMENT = "measurement"
    ARTIFACT = "artifact"
    DEMONSTRATION = "demonstration"
    OBSERVATION = "observation"
    EXTERNAL_REPORT = "external_report"
    ATTESTATION = "attestation"
    OTHER = "other"


class EvidenceClaim(StrEnum):
    SUPPORTING = "supporting"
    CONTRADICTORY = "contradictory"
    INCONCLUSIVE = "inconclusive"


class EvidenceState(StrEnum):
    ACTIVE = "active"
    WITHDRAWN = "withdrawn"
    INVALIDATED = "invalidated"


@dataclass(frozen=True, slots=True, kw_only=True)
class Evidence:
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    definition_revision: int
    kind: EvidenceKind
    title: str
    recorded_at: datetime
    recorded_by: UUID
    summary: str = ""
    content: str = ""
    observed_at: datetime | None = None
    source_actor_id: UUID | None = None
    work_result_id: UUID | None = None
    claim: EvidenceClaim | None = None
    references: tuple[ExternalReference, ...] = ()
    criterion_ids: tuple[UUID, ...] = ()
    supporting_evidence_ids: tuple[UUID, ...] = ()
    supporting_result_ids: tuple[UUID, ...] = ()
    replaces_evidence_id: UUID | None = None
    metadata: JsonObject = field(default_factory=empty_metadata)
    status: EvidenceState = EvidenceState.ACTIVE
    state_changed_at: datetime | None = None
    state_changed_by: UUID | None = None
    state_reason: str | None = None
    version: int = 1


@dataclass(frozen=True, slots=True)
class EvidenceAssociation:
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    definition_revision: int
    evidence_id: UUID
    work_result_id: UUID | None
    criterion_ids: tuple[UUID, ...]
    associated_at: datetime
    associated_by: UUID
    reason: str | None


class CriterionResult(StrEnum):
    SATISFIED = "satisfied"
    UNSATISFIED = "unsatisfied"
    INCONCLUSIVE = "inconclusive"
    NOT_APPLICABLE = "not_applicable"


class OutcomeResult(StrEnum):
    ACHIEVED = "achieved"
    PARTIALLY_ACHIEVED = "partially_achieved"
    NOT_ACHIEVED = "not_achieved"
    INCONCLUSIVE = "inconclusive"


class AssessmentKind(StrEnum):
    CRITERION = "criterion"
    OUTCOME = "outcome"


@dataclass(frozen=True, slots=True, kw_only=True)
class Evaluation:
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    definition_revision: int
    rationale: str
    assessed_by: UUID
    assessed_at: datetime
    sequence: int
    evidence_ids: tuple[UUID, ...] = ()
    evidence_association_ids: tuple[UUID, ...] = ()
    previous_assessment_id: UUID | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CriterionAssessment(Evaluation):
    criterion_id: UUID
    criterion_revision: int
    result: CriterionResult


@dataclass(frozen=True, slots=True, kw_only=True)
class OutcomeAssessment(Evaluation):
    result: OutcomeResult
    summary: str = ""
    work_result_id: UUID | None = None
    criterion_assessment_ids: tuple[UUID, ...] = ()


Assessment = CriterionAssessment | OutcomeAssessment


class VerificationStatus(StrEnum):
    NOT_ASSESSED = "not_assessed"
    PARTIAL = "partial"
    VERIFIED = "verified"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"
    STALE = "stale"


class DiagnosticKind(StrEnum):
    DEFINITION_REVISION_CHANGED = "DEFINITION_REVISION_CHANGED"
    CRITERION_REVISION_CHANGED = "CRITERION_REVISION_CHANGED"
    CRITERION_REMOVED = "CRITERION_REMOVED"
    EVIDENCE_WITHDRAWN = "EVIDENCE_WITHDRAWN"
    EVIDENCE_INVALIDATED = "EVIDENCE_INVALIDATED"
    EVIDENCE_APPLICABILITY_CHANGED = "EVIDENCE_APPLICABILITY_CHANGED"
    WORK_RESULT_SUPERSEDED = "WORK_RESULT_SUPERSEDED"
    CRITERION_ASSESSMENT_REPLACED = "CRITERION_ASSESSMENT_REPLACED"
    OUTCOME_ASSESSMENT_REPLACED = "OUTCOME_ASSESSMENT_REPLACED"
    ACCEPTANCE_WITHDRAWN = "ACCEPTANCE_WITHDRAWN"
    CRITERION_UNASSESSED = "CRITERION_UNASSESSED"
    CRITERION_UNSATISFIED = "CRITERION_UNSATISFIED"
    CRITERION_INCONCLUSIVE = "CRITERION_INCONCLUSIVE"
    OUTCOME_UNASSESSED = "OUTCOME_UNASSESSED"
    OUTCOME_NOT_ACHIEVED = "OUTCOME_NOT_ACHIEVED"
    OUTCOME_INCONCLUSIVE = "OUTCOME_INCONCLUSIVE"
    OUTCOME_PARTIALLY_ACHIEVED = "OUTCOME_PARTIALLY_ACHIEVED"


@dataclass(frozen=True, slots=True)
class OutcomeDiagnostic:
    kind: DiagnosticKind
    criterion_id: UUID | None = None
    assessment_id: UUID | None = None
    evidence_id: UUID | None = None
    work_result_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AssessmentApplicability:
    assessment: Assessment
    diagnostics: tuple[OutcomeDiagnostic, ...]

    @property
    def applicable(self) -> bool:
        return not self.diagnostics


@dataclass(frozen=True, slots=True)
class EvidenceApplicability:
    evidence: Evidence
    association: EvidenceAssociation | None
    diagnostics: tuple[OutcomeDiagnostic, ...]

    @property
    def applicable(self) -> bool:
        return self.association is not None and not self.diagnostics


@dataclass(frozen=True, slots=True)
class VerificationSummary:
    work_item_id: UUID
    definition_revision: int
    status: VerificationStatus
    required_criteria_count: int
    satisfied_required_count: int
    unsatisfied_required_count: int
    inconclusive_required_count: int
    unassessed_required_count: int
    stale_required_count: int
    optional_criteria_count: int
    outcome_assessment_id: UUID | None
    diagnostics: tuple[OutcomeDiagnostic, ...]
    diagnostics_truncated: bool = False


class AcceptanceDecision(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


class AcceptanceState(StrEnum):
    NOT_DECIDED = "not_decided"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    STALE = "stale"


@dataclass(frozen=True, slots=True, kw_only=True)
class OutcomeAcceptance:
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    definition_revision: int
    decision: AcceptanceDecision
    decided_by: UUID
    decided_at: datetime
    sequence: int
    reason: str | None = None
    outcome_assessment_id: UUID | None = None
    work_result_id: UUID | None = None
    previous_acceptance_id: UUID | None = None
    exception: VerificationSummary | None = None


@dataclass(frozen=True, slots=True)
class AcceptanceSummary:
    state: AcceptanceState
    record: OutcomeAcceptance | None
    diagnostics: tuple[OutcomeDiagnostic, ...] = ()
