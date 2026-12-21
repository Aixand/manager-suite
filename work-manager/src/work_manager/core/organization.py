from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, localcontext
from enum import StrEnum
from uuid import UUID

from work_manager.core.shared import JsonObject, Title, empty_metadata
from work_manager.core.work import WorkItem


class CollectionKind(StrEnum):
    LIST = "list"
    PORTFOLIO = "portfolio"
    ITERATION = "iteration"
    RELEASE = "release"
    CATEGORY = "category"


@dataclass(frozen=True, slots=True, kw_only=True)
class Collection:
    id: UUID
    workspace_id: UUID
    name: Title
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    description: str = ""
    kind: CollectionKind = CollectionKind.LIST
    parent_collection_id: UUID | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    version: int = 1
    archived_at: datetime | None = None
    deleted_at: datetime | None = None
    metadata: JsonObject = field(default_factory=empty_metadata)


@dataclass(frozen=True, slots=True, kw_only=True)
class Membership:
    id: UUID
    workspace_id: UUID
    collection_id: UUID
    work_item_id: UUID
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    position: str
    version: int = 1
    archived_at: datetime | None = None
    deleted_at: datetime | None = None
    metadata: JsonObject = field(default_factory=empty_metadata)


@dataclass(frozen=True, slots=True)
class MemberEntry:
    membership: Membership
    collection: Collection
    item: WorkItem


def position_between(left: str | None, right: str | None) -> str:
    """Represent a decimal fraction as digits ordered using SQLite binary collation."""
    if left is None and right is None:
        return "5"
    with localcontext() as context:
        context.prec = max(20, len(left or ""), len(right or "")) + 2
        lower = Decimal(f"0.{left}") if left is not None else Decimal(0)
        upper = Decimal(f"0.{right}") if right is not None else Decimal(1)
        step = Decimal("0.000000000001")
        if right is None and upper - lower > step:
            value = lower + step
        else:
            value = (lower + upper) / 2
        return format(value, "f")[2:].rstrip("0")


@dataclass(frozen=True, slots=True)
class RankedResource:
    id: UUID
    position: str
