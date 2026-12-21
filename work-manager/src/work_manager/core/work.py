from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from work_manager.core.planning import Planning, Progress
from work_manager.core.shared import JsonObject, Title, empty_metadata


class WorkKind(StrEnum):
    TASK = "task"
    PROJECT = "project"
    EPIC = "epic"
    FEATURE = "feature"
    BUG = "bug"
    IMPROVEMENT = "improvement"
    INVESTIGATION = "investigation"
    MAINTENANCE = "maintenance"
    DELIVERABLE = "deliverable"
    MILESTONE = "milestone"
    UNCLASSIFIED = "unclassified"


class StatusCategory(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in {StatusCategory.COMPLETED, StatusCategory.CANCELLED}


class Maturity(StrEnum):
    CAPTURED = "captured"
    CLASSIFIED = "classified"
    DEFINED = "defined"
    PREPARED = "prepared"


class Disposition(StrEnum):
    INBOX = "inbox"
    BACKLOG = "backlog"
    SELECTED = "selected"
    DEFERRED = "deferred"


class Origin(StrEnum):
    MANUAL = "manual"
    QUICK_CAPTURE = "quick_capture"
    PLANNED = "planned"
    DISCOVERED = "discovered"
    REQUESTED = "requested"
    DERIVED = "derived"
    IMPORTED = "imported"
    RECURRING = "recurring"


class ReferenceKind(StrEnum):
    DOCUMENT = "document"
    REPOSITORY = "repository"
    COMMIT = "commit"
    PULL_REQUEST = "pull_request"
    ISSUE = "issue"
    ARTIFACT = "artifact"
    SPECIFICATION = "specification"
    FILE = "file"
    OTHER = "other"


@dataclass(frozen=True, slots=True, kw_only=True)
class ExternalReference:
    uri: str
    title: str | None = None
    kind: ReferenceKind | None = None
    revision: str | None = None
    anchor: str | None = None
    description: str | None = None
    content_hash: str | None = None
    metadata: JsonObject = field(default_factory=empty_metadata, hash=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class Provenance:
    origin: Origin = Origin.MANUAL
    source_work_item_id: UUID | None = None
    source_actor_id: UUID | None = None
    source_knowledge_record_id: UUID | None = None
    original_content: str | None = None
    references: tuple[ExternalReference, ...] = ()
    reason: str | None = None
    source_template_id: UUID | None = None
    template_content_revision: int | None = None
    template_node_key: str | None = None
    recurrence_id: UUID | None = None
    recurrence_occurrence_id: UUID | None = None
    scheduled_for: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkType:
    id: UUID
    workspace_id: UUID
    key: str
    name: str
    active: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class StatusDefinition:
    id: UUID
    workspace_id: UUID
    key: str
    name: str
    category: StatusCategory
    active: bool = True
    description: str = ""
    position: int = 0
    color: str | None = None
    metadata: JsonObject = field(default_factory=empty_metadata)
    version: int = 1
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Deferral:
    deferred_at: datetime
    deferred_by: UUID
    reason: str | None = None
    review_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkItem:
    id: UUID
    workspace_id: UUID
    title: Title
    type_id: UUID
    status_id: UUID
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    description: str = ""
    intent: str | None = None
    expected_outcome: str | None = None
    version: int = 1
    definition_revision: int = 1
    maturity: Maturity = Maturity.CAPTURED
    disposition: Disposition = Disposition.INBOX
    parent_id: UUID | None = None
    position: str = "5"
    archived_at: datetime | None = None
    deleted_at: datetime | None = None
    metadata: JsonObject = field(default_factory=empty_metadata)
    provenance: Provenance = field(default_factory=Provenance)
    references: tuple[ExternalReference, ...] = ()
    deferral: Deferral | None = None
    started_at: datetime | None = None
    status_changed_at: datetime | None = None
    completed_at: datetime | None = None
    cancelled_at: datetime | None = None
    planning: Planning | None = None
    progress: Progress | None = None
