from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from work_manager.application.queries import PageQuery
from work_manager.core.outcomes import (
    AssessmentKind,
    CriterionResult,
    EvidenceKind,
    EvidenceState,
    OutcomeResult,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class CriterionQuery(PageQuery):
    required: bool | None = None
    include_removed: bool = False
    removed_only: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class EvidenceQuery(PageQuery):
    work_item_id: UUID | None = None
    definition_revision: int | None = None
    criterion_id: UUID | None = None
    kind: EvidenceKind | None = None
    status: EvidenceState | None = None
    recorded_by: UUID | None = None
    observed_from: datetime | None = None
    observed_to: datetime | None = None
    current_availability: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class AssessmentQuery(PageQuery):
    work_item_id: UUID | None = None
    definition_revision: int | None = None
    criterion_id: UUID | None = None
    kind: AssessmentKind | None = None
    result: CriterionResult | OutcomeResult | None = None
