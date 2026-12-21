from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from work_manager.core.shared import ActivityType, JsonObject
from work_manager.core.work import StatusCategory, StatusDefinition


class TransitionMode(StrEnum):
    FLEXIBLE = "flexible"
    RESTRICTED = "restricted"


class LifecycleAction(StrEnum):
    TRANSITION = "transition"
    START = "start"
    PAUSE = "pause"
    RESUME = "resume"
    COMPLETE = "complete"
    CANCEL = "cancel"
    REOPEN = "reopen"


@dataclass(frozen=True, slots=True, kw_only=True)
class LifecycleDefaults:
    initial_status_id: UUID
    start_status_id: UUID
    pause_status_id: UUID
    resume_status_id: UUID
    completion_status_id: UUID
    cancellation_status_id: UUID
    reopen_status_id: UUID


@dataclass(frozen=True, slots=True)
class LifecycleConfiguration:
    workspace_id: UUID
    mode: TransitionMode
    defaults: LifecycleDefaults
    version: int


@dataclass(frozen=True, slots=True, kw_only=True)
class StatusTransition:
    id: UUID
    workspace_id: UUID
    from_status_id: UUID
    to_status_id: UUID
    created_at: datetime
    updated_at: datetime
    name: str | None = None
    description: str = ""
    active: bool = True
    reason_required: bool = False
    version: int = 1
    removed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AllowedTransition:
    destination: StatusDefinition
    rule_id: UUID | None
    reason_required: bool
    reopening_required: bool


@dataclass(frozen=True, slots=True)
class StatusSnapshot:
    id: UUID
    key: str
    name: str
    category: StatusCategory


@dataclass(frozen=True, slots=True)
class LifecycleHistoryEntry:
    work_item_id: UUID
    previous: StatusSnapshot
    destination: StatusSnapshot
    actor_id: UUID
    occurred_at: datetime
    event_type: ActivityType
    reason: str | None
    version: int
    definition_revision: int
    changes: JsonObject


@dataclass(frozen=True, slots=True, kw_only=True)
class LifecycleSummary:
    pending: int = 0
    active: int = 0
    completed: int = 0
    cancelled: int = 0

    @property
    def total(self) -> int:
        return self.pending + self.active + self.completed + self.cancelled

    @property
    def outstanding(self) -> int:
        return self.pending + self.active

    @property
    def completion_ratio(self) -> float | None:
        return self.completed / self.total if self.total else None

    @property
    def terminal_ratio(self) -> float | None:
        return (self.completed + self.cancelled) / self.total if self.total else None

    @property
    def has_outstanding(self) -> bool:
        return self.outstanding > 0


BUILTIN_STATUSES = (
    ("pending", "To Do", StatusCategory.PENDING, 10),
    ("in_progress", "In Progress", StatusCategory.ACTIVE, 20),
    ("paused", "Paused", StatusCategory.ACTIVE, 30),
    ("completed", "Done", StatusCategory.COMPLETED, 50),
    ("cancelled", "Cancelled", StatusCategory.CANCELLED, 60),
)

LIFECYCLE_EVENTS = (
    ActivityType.WORK_ITEM_STATUS_CHANGED,
    ActivityType.WORK_ITEM_STARTED,
    ActivityType.WORK_ITEM_PAUSED,
    ActivityType.WORK_ITEM_RESUMED_LIFECYCLE,
    ActivityType.WORK_ITEM_COMPLETED,
    ActivityType.WORK_ITEM_CANCELLED,
    ActivityType.WORK_ITEM_REOPENED,
    ActivityType.WORK_ITEM_STATUS_MIGRATED,
)
