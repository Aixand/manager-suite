from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from work_manager.application.queries import (
    PageQuery,
    SortDirection,
    SortField,
    Visibility,
)
from work_manager.core.knowledge import (
    AssumptionAssessment,
    DecisionStatus,
    DecisionType,
    KnowledgeKind,
    RiskStatus,
    ScopeKind,
)
from work_manager.core.work import ExternalReference


@dataclass(frozen=True, slots=True, kw_only=True)
class KnowledgeQuery(PageQuery):
    kind: KnowledgeKind | None = None
    decision_type: DecisionType | None = None
    decision_status: DecisionStatus | None = None
    scope_kind: ScopeKind | None = None
    scope_resource_id: UUID | None = None
    scope_reference: ExternalReference | None = None
    related_work_item_id: UUID | None = None
    source_work_item_id: UUID | None = None
    related_knowledge_id: UUID | None = None
    created_by: UUID | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    updated_from: datetime | None = None
    updated_to: datetime | None = None
    assessment: AssumptionAssessment | None = None
    risk_status: RiskStatus | None = None
    review_from: datetime | None = None
    review_to: datetime | None = None
    archive_state: Visibility = Visibility.ACTIVE
    include_governing_archived: bool = False
    deletion_state: Visibility = Visibility.ACTIVE
    title: str | None = None
    text: str | None = None
    sort: SortField = SortField.CREATED_AT
    direction: SortDirection = SortDirection.DESC
