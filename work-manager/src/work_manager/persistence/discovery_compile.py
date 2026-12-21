from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import ColumnElement, Table, and_, false, func, or_, true

from work_manager.core.discovery import (
    QueryAll,
    QueryAny,
    QueryExpression,
    QueryNot,
    QueryOperator,
)

_GUID = frozenset(
    {
        "id",
        "type_id",
        "status_id",
        "work_item_id",
        "actor_id",
        "created_by",
        "recorded_by",
    }
)
_PUSHED = _GUID | frozenset(
    {
        "version",
        "definition_revision",
        "content_revision",
        "criterion_revision",
        "title",
        "name",
        "key",
        "priority",
        "kind",
        "event_type",
        "maturity",
        "disposition",
        "required",
        "active",
        "result",
        "decision",
        "revision_kind",
        "revision_number",
    }
)


@dataclass(frozen=True, slots=True)
class PredicateSQL:
    condition: ColumnElement[bool] | None
    exact: bool


def compile_predicate(table: Table, expression: QueryExpression) -> PredicateSQL:
    """Push only parameterized predicates with the same semantics as the evaluator."""
    if isinstance(expression, (QueryAll, QueryAny)):
        children = tuple(
            compile_predicate(table, value) for value in expression.expressions
        )
        parts = tuple(
            value.condition for value in children if value.condition is not None
        )
        exact = all(value.exact for value in children)
        if isinstance(expression, QueryAll):
            return PredicateSQL(
                and_(*parts) if parts else true() if exact else None, exact
            )
        return (
            PredicateSQL(or_(*parts) if parts else false(), True)
            if exact
            else PredicateSQL(None, False)
        )
    if isinstance(expression, QueryNot):
        child = compile_predicate(table, expression.expression)
        if child.exact and child.condition is not None:
            return PredicateSQL(~child.condition, True)
        return PredicateSQL(None, False)
    if expression.field not in _PUSHED or expression.field not in table.c:
        return PredicateSQL(None, False)
    column, op, raw = table.c[expression.field], expression.operator, expression.value

    def parameter(value: object) -> object:
        if expression.field in _GUID and isinstance(value, str):
            return UUID(value)
        return value

    if op in (QueryOperator.EQ, QueryOperator.NE):
        statement = (
            column == parameter(raw)
            if op is QueryOperator.EQ
            else column != parameter(raw)
        )
    elif op in (QueryOperator.IN, QueryOperator.NOT_IN) and isinstance(raw, list):
        values = [parameter(value) for value in raw]
        statement = (
            column.in_(values) if op is QueryOperator.IN else column.not_in(values)
        )
        if op is QueryOperator.NOT_IN:
            statement = and_(column.is_not(None), statement)
    elif op is QueryOperator.IS_NULL:
        statement = column.is_(None)
    elif op is QueryOperator.IS_NOT_NULL:
        statement = column.is_not(None)
    else:
        return PredicateSQL(None, False)
    return PredicateSQL(func.coalesce(statement, false()), True)
