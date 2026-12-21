from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from work_manager.core.documents import timestamp
from work_manager.core.shared import JsonObject, ResourceRef


@dataclass(frozen=True, slots=True, kw_only=True)
class Label:
    id: UUID
    workspace_id: UUID
    key: str
    name: str
    description: str
    color: str | None
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    version: int = 1
    archived_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LabelLink:
    id: UUID
    workspace_id: UUID
    label_id: UUID
    target: ResourceRef
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    version: int = 1
    detached_at: datetime | None = None


def label_document(value: Label) -> JsonObject:
    return {
        "id": str(value.id),
        "workspace_id": str(value.workspace_id),
        "key": value.key,
        "name": value.name,
        "description": value.description,
        "color": value.color,
        "created_by": str(value.created_by),
        "created_at": timestamp(value.created_at),
        "updated_at": timestamp(value.updated_at),
        "version": value.version,
        "archived_at": timestamp(value.archived_at) if value.archived_at else None,
    }


def label_link_document(value: LabelLink) -> JsonObject:
    return {
        "id": str(value.id),
        "workspace_id": str(value.workspace_id),
        "label_id": str(value.label_id),
        "target": {"kind": value.target.kind.value, "id": str(value.target.id)},
        "created_by": str(value.created_by),
        "created_at": timestamp(value.created_at),
        "updated_at": timestamp(value.updated_at),
        "version": value.version,
        "detached_at": timestamp(value.detached_at) if value.detached_at else None,
    }
