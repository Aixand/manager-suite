from collections.abc import Callable
from datetime import datetime

from work_manager.core.discovery import (
    QueryAll,
    QueryAny,
    QueryExpression,
    QueryNot,
    QueryPredicate,
)
from work_manager.core.discovery import (
    QueryOperator as Op,
)
from work_manager.core.shared import JsonValue

_DATE_FIELDS = frozenset(
    {
        "created_at",
        "updated_at",
        "started_at",
        "completed_at",
        "planned_start_at",
        "planned_end_at",
        "due_at",
        "ended_at",
        "reported_at",
        "recorded_at",
        "observed_at",
        "assessed_at",
        "decided_at",
        "occurred_at",
    }
)


def _equal(left: JsonValue, right: JsonValue) -> bool:
    return type(left) is type(right) and left == right


def _ordered(left: JsonValue, right: JsonValue, operator: Op, field: str) -> bool:
    if isinstance(left, str) and isinstance(right, str) and field in _DATE_FIELDS:
        a, b = datetime.fromisoformat(left), datetime.fromisoformat(right)
        return (
            a < b
            if operator in {Op.LT, Op.METADATA_LT}
            else (
                a <= b
                if operator in {Op.LTE, Op.METADATA_LTE}
                else a > b
                if operator in {Op.GT, Op.METADATA_GT}
                else a >= b
            )
        )
    if (
        isinstance(left, (int, float))
        and not isinstance(left, bool)
        and isinstance(right, (int, float))
        and not isinstance(right, bool)
    ):
        return (
            left < right
            if operator in {Op.LT, Op.METADATA_LT}
            else (
                left <= right
                if operator in {Op.LTE, Op.METADATA_LTE}
                else left > right
                if operator in {Op.GT, Op.METADATA_GT}
                else left >= right
            )
        )
    return False


def _metadata(left: JsonValue, predicate: QueryPredicate) -> bool:
    op, right = predicate.operator, predicate.value
    for piece in predicate.path:
        if not isinstance(left, dict) or piece not in left:
            return op is Op.METADATA_MISSING
        left = left[piece]
    if op in {Op.METADATA_EXISTS, Op.METADATA_MISSING}:
        return op is Op.METADATA_EXISTS
    if isinstance(left, (dict, list)):
        return False
    if op in {Op.METADATA_EQ, Op.METADATA_NE}:
        equal = _equal(left, right)
        return equal if op is Op.METADATA_EQ else not equal
    return _ordered(left, right, op, predicate.field)


def evaluate_predicate(left: JsonValue, predicate: QueryPredicate) -> bool:
    op, right = predicate.operator, predicate.value
    if predicate.path:
        return _metadata(left, predicate)
    if op in {Op.IS_NULL, Op.IS_NOT_NULL}:
        return (left is None) if op is Op.IS_NULL else (left is not None)
    if left is None:
        return False
    if op in {Op.EQ, Op.NE}:
        if (
            predicate.field in _DATE_FIELDS
            and isinstance(left, str)
            and isinstance(right, str)
        ):
            equal = datetime.fromisoformat(left) == datetime.fromisoformat(right)
        else:
            equal = _equal(left, right)
        return equal if op is Op.EQ else not equal
    if op in {Op.IN, Op.NOT_IN}:
        if not isinstance(right, list):
            return False
        match = any(
            evaluate_predicate(left, QueryPredicate(predicate.field, Op.EQ, item))
            for item in right
        )
        return match if op is Op.IN else not match
    if op is Op.BETWEEN and isinstance(right, list) and len(right) == 2:
        return _ordered(left, right[0], Op.GTE, predicate.field) and _ordered(
            left, right[1], Op.LTE, predicate.field
        )
    if op in {Op.LT, Op.LTE, Op.GT, Op.GTE}:
        return _ordered(left, right, op, predicate.field)
    if op is Op.HAS_NO_LABELS:
        return left == []
    if (
        op in {Op.HAS_ANY, Op.HAS_ALL, Op.HAS_NONE}
        and isinstance(left, list)
        and isinstance(right, list)
    ):
        matches = [item in left for item in right]
        return (
            any(matches)
            if op is Op.HAS_ANY
            else (all(matches) if op is Op.HAS_ALL else not any(matches))
        )
    if op is Op.CONTAINS and isinstance(left, list):
        return right in left
    if isinstance(left, str) and isinstance(right, str):
        if op is Op.CONTAINS:
            return right.casefold() in left.casefold()
        if op is Op.STARTS_WITH:
            return left.casefold().startswith(right.casefold())
    return False


def evaluate_expression(
    expression: QueryExpression, value: Callable[[str], JsonValue]
) -> bool:
    if isinstance(expression, QueryAll):
        return all(
            evaluate_expression(child, value) for child in expression.expressions
        )
    if isinstance(expression, QueryAny):
        return any(
            evaluate_expression(child, value) for child in expression.expressions
        )
    if isinstance(expression, QueryNot):
        return not evaluate_expression(expression.expression, value)
    return evaluate_predicate(value(expression.field), expression)
