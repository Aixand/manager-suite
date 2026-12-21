from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.validation import (
    ExternalReferenceInput,
    Identifier,
    Metadata,
    Name,
    Pagination,
    ProvenanceInput,
    Text,
    Timestamp,
    Version,
    VisibilityInput,
    to_references,
    validate,
)
from work_manager.core.knowledge import (
    AssumptionDetails,
    DecisionAlternative,
    DecisionConsequences,
    DecisionDetails,
    DecisionType,
    FindingDetails,
    KnowledgeDetails,
    KnowledgeKind,
    KnowledgeScope,
    QualitativeLevel,
    RiskDetails,
    ScopeKind,
)

STRICT = ConfigDict(extra="forbid", strict=True)
KnowledgeKindInput = Literal[
    "decision", "document", "finding", "assumption", "risk", "note"
]
ScopeKindInput = Literal["workspace", "work_item", "collection", "external_resource"]
DecisionTypeInput = Literal[
    "architecture",
    "technical",
    "product",
    "design",
    "operational",
    "scope",
    "process",
    "business",
    "general",
]
DecisionStatusInput = Literal["proposed", "accepted", "rejected", "superseded"]
AssessmentInput = Literal["unassessed", "supported", "contradicted"]
RiskStatusInput = Literal["identified", "monitoring", "mitigated", "accepted", "closed"]
LevelInput = Literal["low", "medium", "high"]


@with_config(STRICT)
class WorkspaceScopeInput(TypedDict):
    kind: Literal["workspace"]
    resource_id: NotRequired[Identifier]


@with_config(STRICT)
class InternalScopeInput(TypedDict):
    kind: Literal["work_item", "collection"]
    resource_id: Identifier


@with_config(STRICT)
class ExternalScopeInput(TypedDict):
    kind: Literal["external_resource"]
    reference: ExternalReferenceInput


KnowledgeScopeInput = Annotated[
    WorkspaceScopeInput | InternalScopeInput | ExternalScopeInput,
    Field(discriminator="kind"),
]


@with_config(STRICT)
class AlternativeInput(TypedDict):
    title: Name
    description: NotRequired[Text]
    rationale: NotRequired[Text]


@with_config(STRICT)
class ConsequencesInput(TypedDict, total=False):
    positive: list[Text]
    negative: list[Text]
    tradeoffs: list[Text]


@with_config(STRICT)
class DecisionDetailsInput(TypedDict, total=False):
    decision_type: DecisionTypeInput
    context: Text
    decision: Text
    rationale: Text
    alternatives: list[AlternativeInput]
    consequences: ConsequencesInput
    constraints: list[Text]


@with_config(STRICT)
class FindingDetailsInput(TypedDict, total=False):
    observation: Text
    context: Text
    confidence: LevelInput | None
    limitations: Text
    implications: Text


@with_config(STRICT)
class AssumptionDetailsInput(TypedDict):
    statement: Name
    basis: NotRequired[Text]
    review_at: NotRequired[Timestamp | None]
    implications: NotRequired[Text]


@with_config(STRICT)
class RiskDetailsInput(TypedDict):
    statement: Name
    likelihood: NotRequired[LevelInput | None]
    impact: NotRequired[LevelInput | None]
    mitigation: NotRequired[Text]


@with_config(STRICT)
class KnowledgeCreation(TypedDict):
    title: Name
    workspace_id: NotRequired[Identifier]
    summary: NotRequired[Text]
    content: NotRequired[Text]
    scope: NotRequired[KnowledgeScopeInput]
    references: NotRequired[list[ExternalReferenceInput]]
    metadata: NotRequired[Metadata]
    provenance: NotRequired[ProvenanceInput]


@with_config(STRICT)
class CreateDecision(KnowledgeCreation):
    details: NotRequired[DecisionDetailsInput]


@with_config(STRICT)
class RecordFinding(KnowledgeCreation):
    details: NotRequired[FindingDetailsInput]


@with_config(STRICT)
class CreateAssumption(KnowledgeCreation):
    details: AssumptionDetailsInput


@with_config(STRICT)
class CreateRisk(KnowledgeCreation):
    details: RiskDetailsInput


@with_config(STRICT)
class CreateDecisionRecord(CreateDecision):
    kind: Literal["decision"]


@with_config(STRICT)
class CreateFindingRecord(RecordFinding):
    kind: Literal["finding"]


@with_config(STRICT)
class CreateAssumptionRecord(CreateAssumption):
    kind: Literal["assumption"]


@with_config(STRICT)
class CreateRiskRecord(CreateRisk):
    kind: Literal["risk"]


@with_config(STRICT)
class CreateSimpleKnowledge(KnowledgeCreation):
    kind: Literal["document", "note"]


CreateKnowledgeRecord = Annotated[
    CreateDecisionRecord
    | CreateFindingRecord
    | CreateAssumptionRecord
    | CreateRiskRecord
    | CreateSimpleKnowledge,
    Field(discriminator="kind"),
]


@with_config(STRICT)
class AssumptionDetailsPatch(TypedDict, total=False):
    statement: Name
    basis: Text
    review_at: Timestamp | None
    implications: Text


@with_config(STRICT)
class RiskDetailsPatch(TypedDict, total=False):
    statement: Name
    likelihood: LevelInput | None
    impact: LevelInput | None
    mitigation: Text


KnowledgeDetailsPatch = (
    DecisionDetailsInput
    | FindingDetailsInput
    | AssumptionDetailsPatch
    | RiskDetailsPatch
)


@with_config(STRICT)
class KnowledgePatch(TypedDict, total=False):
    title: Name
    summary: Text
    content: Text
    metadata: Metadata
    details: KnowledgeDetailsPatch
    references: list[ExternalReferenceInput]


@with_config(STRICT)
class DecisionCorrection(TypedDict, total=False):
    title: Name
    metadata: Metadata


@with_config(STRICT)
class KnowledgeQueryInput(Pagination, total=False):
    kind: KnowledgeKindInput
    decision_type: DecisionTypeInput
    decision_status: DecisionStatusInput
    scope_kind: ScopeKindInput
    scope_resource_id: Identifier
    scope_reference: ExternalReferenceInput
    related_work_item_id: Identifier
    source_work_item_id: Identifier
    related_knowledge_id: Identifier
    created_by: Identifier
    created_from: Timestamp
    created_to: Timestamp
    updated_from: Timestamp
    updated_to: Timestamp
    assessment: AssessmentInput
    risk_status: RiskStatusInput
    review_from: Timestamp
    review_to: Timestamp
    archive_state: VisibilityInput
    deletion_state: VisibilityInput
    title: Name
    text: Name
    sort: Literal["created_at", "updated_at", "title"]
    direction: Literal["asc", "desc"]


@with_config(STRICT)
class ApplicabilityQueryInput(KnowledgeQueryInput, total=False):
    match_external_references: bool
    include_ancestors: bool
    include_nested_collections: bool
    include_historical: bool
    include_archived_work: bool
    include_deleted_work: bool


@with_config(STRICT)
class KnowledgeContextQueryInput(Pagination, total=False):
    include_archived: bool
    include_deleted: bool
    match_external_references: bool
    include_nested_collections: bool


@with_config(STRICT)
class BulkKnowledgeUpdate(TypedDict):
    record_id: Identifier
    expected_version: Version
    patch: KnowledgePatch


@with_config(STRICT)
class BulkKnowledgeArchive(TypedDict):
    record_id: Identifier
    expected_version: Version


_DECISION = TypeAdapter(DecisionDetailsInput)
_FINDING = TypeAdapter(FindingDetailsInput)
_ASSUMPTION = TypeAdapter(AssumptionDetailsInput)
_RISK = TypeAdapter(RiskDetailsInput)


def to_scope(value: KnowledgeScopeInput | None) -> KnowledgeScope:
    if value is None:
        return KnowledgeScope()
    if value["kind"] == "external_resource":
        return KnowledgeScope(
            ScopeKind.EXTERNAL_RESOURCE,
            reference=to_references([value["reference"]])[0],
        )
    return KnowledgeScope(ScopeKind(value["kind"]), value.get("resource_id"))


def to_knowledge_details(kind: KnowledgeKind, value: object) -> KnowledgeDetails:
    if kind is KnowledgeKind.DECISION:
        decision = validate(_DECISION, value)
        consequences = decision.get("consequences", {})
        return DecisionDetails(
            decision_type=DecisionType(decision.get("decision_type", "general")),
            context=decision.get("context", ""),
            decision=decision.get("decision", ""),
            rationale=decision.get("rationale", ""),
            alternatives=tuple(
                DecisionAlternative(**alt) for alt in decision.get("alternatives", [])
            ),
            consequences=DecisionConsequences(
                tuple(consequences.get("positive", [])),
                tuple(consequences.get("negative", [])),
                tuple(consequences.get("tradeoffs", [])),
            ),
            constraints=tuple(decision.get("constraints", [])),
        )
    if kind is KnowledgeKind.FINDING:
        finding = validate(_FINDING, value)
        confidence = finding.get("confidence")
        return FindingDetails(
            observation=finding.get("observation", ""),
            context=finding.get("context", ""),
            confidence=QualitativeLevel(confidence) if confidence else None,
            limitations=finding.get("limitations", ""),
            implications=finding.get("implications", ""),
        )
    if kind is KnowledgeKind.ASSUMPTION:
        return AssumptionDetails(**validate(_ASSUMPTION, value))
    if kind is KnowledgeKind.RISK:
        risk = validate(_RISK, value)
        likelihood, impact = risk.get("likelihood"), risk.get("impact")
        return RiskDetails(
            statement=risk["statement"],
            likelihood=QualitativeLevel(likelihood) if likelihood else None,
            impact=QualitativeLevel(impact) if impact else None,
            mitigation=risk.get("mitigation", ""),
        )
    if value:
        from work_manager.application.errors import ErrorCode, WorkManagerError

        raise WorkManagerError(
            ErrorCode.INVALID_KNOWLEDGE_DETAILS,
            "This kind does not have structured details",
        )
    return None


@with_config(STRICT)
class WorkFromFinding(TypedDict):
    title: Name
    description: NotRequired[Text]
    type_id: NotRequired[Identifier]
    parent_id: NotRequired[Identifier | None]
    metadata: NotRequired[Metadata]
