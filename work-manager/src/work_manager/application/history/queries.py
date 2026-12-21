from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from work_manager.application.queries import PageQuery, SortDirection
from work_manager.core.history import RevisionKind
from work_manager.core.shared import ActivityType, ResourceKind


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoryQuery(PageQuery):
    direction: SortDirection = SortDirection.DESC
    resource_kind: ResourceKind | None = None
    resource_id: UUID | None = None
    revision_kind: RevisionKind | None = None
    resource_version: int | None = None
    definition_revision: int | None = None
    content_revision: int | None = None
    event_type: ActivityType | None = None
    actor_id: UUID | None = None
    source_actor_id: UUID | None = None
    correlation_id: str | None = None
    operation_id: UUID | None = None
    recorded_from: datetime | None = None
    recorded_to: datetime | None = None
    changed_path: str | None = None
    has_reason: bool | None = None
    correction: bool | None = None
    restoration_source_id: UUID | None = None
    restorations: bool = False


@dataclass(frozen=True, slots=True)
class HistoricalAnchor:
    resource_version: int | None = None
    definition_revision: int | None = None
    content_revision: int | None = None
    as_of: datetime | None = None
    limit: int = 20
    offset: int = 0
