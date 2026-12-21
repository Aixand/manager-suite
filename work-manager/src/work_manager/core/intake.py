from dataclasses import dataclass
from enum import StrEnum

from work_manager.core.relationships import (
    Relationship as Relationship,
)
from work_manager.core.relationships import (
    RelationshipKind as RelationshipKind,
)
from work_manager.core.work import Disposition, Maturity, Origin, WorkItem

GENERATED_TITLE_LIMIT = 120


def capture_title(content: str) -> str:
    return next(line.strip() for line in content.splitlines() if line.strip())[
        :GENERATED_TITLE_LIMIT
    ].rstrip()


class RelationshipState(StrEnum):
    ANY = "any"
    EXCLUDE = "exclude"
    ONLY = "only"


@dataclass(frozen=True, slots=True)
class DecompositionResult:
    parent: WorkItem
    children: list[WorkItem]


@dataclass(frozen=True, slots=True)
class BulkResult:
    items: list[WorkItem]


@dataclass(frozen=True, slots=True)
class IntakeSummary:
    total: int
    by_disposition: dict[Disposition, int]
    by_maturity: dict[Maturity, int]
    by_origin: dict[Origin, int]
    by_work_type: dict[str, int]
