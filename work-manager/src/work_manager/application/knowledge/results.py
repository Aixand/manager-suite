from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from work_manager.application.queries import Page
from work_manager.core.knowledge import (
    AssumptionAssessment,
    DecisionStatus,
    KnowledgeKind,
    KnowledgeRecord,
    RiskStatus,
)
from work_manager.core.relationships import RelatedWork, Relationship, RelationshipKind
from work_manager.core.shared import ActivityEvent
from work_manager.core.work import ExternalReference, WorkItem


class ApplicabilityReasonKind(StrEnum):
    WORKSPACE_SCOPE = "workspace_scope"
    WORK_ITEM_SCOPE = "work_item_scope"
    ANCESTOR_SCOPE = "ancestor_scope"
    DESCENDANT_SCOPE = "descendant_scope"
    COLLECTION_SCOPE = "collection_scope"
    APPLIES_TO = "applies_to"
    WORK_RELATIONSHIP = "work_relationship"
    ORIGIN_RELATIONSHIP = "origin_relationship"
    PROVENANCE = "provenance"
    EXTERNAL_REFERENCE = "external_reference"


@dataclass(frozen=True, slots=True)
class ApplicabilityReason:
    kind: ApplicabilityReasonKind
    resource_id: UUID | None = None
    distance: int | None = None
    relationship_id: UUID | None = None
    relationship_kind: RelationshipKind | None = None
    direct: bool = False


@dataclass(frozen=True, slots=True)
class ApplicableKnowledge:
    record: KnowledgeRecord
    applicability_reasons: tuple[ApplicabilityReason, ...]
    reasons_truncated: bool = False

    @property
    def directly_associated(self) -> bool:
        return any(reason.direct for reason in self.applicability_reasons)

    @property
    def scope_distance(self) -> int | None:
        return min(
            (
                reason.distance
                for reason in self.applicability_reasons
                if reason.distance is not None
            ),
            default=None,
        )


@dataclass(frozen=True, slots=True)
class ApplicabilityOptions:
    include_ancestors: bool = True
    include_nested_collections: bool = False
    include_descendants: bool = False
    match_external_references: bool = False
    only_direct: bool = False
    historical_decisions_only: bool = False
    exclude_historical_decisions: bool = False
    maximum_ancestor_depth: int | None = None
    maximum_descendant_depth: int | None = None


@dataclass(frozen=True, slots=True)
class KnowledgeSummary:
    total: int
    by_kind: dict[KnowledgeKind, int]
    decisions_by_status: dict[DecisionStatus, int]
    assumptions_by_assessment: dict[AssumptionAssessment, int]
    risks_by_status: dict[RiskStatus, int]


@dataclass(frozen=True, slots=True)
class KnowledgeContext:
    record: KnowledgeRecord
    relationships: Page[Relationship]
    related_work: Page[RelatedWork]
    scoped_work: WorkItem | None
    source_work: WorkItem | None
    current_decision: KnowledgeRecord | None
    references: Page[ExternalReference]
    recent_activity: Page[ActivityEvent]

    @property
    def truncated(self) -> bool:
        return any(
            page.has_more or page.offset
            for page in (
                self.relationships,
                self.related_work,
                self.references,
                self.recent_activity,
            )
        )


@dataclass(frozen=True, slots=True)
class WorkKnowledgeContext:
    work_item: WorkItem
    directly_associated_records: Page[ApplicableKnowledge]
    applicable_decisions: Page[ApplicableKnowledge]
    findings: Page[ApplicableKnowledge]
    documents: Page[ApplicableKnowledge]
    assumptions: Page[ApplicableKnowledge]
    risks: Page[ApplicableKnowledge]
    notes: Page[ApplicableKnowledge]
    references: Page[ExternalReference]
    historical_decisions: Page[ApplicableKnowledge]

    @property
    def truncated(self) -> bool:
        sections = (
            self.directly_associated_records,
            self.applicable_decisions,
            self.findings,
            self.documents,
            self.assumptions,
            self.risks,
            self.notes,
            self.historical_decisions,
        )
        return (
            self.references.has_more
            or self.references.offset > 0
            or any(
                section.has_more
                or section.offset
                or any(value.reasons_truncated for value in section.items)
                for section in sections
            )
        )
