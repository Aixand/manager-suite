from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cmp_to_key
from itertools import islice, product
from typing import TypeVar
from uuid import UUID

from work_manager.application.common import canonical, require_workspace, resolve_caller
from work_manager.application.discovery.fields import (
    MAX_CANDIDATES,
    MAX_DEPTH,
    MAX_GROUPS,
    MAX_NODES,
    MAX_PAGE,
    MAX_PREDICATES,
    MAX_QUERY_BYTES,
    MAX_SORT,
    REGISTRY,
    family_capabilities,
)
from work_manager.application.discovery.redaction import redact_context
from work_manager.application.discovery.tokens import (
    ReadSession,
    fingerprint,
    read_session,
)
from work_manager.application.discovery.validation import (
    EXECUTION,
    ID,
    AggregationInput,
    QuerySpecInput,
    aggregation_request,
    parse_query,
    query_document,
)
from work_manager.application.discovery.values import query_values
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import RequestScope, Storage, WorkRepository
from work_manager.application.validation import CallerContext, validate
from work_manager.core.discovery import (
    AggregateMetric,
    DiscoveryRecord,
    QueryAggregation,
    QueryAll,
    QueryAny,
    QueryCapabilities,
    QueryExpression,
    QueryGroup,
    QueryMetric,
    QueryNot,
    QueryPage,
    QuerySort,
    QuerySpec,
    QueryValueType,
    ResourceFamily,
)
from work_manager.core.planning import Priority
from work_manager.core.query_evaluation import evaluate_expression
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind, ResourceRef

T = TypeVar("T")
Spec = QuerySpec | QuerySpecInput
WORK_CANDIDATE_BATCH_SIZE = 128


@dataclass(frozen=True, slots=True)
class Match:
    record: DiscoveryRecord
    values: JsonObject


def _fields(expression: QueryExpression) -> frozenset[str]:
    if isinstance(expression, (QueryAll, QueryAny)):
        return frozenset(
            field for child in expression.expressions for field in _fields(child)
        )
    if isinstance(expression, QueryNot):
        return _fields(expression.expression)
    return frozenset({expression.field})


def _resolve_labels(
    view: DiscoveryView, expression: QueryExpression
) -> QueryExpression:
    if isinstance(expression, (QueryAny, QueryAll)):
        return replace(
            expression,
            expressions=tuple(
                _resolve_labels(view, value) for value in expression.expressions
            ),
        )
    if isinstance(expression, QueryNot):
        return QueryNot(_resolve_labels(view, expression.expression))
    if expression.field != "labels" or not isinstance(expression.value, list):
        return expression
    repo, scope = view.repo, view.scope
    values: list[JsonValue] = []
    for item in expression.value:
        if not isinstance(item, str):
            raise WorkManagerError(
                ErrorCode.INVALID_QUERY_VALUE, "Labels must be UUIDs or label keys"
            )
        try:
            identifier = UUID(item)
        except ValueError:
            label = repo.discovery_label_by_key(scope, item)
        else:
            label = repo.discovery_label(scope, identifier)
        if label is None or (
            not repo.allows_history
            and not view.visible(ResourceRef(ResourceKind.LABEL, label.id))
        ):
            raise WorkManagerError(
                ErrorCode.LABEL_NOT_FOUND, "Label is unavailable in this workspace"
            )
        values.append(str(label.id))
    return replace(expression, value=values)


def visible_query_records(
    view: DiscoveryView,
    family: ResourceFamily,
    expression: QueryExpression,
    identifiers: tuple[UUID, ...] | None = None,
) -> list[DiscoveryRecord]:
    records: list[DiscoveryRecord] = []
    kind = ResourceKind(family.value)
    with view.repo.discovery_candidates(
        view.scope, family, expression, identifiers=identifiers
    ) as candidates:
        while batch := tuple(islice(candidates, WORK_CANDIDATE_BATCH_SIZE)):
            if kind is ResourceKind.WORK_ITEM:
                view.prefetch_work_records(batch)
            for identifier in batch:
                record = view.record(ResourceRef(kind, identifier), family)
                if record is None:
                    continue
                if len(records) == MAX_CANDIDATES:
                    raise WorkManagerError(
                        ErrorCode.QUERY_EVALUATION_LIMIT,
                        "Exact evaluation exceeds the candidate limit",
                        {"limit": MAX_CANDIDATES},
                    )
                records.append(record)
    return records


def matching(
    repo: RequestScope,
    view: DiscoveryView,
    spec: QuerySpec,
    at: datetime,
    *,
    extra_fields: tuple[str, ...] = (),
    identifiers: tuple[UUID, ...] | None = None,
) -> list[Match]:
    expression = _resolve_labels(view, spec.where)
    fields = (
        _fields(expression)
        | frozenset(extra_fields)
        | frozenset(order.field for order in spec.sort)
    )
    found: list[Match] = []
    for record in visible_query_records(view, spec.family, expression, identifiers):
        repo.check_request_deadline()
        record = replace(record, document=redact_context(view, record.document))
        values = query_values(view, record, fields, at)
        if evaluate_expression(expression, values.get):
            found.append(Match(record, values))
    return found


def _cmp(left: str | int | float, right: str | int | float) -> int:
    if isinstance(left, str) and isinstance(right, str):
        return (left > right) - (left < right)
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return (left > right) - (left < right)
    return (str(left) > str(right)) - (str(left) < str(right))


def _sort_field(
    left: JsonValue, right: JsonValue, order: QuerySort, typ: QueryValueType
) -> int:
    if left is None or right is None:
        if left is None and right is None:
            return 0
        return (
            (-1 if left is None else 1)
            if order.nulls_first
            else (1 if left is None else -1)
        )
    if isinstance(left, str) and isinstance(right, str):
        if order.field == "priority":
            result = _cmp(Priority(left).importance, Priority(right).importance)
        elif typ is QueryValueType.DATETIME:
            first, second = datetime.fromisoformat(left), datetime.fromisoformat(right)
            result = (first > second) - (first < second)
        elif order.field == "position":
            result = _cmp(left, right)
        else:
            result = _cmp(left.casefold(), right.casefold())
    elif isinstance(left, (int, float)) and isinstance(right, (int, float)):
        result = _cmp(left, right)
    else:
        result = _cmp(canonical(left), canonical(right))
    return -result if order.descending else result


def sort_matches(values: list[Match], spec: QuerySpec) -> list[Match]:
    def compare(left: Match, right: Match) -> int:
        for order in spec.sort:
            definition = REGISTRY[spec.family][order.field]
            result = _sort_field(
                left.values.get(order.field),
                right.values.get(order.field),
                order,
                definition.value_type,
            )
            if result:
                return result
        return _cmp(left.record.target.id.hex, right.record.target.id.hex)

    return sorted(values, key=cmp_to_key(compare))


def page_items(
    items: list[T], session: ReadSession, page_size: int, key: Callable[[T], str]
) -> QueryPage[T]:
    start = 0
    if session.after is not None:
        position = next(
            (i for i, value in enumerate(items) if key(value) == session.after), None
        )
        if position is None:
            raise WorkManagerError(
                ErrorCode.STALE_CURSOR, "The previous page boundary is unavailable"
            )
        start = position + 1
    result = items[start : start + page_size]
    more = start + len(result) < len(items)
    return QueryPage(
        result,
        session.cursor(key(result[-1])) if result and more else None,
        more,
        session.read_cut,
        session.query_hash,
        len(items),
    )


def bound_session(
    repo: WorkRepository,
    scope: UUID,
    ctx: CallerContext,
    effective_query: JsonObject,
    as_of: datetime | None,
    cursor: str | None,
    *,
    bind_history_visibility: bool = False,
) -> ReadSession:
    require_workspace(repo, scope)
    actor = resolve_caller(repo, scope, ctx)
    generation, key = repo.discovery_cut(scope)
    if bind_history_visibility and not repo.allows_history:
        effective_query = {**effective_query, "history_visibility": False}
    return read_session(
        scope, actor, generation, key, fingerprint(effective_query), as_of, cursor
    )


def _metric(items: list[Match], metric: QueryMetric) -> AggregateMetric:
    if metric.field is None:
        return AggregateMetric(metric.operation, None, len(items), len(items), 0)
    field = metric.field
    known = [
        value
        for item in items
        if isinstance(value := item.values.get(field), (int, float))
        and not isinstance(value, bool)
    ]
    result: int | float | None = None
    if metric.operation == "count":
        result = len(known)
    elif known:
        match metric.operation:
            case "sum":
                result = sum(known)
            case "min":
                result = min(known)
            case "max":
                result = max(known)
            case "average":
                result = sum(known) / len(known)
            case "count":
                result = len(known)
            case _:
                raise WorkManagerError(
                    ErrorCode.INVALID_AGGREGATION, "Unsupported aggregation metric"
                )
    return AggregateMetric(
        metric.operation, field, result, len(known), len(items) - len(known)
    )


def _aggregate(
    items: list[Match],
    groups: tuple[str, ...],
    metrics: tuple[QueryMetric, ...],
    session: ReadSession,
) -> QueryAggregation:
    membership: dict[str, tuple[tuple[JsonValue, ...], list[Match]]] = {}
    overlaps = False
    if groups:
        for item in items:
            options: list[list[JsonValue]] = []
            for name in groups:
                value = item.values.get(name)
                options.append(value or [None] if isinstance(value, list) else [value])
            keys = {canonical(list(values)): values for values in product(*options)}
            overlaps |= len(keys) > 1
            for key, values in keys.items():
                _, population = membership.setdefault(key, (values, []))
                population.append(item)
            if len(membership) > MAX_GROUPS:
                raise WorkManagerError(
                    ErrorCode.AGGREGATION_LIMIT_EXCEEDED,
                    "Exact aggregation exceeds the group limit",
                )
    return QueryAggregation(
        len(items),
        tuple(_metric(items, metric) for metric in metrics),
        tuple(
            QueryGroup(
                key, len(values), tuple(_metric(values, metric) for metric in metrics)
            )
            for _, (key, values) in sorted(membership.items())
        ),
        overlaps,
        session.read_cut,
        session.query_hash,
    )


@dataclass(slots=True)
class DiscoveryQueries:
    _storage: Storage

    def validate_query(self, query: Spec) -> QuerySpec:
        return parse_query(query)

    def get_query_capabilities(self) -> QueryCapabilities:
        return QueryCapabilities(
            (1,),
            family_capabilities(),
            {
                "query_bytes": MAX_QUERY_BYTES,
                "expression_depth": MAX_DEPTH,
                "expression_nodes": MAX_NODES,
                "predicates": MAX_PREDICATES,
                "sort_fields": MAX_SORT,
                "page_size": MAX_PAGE,
                "evaluated_candidates": MAX_CANDIDATES,
                "groups": MAX_GROUPS,
            },
            "sqlite_fts5_unicode61",
        )

    def query_resources(
        self,
        workspace_id: UUID,
        query: Spec,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        return self._query_resources(
            workspace_id, parse_query(query), page_size, cursor, as_of, context
        )

    def _query_resources(
        self,
        workspace_id: UUID,
        spec: QuerySpec,
        page_size: int | None,
        cursor: str | None,
        as_of: datetime | None,
        context: CallerContext | None,
        *,
        binding: JsonObject | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        page, after, at = execution(page_size, cursor, as_of)
        with self._storage.transaction() as repo:
            effective: JsonObject = {"query": query_document(spec)}
            if binding is not None:
                effective["binding"] = binding
            run = bound_session(
                repo,
                scope,
                ctx,
                effective,
                at,
                after,
                bind_history_visibility=True,
            )
            view = DiscoveryView(repo, scope, spec.visibility)
            result = [
                value.record
                for value in sort_matches(
                    matching(repo, view, spec, run.evaluated_at), spec
                )
            ]
            return page_items(result, run, page, lambda value: value.target.id.hex)

    def aggregate_resources(
        self,
        workspace_id: UUID,
        request: AggregationInput,
        *,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryAggregation:
        spec, groups, metrics = aggregation_request(request)
        return self._aggregate_resources(
            workspace_id, spec, groups, metrics, as_of, context
        )

    def _aggregate_resources(
        self,
        workspace_id: UUID,
        spec: QuerySpec,
        groups: tuple[str, ...],
        metrics: tuple[QueryMetric, ...],
        as_of: datetime | None,
        context: CallerContext | None,
    ) -> QueryAggregation:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        _, _, at = execution(None, None, as_of)
        with self._storage.transaction() as repo:
            run = bound_session(
                repo,
                scope,
                ctx,
                {
                    "query": query_document(spec),
                    "groups": list(groups),
                    "metrics": [
                        {"operation": value.operation, "field": value.field}
                        for value in metrics
                    ],
                },
                at,
                None,
                bind_history_visibility=True,
            )
            view = DiscoveryView(repo, scope, spec.visibility)
            fields = (
                tuple(metric.field for metric in metrics if metric.field is not None)
                + groups
            )
            return _aggregate(
                matching(repo, view, spec, run.evaluated_at, extra_fields=fields),
                groups,
                metrics,
                run,
            )

    def count_resources(
        self,
        workspace_id: UUID,
        query: Spec,
        *,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> int:
        return self.get_query_summary(
            workspace_id, query, as_of=as_of, context=context
        ).resource_count

    def get_query_summary(
        self,
        workspace_id: UUID,
        query: Spec,
        *,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryAggregation:
        return self._aggregate_resources(
            workspace_id,
            parse_query(query),
            (),
            (QueryMetric("count"),),
            as_of,
            context,
        )

    def group_resources(
        self,
        workspace_id: UUID,
        request: AggregationInput,
        *,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryAggregation:
        return self.aggregate_resources(
            workspace_id, request, as_of=as_of, context=context
        )


def execution(
    page_size: int | None,
    cursor: object,
    as_of: datetime | None,
) -> tuple[int, str | None, datetime | None]:
    raw: dict[str, object] = {}
    if page_size is not None:
        if type(page_size) is not int or not 1 <= page_size <= MAX_PAGE:
            raise WorkManagerError(
                ErrorCode.INVALID_PAGE_SIZE, "Page size is outside the supported range"
            )
        raw["page_size"] = page_size
    if cursor is not None:
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 4096:
            raise WorkManagerError(ErrorCode.INVALID_CURSOR, "Cursor is invalid")
        raw["cursor"] = cursor
    if as_of is not None:
        raw["as_of"] = as_of
    data = validate(EXECUTION, raw)
    return data.get("page_size", 50), data.get("cursor"), data.get("as_of")
