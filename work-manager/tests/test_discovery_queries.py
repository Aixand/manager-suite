from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import Column, MetaData, String, Table, select

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    AggregationInput,
    QuerySpecInput,
    export_query_aggregation,
    export_query_capabilities,
    export_query_page,
)
from work_manager.application.discovery.queries import page_items
from work_manager.application.discovery.tokens import read_session
from work_manager.application.discovery.validation import QueryExpressionInput
from work_manager.core.discovery import (
    QueryAll,
    QueryAny,
    QueryNot,
    QueryOperator,
    QueryPredicate,
)
from work_manager.core.query_evaluation import evaluate_expression
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef
from work_manager.persistence.discovery_compile import compile_predicate

WORK: QuerySpecInput = {"grammar_version": 1, "family": "work_item"}


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"grammar_version": 2}, ErrorCode.UNSUPPORTED_QUERY_VERSION),
        ({"family": "contacts"}, ErrorCode.UNSUPPORTED_QUERY_FAMILY),
        (
            {"where": {"field": "a_random_attribute", "op": "eq", "value": 1}},
            ErrorCode.UNKNOWN_QUERY_FIELD,
        ),
        (
            {"where": {"all": [{"field": "title", "op": "glob", "value": "a"}]}},
            ErrorCode.UNSUPPORTED_QUERY_OPERATOR,
        ),
        (
            {"where": {"field": "title", "op": "eq", "value": 1}},
            ErrorCode.INVALID_QUERY_VALUE,
        ),
        (
            {"where": {"field": "version", "op": "eq", "value": True}},
            ErrorCode.INVALID_QUERY_VALUE,
        ),
        ({"where": {"all": [], "any": []}}, ErrorCode.INVALID_QUERY_EXPRESSION),
        ({"sort": [{"field": "metadata"}]}, ErrorCode.INVALID_SORT_FIELD),
        (
            {"sort": [{"field": "title", "direction": "sideways"}]},
            ErrorCode.INVALID_SORT_CONFIGURATION,
        ),
        (
            {
                "where": {
                    "field": "metadata",
                    "op": "metadata_exists",
                    "path": ["api_key"],
                }
            },
            ErrorCode.INVALID_METADATA_PATH,
        ),
    ],
)
def test_structured_grammar_rejects_malformed_inputs(
    manager: WorkManager,
    patch: dict[str, object],
    code: ErrorCode,
) -> None:
    with pytest.raises(WorkManagerError) as failure:
        manager.validate_query(cast(QuerySpecInput, {**WORK, **patch}))
    assert failure.value.code is code
    assert export_query_capabilities(manager.get_query_capabilities())[
        "grammar_versions"
    ] == [1]


def test_query_limits_and_parameterized_compiler(manager: WorkManager) -> None:
    expression: QueryExpressionInput = {"all": []}
    for _ in range(15):
        expression = {"not": expression}
    with pytest.raises(WorkManagerError) as failure:
        manager.validate_query({**WORK, "where": expression})
    assert failure.value.code is ErrorCode.QUERY_COMPLEXITY_LIMIT

    table = Table("work_items", MetaData(), Column("title", String))
    title = "Ada's two-word title"
    parsed = manager.validate_query(
        {**WORK, "where": {"field": "title", "op": "eq", "value": title}}
    )
    prepared = compile_predicate(table, parsed.where)
    assert prepared.exact and prepared.condition is not None
    statement = select(table.c.title).where(prepared.condition).compile()
    assert title not in str(statement) and title in statement.params.values()
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": title})
    manager.create_work_item({"title": "A different title"})
    page = manager.query_resources(scope, parsed)
    assert [row["target"]["id"] for row in export_query_page(page)["items"]] == [
        str(item.id)
    ]


def test_nested_boolean_metadata_null_and_missing(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    documents: list[JsonObject] = [
        {"review": {"score": None}},
        {},
        {"review": {"score": 1}},
        {"review": {"score": 1.0}},
        {"review": {"score": True}},
        {"review": {"score": "1"}},
        {"review": {"score": []}},
    ]
    fixtures = [
        manager.create_work_item({"title": str(index), "metadata": data})
        for index, data in enumerate(documents)
    ]

    def match(expression: QueryExpressionInput) -> set[UUID]:
        return {
            row.target.id
            for row in manager.query_resources(
                scope, {**WORK, "where": expression}
            ).items
        }

    assert match({"all": []}) == {item.id for item in fixtures}
    assert not match({"any": []})
    assert match(
        {
            "all": [
                {
                    "any": [
                        {
                            "field": "metadata",
                            "path": ["review", "score"],
                            "op": "metadata_eq",
                            "value": None,
                        },
                        {
                            "field": "metadata",
                            "path": ["review", "score"],
                            "op": "metadata_missing",
                        },
                    ]
                },
                {"not": {"field": "title", "op": "eq", "value": "1"}},
            ],
        }
    ) == {fixtures[0].id}
    for index, operand in enumerate((1, 1.0, True, "1"), start=2):
        assert match(
            {
                "field": "metadata",
                "path": ["review", "score"],
                "op": "metadata_eq",
                "value": operand,
            }
        ) == {fixtures[index].id}
    assert match({"field": "due_at", "op": "is_null"}) == {item.id for item in fixtures}


def test_label_version_and_aggregation_semantics(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    alpha = manager.create_work_item({"title": "Alpha"})
    beta = manager.create_work_item({"title": "Beta"})
    gamma = manager.create_work_item({"title": "Gamma"})
    alpha = manager.update_work_planning(
        scope, alpha.id, {"estimated_minutes": 30}, alpha.version
    )
    beta = manager.update_work_planning(
        scope, beta.id, {"estimated_minutes": 90}, beta.version
    )
    tech = manager.create_label(scope, {"name": "Technical Debt"})
    urgent = manager.create_label(scope, {"name": "Urgent"})
    assert tech.key == "technical-debt"
    with pytest.raises(WorkManagerError) as failure:
        manager.create_label(scope, {"name": "ＴＥＣＨＮＩＣＡＬ_DEBT"})
    assert failure.value.code is ErrorCode.LABEL_KEY_CONFLICT
    alpha_ref = ResourceRef(ResourceKind.WORK_ITEM, alpha.id)
    beta_ref = ResourceRef(ResourceKind.WORK_ITEM, beta.id)
    link = manager.attach_label(scope, tech.id, alpha_ref)
    manager.attach_label(scope, urgent.id, alpha_ref)
    manager.attach_label(scope, tech.id, beta_ref)
    with pytest.raises(WorkManagerError) as failure:
        manager.attach_label(scope, tech.id, alpha_ref)
    assert failure.value.code is ErrorCode.LABEL_ASSOCIATION_EXISTS
    assert (
        manager.count_resources(
            scope,
            {
                **WORK,
                "where": {
                    "field": "labels",
                    "op": "has_all",
                    "value": ["TECHNICAL DEBT", str(urgent.id)],
                },
            },
        )
        == 1
    )
    request: AggregationInput = {
        "query": WORK,
        "group_by": ["labels"],
        "metrics": [
            {"operation": op, "field": "estimated_effort_minutes"}
            for op in ("count", "sum", "min", "max", "average")
        ],
    }
    assert manager.query_resources(scope, WORK, page_size=1).has_more
    grouped = export_query_aggregation(manager.group_resources(scope, request))
    assert grouped["resource_count"] == 3 and grouped["overlapping_groups"]
    assert [entry["value"] for entry in grouped["metrics"]] == [2, 120, 30, 90, 60]
    assert {
        (entry["known_count"], entry["missing_count"]) for entry in grouped["metrics"]
    } == {(2, 1)}
    result = {
        str(group["key"][0]): group["resource_count"] for group in grouped["groups"]
    }
    assert result[str(tech.id)] == 2
    assert result[str(urgent.id)] == 1
    assert sum(result.values()) == 4
    nulls: QuerySpecInput = {
        **WORK,
        "sort": [{"field": "estimated_effort_minutes", "direction": "desc"}],
    }
    assert [item.target.id for item in manager.query_resources(scope, nulls).items] == [
        beta.id,
        alpha.id,
        gamma.id,
    ]
    nulls["sort"] = [{"field": "estimated_effort_minutes", "nulls": "first"}]
    assert manager.query_resources(scope, nulls).items[0].target.id == gamma.id
    detached = manager.detach_label(
        scope, tech.id, alpha_ref, expected_version=link.version
    )
    assert tech.id not in [
        row.id for row in manager.list_resource_labels(scope, alpha_ref).items
    ]
    reattached = manager.attach_label(scope, tech.id, alpha_ref)
    assert reattached.id == link.id and reattached.version == detached.version + 1
    archived = manager.archive_label(scope, tech.id, tech.version)
    assert (
        manager.count_resources(
            scope,
            {
                **WORK,
                "where": {"field": "labels", "op": "has_any", "value": [str(tech.id)]},
            },
        )
        == 0
    )
    manager.restore_label(scope, tech.id, archived.version)
    assert manager.list_labeled_resources(scope, tech.id).total == 2


def test_cursor_read_cut_scope_generation_and_restart(
    manager: WorkManager,
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    start = datetime(2030, 1, 2, tzinfo=UTC)
    at = start - timedelta(days=1)
    for _ in range(3):
        item = manager.create_work_item({"title": "Equal priority"})
        manager.update_work_planning(scope, item.id, {"due_at": at}, item.version)
    query: QuerySpecInput = {
        **WORK,
        "where": {"field": "overdue", "op": "eq", "value": True},
        "sort": [{"field": "title"}],
    }
    monkeypatch.setattr(
        "work_manager.application.discovery.tokens.utc_now", lambda: start
    )
    first = manager.query_resources(scope, query, page_size=1)
    cursor = first.next_cursor
    assert cursor is not None and first.total == 3
    monkeypatch.setattr("work_manager.application.discovery.tokens.utc_now", lambda: at)
    with open_work_manager(database) as reopened:
        rest = reopened.query_resources(scope, query, page_size=2, cursor=cursor)
    keys = [row.target.id for row in first.items + rest.items]
    assert keys == sorted(set(keys)) and len(keys) == 3
    assert rest.read_cut == first.read_cut
    other = manager.create_workspace({"name": "Other"})
    assert manager.query_resources(other.id, WORK).total == 0
    for scope_id, query_spec, token, code in [
        (
            scope,
            query,
            ("A" if cursor[0] != "A" else "B") + cursor[1:],
            ErrorCode.INVALID_CURSOR,
        ),
        (scope, WORK, cursor, ErrorCode.CURSOR_QUERY_MISMATCH),
        (other.id, query, cursor, ErrorCode.CURSOR_SCOPE_MISMATCH),
    ]:
        with pytest.raises(WorkManagerError) as failure:
            manager.query_resources(scope_id, query_spec, cursor=token)
        assert failure.value.code is code
    manager.create_label(scope, {"name": "Cut advanced"})
    with pytest.raises(WorkManagerError) as failure:
        manager.query_resources(scope, query, cursor=cursor)
    assert failure.value.code is ErrorCode.STALE_CURSOR


@given(st.lists(st.booleans(), max_size=20))
def test_boolean_relations(values: list[bool]) -> None:
    predicates = tuple(
        QueryPredicate("active", QueryOperator.EQ, value) for value in values
    )
    matches = [value is True for value in values]

    def state(_: str) -> bool:
        return True

    assert evaluate_expression(QueryAll(predicates), state) == all(matches)
    assert evaluate_expression(QueryAny(predicates), state) == any(matches)
    equivalent = QueryAll(tuple(QueryNot(item) for item in predicates))
    assert evaluate_expression(
        QueryNot(QueryAny(predicates)), state
    ) == evaluate_expression(equivalent, state)


@given(
    st.lists(st.integers(min_value=0, max_value=500), unique=True, max_size=25),
    st.integers(min_value=1, max_value=10),
)
def test_cursor_progression_covers_each_canonical_key(
    values: list[int], limit: int
) -> None:
    values.sort()
    workspace, actor, key = UUID(int=2), UUID(int=3), bytes(range(32))
    cut = datetime(2030, 1, 1, tzinfo=UTC)
    collected: list[int] = []
    cursor = None
    while True:
        bound = read_session(workspace, actor, 9, key, "query", cut, cursor)
        page = page_items(values, bound, limit, str)
        collected.extend(page.items)
        assert page.total == len(values)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert collected == values


def test_candidate_batches_preserve_workspace_and_ancestor_visibility(
    manager: WorkManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "work_manager.application.discovery.queries.WORK_CANDIDATE_BATCH_SIZE", 2
    )
    scope = manager.initialize_storage().defaults.workspace_id
    root = manager.create_work_item({"title": "Archived root"})
    child = manager.create_child_work_item(scope, root.id, {"title": "Archived child"})
    visible = [
        manager.create_work_item({"title": f"Current {index}"}) for index in range(3)
    ]
    foreign = manager.create_workspace({"name": "Other"})
    manager.create_work_item({"title": "Other work", "workspace_id": foreign.id})
    manager.archive_work_item(scope, root.id, root.version)

    assert {
        record.target.id for record in manager.query_resources(scope, WORK).items
    } == {item.id for item in visible}
    assert manager.count_resources(scope, WORK) == 3
    all_work: QuerySpecInput = {**WORK, "visibility": "include_archived"}
    assert {
        record.target.id for record in manager.query_resources(scope, all_work).items
    } == {root.id, child.id, *(item.id for item in visible)}
    assert manager.count_resources(scope, all_work) == 5
