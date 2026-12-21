from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal, NotRequired, TypeAlias, cast
from uuid import UUID

from pydantic import ConfigDict, Field, TypeAdapter, ValidationError, with_config
from pydantic import JsonValue as InputJSON
from typing_extensions import TypeAliasType, TypedDict

from work_manager.application.discovery.fields import (
    MAX_DEPTH,
    MAX_NODES,
    MAX_PAGE,
    MAX_PREDICATES,
    MAX_QUERY_BYTES,
    MAX_SORT,
    REGISTRY,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.validation import Identifier, Timestamp
from work_manager.core.accountability import AssignmentRole
from work_manager.core.discovery import (
    DiscoveryVisibility,
    QueryAll,
    QueryAny,
    QueryExpression,
    QueryFieldDefinition,
    QueryMetric,
    QueryNot,
    QueryPredicate,
    QuerySort,
    QuerySpec,
    ResourceFamily,
)
from work_manager.core.discovery import (
    QueryOperator as Op,
)
from work_manager.core.discovery import (
    QueryValueType as Value,
)
from work_manager.core.documents import timestamp
from work_manager.core.shared import JsonObject, JsonValue

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
FamilyInput = Literal[
    "work_item",
    "collection",
    "actor",
    "assignment",
    "relationship",
    "knowledge_record",
    "acceptance_criterion",
    "work_result",
    "evidence",
    "outcome_assessment",
    "outcome_acceptance",
    "revision",
    "activity_event",
    "label",
]
VisibilityInput = Literal["available", "include_archived", "historical"]
OperatorInput = Literal[
    "eq",
    "ne",
    "in",
    "not_in",
    "lt",
    "lte",
    "gt",
    "gte",
    "between",
    "contains",
    "starts_with",
    "is_null",
    "is_not_null",
    "has_any",
    "has_all",
    "has_none",
    "has_no_labels",
    "metadata_eq",
    "metadata_ne",
    "metadata_exists",
    "metadata_missing",
    "metadata_lt",
    "metadata_lte",
    "metadata_gt",
    "metadata_gte",
]
PageSize = Annotated[int, Field(ge=1, le=MAX_PAGE)]
Key = Annotated[str, Field(min_length=1, max_length=120)]


@with_config(STRICT)
class QueryPredicateInput(TypedDict):
    field: Key
    op: OperatorInput
    value: NotRequired[InputJSON]
    path: NotRequired[list[str]]


@with_config(STRICT)
class QueryAllInput(TypedDict):
    all: list[QueryExpressionInput]


@with_config(STRICT)
class QueryAnyInput(TypedDict):
    any: list[QueryExpressionInput]


QueryNotInput = TypedDict("QueryNotInput", {"not": "QueryExpressionInput"})
with_config(STRICT)(QueryNotInput)


if TYPE_CHECKING:
    QueryExpressionInput: TypeAlias = (
        QueryPredicateInput | QueryAllInput | QueryAnyInput | QueryNotInput
    )
else:
    QueryExpressionInput = TypeAliasType(
        "QueryExpressionInput",
        QueryPredicateInput | QueryAllInput | QueryAnyInput | QueryNotInput,
    )


@with_config(STRICT)
class QuerySortInput(TypedDict):
    field: Key
    direction: NotRequired[Literal["asc", "desc"]]
    nulls: NotRequired[Literal["first", "last"]]


@with_config(STRICT)
class QuerySpecInput(TypedDict):
    grammar_version: Literal[1]
    family: FamilyInput
    where: NotRequired[QueryExpressionInput]
    sort: NotRequired[list[QuerySortInput]]
    visibility: NotRequired[VisibilityInput]


@with_config(STRICT)
class QueryExecutionInput(TypedDict, total=False):
    as_of: Timestamp
    page_size: PageSize
    cursor: Annotated[str, Field(min_length=1, max_length=4096)]


@with_config(STRICT)
class MetricInput(TypedDict):
    operation: Literal["count", "sum", "min", "max", "average"]
    field: NotRequired[Key]


@with_config(STRICT)
class AggregationInput(TypedDict):
    query: QuerySpecInput
    group_by: NotRequired[Annotated[list[Key], Field(max_length=3)]]
    metrics: NotRequired[
        Annotated[list[MetricInput], Field(min_length=1, max_length=12)]
    ]


@with_config(STRICT)
class SearchInput(TypedDict):
    text: Annotated[str, Field(min_length=1, max_length=1024)]
    families: Annotated[list[FamilyInput], Field(min_length=1, max_length=14)]
    filters: NotRequired[dict[FamilyInput, QuerySpecInput]]
    visibility: NotRequired[VisibilityInput]
    include_excerpt: NotRequired[bool]
    historical: NotRequired[bool]


ID = TypeAdapter(Identifier)
TIME = TypeAdapter(Timestamp)
EXECUTION = TypeAdapter(QueryExecutionInput)
AGGREGATION = TypeAdapter(AggregationInput)
SEARCH = TypeAdapter(SearchInput)
SPEC = TypeAdapter(QuerySpecInput)
_LIST_OPERATORS = frozenset(
    {Op.IN, Op.NOT_IN, Op.BETWEEN, Op.HAS_ALL, Op.HAS_ANY, Op.HAS_NONE}
)
_UNARY = frozenset(
    {
        Op.IS_NULL,
        Op.IS_NOT_NULL,
        Op.HAS_NO_LABELS,
        Op.METADATA_EXISTS,
        Op.METADATA_MISSING,
    }
)
_METADATA_NUMERIC = frozenset(
    {Op.METADATA_LT, Op.METADATA_LTE, Op.METADATA_GT, Op.METADATA_GTE}
)
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_. -]{0,63}$")
_LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_PRIVATE_PARTS = frozenset(
    {
        "password",
        "secret",
        "credential",
        "credentials",
        "token",
        "authorization",
        "api_key",
    }
)


def _bounded_input(raw: object) -> None:
    stack = [(raw, 0)]
    size = 0
    while stack:
        value, depth = stack.pop()
        size += 1
        if depth > MAX_DEPTH * 2 + 6 or size > MAX_QUERY_BYTES:
            raise WorkManagerError(
                ErrorCode.QUERY_COMPLEXITY_LIMIT, "Query payload exceeds its limits"
            )
        if isinstance(value, (list, tuple)):
            for item in cast(list[object] | tuple[object, ...], value):
                stack.append((item, depth + 1))
        elif isinstance(value, dict):
            for key, item in cast(dict[object, object], value).items():
                size += len(key) if isinstance(key, str) else 1
                stack.append((item, depth + 1))
        elif isinstance(value, str):
            size += len(value)
    try:
        length = len(
            json.dumps(raw, ensure_ascii=False, allow_nan=False).encode("utf-8")
        )
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_QUERY, "Query must be a finite JSON document"
        ) from exc
    if length > MAX_QUERY_BYTES:
        raise WorkManagerError(
            ErrorCode.QUERY_COMPLEXITY_LIMIT, "Query payload exceeds its byte limit"
        )


def _value_error() -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.INVALID_QUERY_VALUE, "Predicate value has the wrong type or range"
    )


def normalized_label_key(value: str) -> str:
    key = re.sub(
        r"[\s_]+", "-", unicodedata.normalize("NFKC", value).strip().casefold()
    )
    if _LABEL.fullmatch(key) is None:
        raise WorkManagerError(
            ErrorCode.INVALID_QUERY_VALUE, "Label keys use letters, digits, and hyphens"
        )
    return key


def _scalar(definition: QueryFieldDefinition, raw: JsonValue) -> JsonValue:
    typ = definition.value_type
    if typ in {
        Value.STRING,
        Value.ENUM,
        Value.UUID,
        Value.DATETIME,
        Value.REFERENCES,
        Value.LABELS,
    }:
        if not isinstance(raw, str) or len(raw) > 1024:
            raise _value_error()
        if typ is Value.ENUM and raw not in definition.enum_values:
            raise _value_error()
        if typ is Value.LABELS:
            try:
                return str(UUID(raw))
            except ValueError:
                return normalized_label_key(raw)
        if definition.field == "assignment_roles":
            if raw not in tuple(role.value for role in AssignmentRole):
                raise _value_error()
            return raw
        if typ is Value.UUID or (
            typ is Value.REFERENCES and definition.field != "changed_paths"
        ):
            try:
                return str(UUID(raw))
            except ValueError as exc:
                raise _value_error() from exc
        if typ is Value.DATETIME:
            try:
                return timestamp(TIME.validate_python(raw))
            except ValidationError as exc:
                raise _value_error() from exc
        return raw
    if typ is Value.BOOLEAN and isinstance(raw, bool):
        return raw
    if typ is Value.INTEGER and type(raw) is int and -(2**63) <= raw <= 2**63 - 1:
        return raw
    raise _value_error()


def _metadata_path(segments: list[str]) -> tuple[str, ...]:
    if not 1 <= len(segments) <= 5 or any(
        _SEGMENT.fullmatch(segment) is None or segment.casefold() in _PRIVATE_PARTS
        for segment in segments
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_METADATA_PATH, "Invalid or protected metadata path"
        )
    return tuple(segments)


def _predicate(
    data: QueryPredicateInput, fields: dict[str, QueryFieldDefinition]
) -> QueryPredicate:
    identifier = data["field"]
    definition = fields.get(identifier)
    if definition is None:
        raise WorkManagerError(
            ErrorCode.UNKNOWN_QUERY_FIELD, "Field is not registered for this family"
        )
    op = Op(data["op"])
    if op not in definition.operators:
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_QUERY_OPERATOR,
            "Operator is not supported for this field",
        )
    has_value = "value" in data
    if has_value == (op in _UNARY):
        raise _value_error()
    value = data.get("value")
    if definition.value_type is Value.METADATA:
        path = _metadata_path(data.get("path", []))
        if (
            isinstance(value, (dict, list))
            or isinstance(value, str)
            and len(value) > 1024
        ):
            raise _value_error()
        if op in _METADATA_NUMERIC and (
            type(value) not in {int, float}
            or not isinstance(value, (int, float))
            or abs(value) > 2**63
            or not math.isfinite(value)
        ):
            raise _value_error()
        return QueryPredicate(identifier, op, value, path)
    if "path" in data:
        raise WorkManagerError(
            ErrorCode.INVALID_METADATA_PATH, "Only metadata predicates use paths"
        )
    if op in _LIST_OPERATORS:
        if (
            not isinstance(value, list)
            or not 1 <= len(value) <= 100
            or (op is Op.BETWEEN and len(value) != 2)
        ):
            raise _value_error()
        values = [_scalar(definition, raw) for raw in value]
        if op is Op.BETWEEN:
            a, b = values
            if isinstance(a, int) and isinstance(b, int) and a > b:
                raise _value_error()
            if (
                isinstance(a, str)
                and isinstance(b, str)
                and datetime.fromisoformat(a) > datetime.fromisoformat(b)
            ):
                raise _value_error()
        return QueryPredicate(identifier, op, values)
    return QueryPredicate(
        identifier, op, None if op in _UNARY else _scalar(definition, value)
    )


def _expression(
    data: QueryExpressionInput, fields: dict[str, QueryFieldDefinition]
) -> QueryExpression:
    nodes = predicates = 0

    def walk(entry: QueryExpressionInput, depth: int) -> QueryExpression:
        nonlocal nodes, predicates
        nodes += 1
        if depth > MAX_DEPTH or nodes > MAX_NODES:
            raise WorkManagerError(
                ErrorCode.QUERY_COMPLEXITY_LIMIT, "Query expression is too complex"
            )
        if "all" in entry:
            return QueryAll(tuple(walk(value, depth + 1) for value in entry["all"]))
        if "any" in entry:
            return QueryAny(tuple(walk(value, depth + 1) for value in entry["any"]))
        if "not" in entry:
            return QueryNot(walk(entry["not"], depth + 1))
        predicates += 1
        if predicates > MAX_PREDICATES:
            raise WorkManagerError(
                ErrorCode.QUERY_COMPLEXITY_LIMIT, "Too many query predicates"
            )
        return _predicate(entry, fields)

    return walk(data, 1)


def _check_operators(value: object) -> None:
    if not isinstance(value, dict):
        return
    node = cast(dict[object, object], value)
    if "op" in node and node["op"] not in tuple(Op):
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_QUERY_OPERATOR, "Unknown query operator"
        )
    for key in ("all", "any"):
        group = node.get(key)
        if isinstance(group, list):
            for entry in cast(list[object], group):
                _check_operators(entry)
    if "not" in node:
        _check_operators(node["not"])


def parse_query(raw: object) -> QuerySpec:
    candidate = query_document(raw) if isinstance(raw, QuerySpec) else raw
    if not isinstance(candidate, dict):
        raise WorkManagerError(ErrorCode.INVALID_QUERY, "Query must be a JSON object")
    document = cast(dict[str, object], candidate)
    _bounded_input(document)
    if (
        type(document.get("grammar_version")) is not int
        or document["grammar_version"] != 1
    ):
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_QUERY_VERSION, "Only grammar version 1 is supported"
        )
    try:
        family = ResourceFamily(str(document.get("family", "")))
    except ValueError as exc:
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_QUERY_FAMILY, "Unknown query family"
        ) from exc
    try:
        data = SPEC.validate_python(document)
    except ValidationError as exc:
        _check_operators(document.get("where"))
        if any(error["loc"] and error["loc"][0] == "sort" for error in exc.errors()):
            raise WorkManagerError(
                ErrorCode.INVALID_SORT_CONFIGURATION, "Invalid sort configuration"
            ) from exc
        raise WorkManagerError(
            ErrorCode.INVALID_QUERY_EXPRESSION, "Invalid query shape"
        ) from exc
    fields = REGISTRY[family]
    expression = _expression(data.get("where", {"all": []}), fields)
    entries = data.get("sort", [])
    if len(entries) > MAX_SORT or len({entry["field"] for entry in entries}) != len(
        entries
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_SORT_CONFIGURATION, "Too many or duplicate sort fields"
        )
    sorts: list[QuerySort] = []
    for entry in entries:
        definition = fields.get(entry["field"])
        if definition is None or not definition.sortable:
            raise WorkManagerError(
                ErrorCode.INVALID_SORT_FIELD, "Field cannot be used for sorting"
            )
        sorts.append(
            QuerySort(
                entry["field"],
                entry.get("direction") == "desc",
                entry.get("nulls") == "first",
            )
        )
    return QuerySpec(
        1,
        family,
        expression,
        tuple(sorts),
        DiscoveryVisibility(data.get("visibility", "available")),
    )


def expression_document(value: QueryExpression) -> JsonObject:
    if isinstance(value, QueryAll):
        return {"all": [expression_document(item) for item in value.expressions]}
    if isinstance(value, QueryAny):
        return {"any": [expression_document(item) for item in value.expressions]}
    if isinstance(value, QueryNot):
        return {"not": expression_document(value.expression)}
    document: JsonObject = {"field": value.field, "op": value.operator.value}
    if value.operator not in _UNARY:
        document["value"] = value.value
    if value.path:
        document["path"] = list(value.path)
    return document


def query_document(value: QuerySpec) -> JsonObject:
    return {
        "grammar_version": value.grammar_version,
        "family": value.family.value,
        "where": expression_document(value.where),
        "visibility": value.visibility.value,
        "sort": [
            {
                "field": order.field,
                "direction": "desc" if order.descending else "asc",
                "nulls": "first" if order.nulls_first else "last",
            }
            for order in value.sort
        ],
    }


def aggregation_request(
    raw: AggregationInput,
) -> tuple[QuerySpec, tuple[str, ...], tuple[QueryMetric, ...]]:
    _bounded_input(raw)
    spec = parse_query(raw["query"]) if "query" in raw else None
    try:
        data = AGGREGATION.validate_python(raw)
    except ValidationError as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_AGGREGATION, "Invalid aggregation request"
        ) from exc
    if spec is None:
        raise WorkManagerError(
            ErrorCode.INVALID_AGGREGATION, "Aggregation requires a query"
        )
    fields = REGISTRY[spec.family]
    group = tuple(data.get("group_by", []))
    if len(set(group)) != len(group) or any(
        name not in fields or not fields[name].groupable for name in group
    ):
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_GROUPING, "One or more fields cannot be grouped"
        )
    if (
        sum(
            fields[name].value_type in {Value.REFERENCES, Value.LABELS}
            for name in group
        )
        > 1
    ):
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_GROUPING,
            "Only one multi-valued grouping is supported",
        )
    metrics = tuple(
        QueryMetric(entry["operation"], entry.get("field"))
        for entry in data.get("metrics", [{"operation": "count"}])
    )
    for metric in metrics:
        if metric.operation == "count" and metric.field is None:
            continue
        if (
            metric.field is None
            or metric.field not in fields
            or not fields[metric.field].aggregatable
        ):
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_AGGREGATION_FIELD,
                "Field does not support this aggregation",
            )
    return spec, group, metrics
