from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from work_manager.core.documents import timestamp
from work_manager.core.history import Snapshot
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef

PRODUCTIVITY_KINDS = frozenset(
    {
        ResourceKind.WORK_TEMPLATE,
        ResourceKind.WORK_INSTANTIATION,
        ResourceKind.RECURRENCE,
        ResourceKind.RECURRENCE_OCCURRENCE,
        ResourceKind.SAVED_VIEW,
        ResourceKind.BULK_OPERATION,
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProductivityRecord:
    """Common identity, attribution, and reference fields for productivity records."""

    target: ResourceRef
    workspace_id: UUID
    name: str
    state: str
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    payload: JsonObject
    version: int = 1
    content_revision: int | None = None
    key: str | None = None
    parent: ResourceRef | None = None
    parent_revision: int | None = None
    scheduled_for: datetime | None = None
    correlation_id: str | None = None

    def snapshot(self) -> Snapshot:
        data: JsonObject = {
            "id": str(self.target.id),
            "kind": self.target.kind.value,
            "workspace_id": str(self.workspace_id),
            "name": self.name,
            "state": self.state,
            "key": self.key,
            "version": self.version,
            "content_revision": self.content_revision,
            "created_by": str(self.created_by),
            "created_at": timestamp(self.created_at),
            "updated_at": timestamp(self.updated_at),
            "payload": self.payload,
            "parent": {"kind": self.parent.kind.value, "id": str(self.parent.id)}
            if self.parent
            else None,
            "parent_revision": self.parent_revision,
            "scheduled_for": timestamp(self.scheduled_for)
            if self.scheduled_for
            else None,
            "correlation_id": self.correlation_id,
        }
        if self.state in {"inactive", "archived", "retired"}:
            data["archived_at"] = timestamp(self.updated_at)
        return Snapshot(
            self.workspace_id,
            self.target,
            self.version,
            data,
            content_revision=self.content_revision,
        )
