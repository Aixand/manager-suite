from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Generic, TypeVar
from uuid import UUID

from work_manager.core.shared import JsonObject, JsonValue, ResourceRef


class ResourceFamily(StrEnum):
    WORK_ITEM = "work_item"
    COLLECTION = "collection"
    ACTOR = "actor"
    ASSIGNMENT = "assignment"
    RELATIONSHIP = "relationship"
    KNOWLEDGE_RECORD = "knowledge_record"
    ACCEPTANCE_CRITERION = "acceptance_criterion"
    WORK_RESULT = "work_result"
    EVIDENCE = "evidence"
    OUTCOME_ASSESSMENT = "outcome_assessment"
    OUTCOME_ACCEPTANCE = "outcome_acceptance"
    REVISION = "revision"
    ACTIVITY_EVENT = "activity_event"
    LABEL = "label"


class DiscoveryVisibility(StrEnum):
    AVAILABLE = "available"
    INCLUDE_ARCHIVED = "include_archived"
    HISTORICAL = "historical"


class QueryOperator(StrEnum):
    EQ = "eq"
    NE = "ne"
    IN = "in"
    NOT_IN = "not_in"
    LT = "lt"
    LTE = "lte"
    GT = "gt"
    GTE = "gte"
    BETWEEN = "between"
    CONTAINS = "contains"
    STARTS_WITH = "starts_with"
    IS_NULL = "is_null"
    IS_NOT_NULL = "is_not_null"
    HAS_ANY = "has_any"
    HAS_ALL = "has_all"
    HAS_NONE = "has_none"
    HAS_NO_LABELS = "has_no_labels"
    METADATA_EQ = "metadata_eq"
    METADATA_NE = "metadata_ne"
    METADATA_EXISTS = "metadata_exists"
    METADATA_MISSING = "metadata_missing"
    METADATA_LT = "metadata_lt"
    METADATA_LTE = "metadata_lte"
    METADATA_GT = "metadata_gt"
    METADATA_GTE = "metadata_gte"


class QueryValueType(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    BOOLEAN = "boolean"
    DATETIME = "datetime"
    UUID = "uuid"
    ENUM = "enum"
    LABELS = "labels"
    REFERENCES = "references"
    METADATA = "metadata"


@dataclass(frozen=True, slots=True)
class QueryFieldDefinition:
    field: str
    value_type: QueryValueType
    operators: tuple[QueryOperator, ...]
    sortable: bool
    aggregatable: bool
    nullable: bool
    derived: bool
    enum_values: tuple[str, ...] = ()
    groupable: bool = True


@dataclass(frozen=True, slots=True)
class QueryFamilyCapabilities:
    family: ResourceFamily
    fields: tuple[QueryFieldDefinition, ...]
    text_search: bool
    historical_text_search: bool = False


@dataclass(frozen=True, slots=True)
class QueryCapabilities:
    grammar_versions: tuple[int, ...]
    families: tuple[QueryFamilyCapabilities, ...]
    limits: dict[str, int]
    search_backend: str


@dataclass(frozen=True, slots=True)
class QueryPredicate:
    field: str
    operator: QueryOperator
    value: JsonValue = None
    path: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class QueryAll:
    expressions: tuple[QueryExpression, ...]


@dataclass(frozen=True, slots=True)
class QueryAny:
    expressions: tuple[QueryExpression, ...]


@dataclass(frozen=True, slots=True)
class QueryNot:
    expression: QueryExpression


QueryExpression = QueryPredicate | QueryAll | QueryAny | QueryNot


@dataclass(frozen=True, slots=True)
class QuerySort:
    field: str
    descending: bool = False
    nulls_first: bool = False


@dataclass(frozen=True, slots=True)
class QuerySpec:
    grammar_version: int
    family: ResourceFamily
    where: QueryExpression
    sort: tuple[QuerySort, ...]
    visibility: DiscoveryVisibility


@dataclass(frozen=True, slots=True)
class DiscoveryRecord:
    target: ResourceRef
    family: ResourceFamily
    document: JsonObject


@dataclass(frozen=True, slots=True)
class QueryReadCut:
    token: str
    evaluated_at: datetime


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class QueryPage(Generic[T]):
    items: list[T]
    next_cursor: str | None
    has_more: bool
    read_cut: QueryReadCut
    query_fingerprint: str
    total: int
    scope: JsonObject | None = None

    @property
    def evaluated_at(self) -> datetime:
        return self.read_cut.evaluated_at


@dataclass(frozen=True, slots=True)
class SearchHit:
    target: ResourceRef
    family: ResourceFamily
    title: str
    summary: str
    matched_fields: tuple[str, ...]
    score: int
    resource_version: int | None
    excerpt: str | None


@dataclass(frozen=True, slots=True)
class SearchIndexIntegrity:
    canonical_count: int
    indexed_count: int
    missing: int
    unexpected: int
    divergent: int
    duplicates: int

    @property
    def valid(self) -> bool:
        return not (
            self.missing or self.unexpected or self.divergent or self.duplicates
        )


@dataclass(frozen=True, slots=True)
class SearchDocument:
    family: ResourceFamily
    resource_id: UUID
    resource_version: int | None
    fields: JsonObject
    matched_fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class QueryMetric:
    operation: str
    field: str | None = None


@dataclass(frozen=True, slots=True)
class AggregateMetric:
    operation: str
    field: str | None
    value: int | float | None
    known_count: int
    missing_count: int


@dataclass(frozen=True, slots=True)
class QueryGroup:
    key: tuple[JsonValue, ...]
    resource_count: int
    metrics: tuple[AggregateMetric, ...]


@dataclass(frozen=True, slots=True)
class QueryAggregation:
    resource_count: int
    metrics: tuple[AggregateMetric, ...]
    groups: tuple[QueryGroup, ...]
    overlapping_groups: bool
    read_cut: QueryReadCut
    query_fingerprint: str
