from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from work_manager.core.shared import JsonObject, ResourceRef, Title, empty_metadata
from work_manager.core.work import ExternalReference, WorkItem


class RelationshipKind(StrEnum):
    RELATES_TO = "relates_to"
    DEPENDS_ON = "depends_on"
    DUPLICATES = "duplicates"
    SUPERSEDES = "supersedes"
    CONTRIBUTES_TO = "contributes_to"
    DOCUMENTS = "documents"
    INFORMS = "informs"
    PRODUCED_BY = "produced_by"
    APPLIES_TO = "applies_to"


class RelationshipDirection(StrEnum):
    BOTH = "both"
    OUTGOING = "outgoing"
    INCOMING = "incoming"


@dataclass(frozen=True, slots=True)
class RelationshipSemantics:
    symmetric: bool = False
    acyclic: bool = False
    unique_source: bool = False
    unique_target: bool = False


RELATIONSHIP_SEMANTICS = {
    RelationshipKind.RELATES_TO: RelationshipSemantics(symmetric=True),
    RelationshipKind.DEPENDS_ON: RelationshipSemantics(acyclic=True),
    RelationshipKind.DUPLICATES: RelationshipSemantics(
        acyclic=True, unique_source=True
    ),
    RelationshipKind.SUPERSEDES: RelationshipSemantics(
        acyclic=True, unique_target=True
    ),
    RelationshipKind.CONTRIBUTES_TO: RelationshipSemantics(),
    RelationshipKind.DOCUMENTS: RelationshipSemantics(),
    RelationshipKind.INFORMS: RelationshipSemantics(),
    RelationshipKind.PRODUCED_BY: RelationshipSemantics(),
    RelationshipKind.APPLIES_TO: RelationshipSemantics(),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Relationship:
    id: UUID
    workspace_id: UUID
    source: ResourceRef
    target: ResourceRef
    kind: RelationshipKind
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    reason: str | None = None
    version: int = 1
    deleted_at: datetime | None = None
    description: str = ""
    metadata: JsonObject = field(default_factory=empty_metadata)


@dataclass(frozen=True, slots=True)
class RelatedWork:
    relationship: Relationship
    work_item: WorkItem


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkBlocker:
    id: UUID
    workspace_id: UUID
    work_item_id: UUID
    title: Title
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    description: str = ""
    references: tuple[ExternalReference, ...] = ()
    resolved_at: datetime | None = None
    resolved_by: UUID | None = None
    resolution_reason: str | None = None
    version: int = 1
