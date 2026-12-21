from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from work_manager.core.shared import JsonObject, Title, empty_metadata
from work_manager.core.work import ExternalReference, Provenance


class KnowledgeKind(StrEnum):
    DECISION = "decision"
    DOCUMENT = "document"
    FINDING = "finding"
    ASSUMPTION = "assumption"
    RISK = "risk"
    NOTE = "note"


class ScopeKind(StrEnum):
    WORKSPACE = "workspace"
    WORK_ITEM = "work_item"
    COLLECTION = "collection"
    EXTERNAL_RESOURCE = "external_resource"


@dataclass(frozen=True, slots=True)
class KnowledgeScope:
    kind: ScopeKind = ScopeKind.WORKSPACE
    resource_id: UUID | None = None
    reference: ExternalReference | None = None


class DecisionType(StrEnum):
    ARCHITECTURE = "architecture"
    TECHNICAL = "technical"
    PRODUCT = "product"
    DESIGN = "design"
    OPERATIONAL = "operational"
    SCOPE = "scope"
    PROCESS = "process"
    BUSINESS = "business"
    GENERAL = "general"


class DecisionStatus(StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"

    @property
    def adopted(self) -> bool:
        return self in {DecisionStatus.ACCEPTED, DecisionStatus.SUPERSEDED}


@dataclass(frozen=True, slots=True)
class DecisionAlternative:
    title: str
    description: str = ""
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class DecisionConsequences:
    positive: tuple[str, ...] = ()
    negative: tuple[str, ...] = ()
    tradeoffs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class DecisionDetails:
    decision_type: DecisionType = DecisionType.GENERAL
    context: str = ""
    decision: str = ""
    rationale: str = ""
    alternatives: tuple[DecisionAlternative, ...] = ()
    consequences: DecisionConsequences = field(default_factory=DecisionConsequences)
    constraints: tuple[str, ...] = ()
    status: DecisionStatus = DecisionStatus.PROPOSED
    accepted_by: UUID | None = None
    accepted_at: datetime | None = None
    accepted_content_revision: int | None = None
    rejected_by: UUID | None = None
    rejected_at: datetime | None = None
    rejection_reason: str | None = None


class QualitativeLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True, slots=True, kw_only=True)
class FindingDetails:
    observation: str = ""
    context: str = ""
    confidence: QualitativeLevel | None = None
    limitations: str = ""
    implications: str = ""


class AssumptionAssessment(StrEnum):
    UNASSESSED = "unassessed"
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"


@dataclass(frozen=True, slots=True, kw_only=True)
class AssumptionDetails:
    statement: str
    basis: str = ""
    review_at: datetime | None = None
    implications: str = ""
    assessment: AssumptionAssessment = AssumptionAssessment.UNASSESSED
    assessed_by: UUID | None = None
    assessed_at: datetime | None = None
    assessment_reason: str | None = None


class RiskStatus(StrEnum):
    IDENTIFIED = "identified"
    MONITORING = "monitoring"
    MITIGATED = "mitigated"
    ACCEPTED = "accepted"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True, kw_only=True)
class RiskDetails:
    statement: str
    likelihood: QualitativeLevel | None = None
    impact: QualitativeLevel | None = None
    mitigation: str = ""
    status: RiskStatus = RiskStatus.IDENTIFIED


KnowledgeDetails = (
    DecisionDetails | FindingDetails | AssumptionDetails | RiskDetails | None
)


@dataclass(frozen=True, slots=True, kw_only=True)
class KnowledgeRecord:
    id: UUID
    workspace_id: UUID
    kind: KnowledgeKind
    title: Title
    created_by: UUID | None
    created_at: datetime
    updated_at: datetime
    scope: KnowledgeScope = field(default_factory=KnowledgeScope)
    summary: str = ""
    content: str = ""
    details: KnowledgeDetails = None
    provenance: Provenance = field(default_factory=Provenance)
    references: tuple[ExternalReference, ...] = ()
    metadata: JsonObject = field(default_factory=empty_metadata)
    archived_at: datetime | None = None
    deleted_at: datetime | None = None
    version: int = 1
    content_revision: int = 1


@dataclass(frozen=True, slots=True)
class DecisionRevision:
    workspace_id: UUID
    record_id: UUID
    content_revision: int
    recorded_by: UUID
    recorded_at: datetime
    snapshot: JsonObject
    reason: str | None


@dataclass(frozen=True, slots=True)
class AcceptedDecisionSnapshot:
    revision: DecisionRevision
    accepted_by: UUID
    accepted_at: datetime
