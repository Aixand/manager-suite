import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    ContextBudgetInput,
    ContextOptions,
    ContextSectionState,
    Section,
    export_context_package,
    export_relationship_traversal,
    serialize_context_package,
)
from work_manager.application.discovery.budget import (
    ContextEntry,
    SectionPlan,
    fit_context,
)
from work_manager.application.discovery.context_models import (
    ContextManifest,
    ContextPackage,
)
from work_manager.application.discovery.sections import SectionAssembler
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.core.discovery import DiscoveryRecord, QueryReadCut, ResourceFamily
from work_manager.core.shared import ResourceKind, ResourceRef


def test_hierarchy_collection_and_bounded_relationship_cycles(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    parent = manager.create_work_item({"title": "Root"})
    child = manager.create_child_work_item(scope, parent.id, {"title": "Child"})
    grandchild = manager.create_child_work_item(
        scope, child.id, {"title": "Grandchild"}
    )
    outsider = manager.create_work_item({"title": "Other work"})
    assert {
        row.target.id for row in manager.query_project_work(scope, parent.id).items
    } == {
        parent.id,
        child.id,
        grandchild.id,
    }
    assert {
        row.target.id
        for row in manager.get_ancestor_context(scope, grandchild.id).items
    } == {
        child.id,
        parent.id,
    }
    assert [
        row.target.id
        for row in manager.get_descendant_context(scope, parent.id, max_depth=1).items
    ] == [child.id]
    collection = manager.create_collection({"name": "Planning"})
    nested = manager.create_collection(
        {"name": "Execution", "parent_collection_id": collection.id}
    )
    manager.add_collection_member(scope, collection.id, child.id)
    manager.add_collection_member(scope, nested.id, child.id)
    manager.add_collection_member(scope, nested.id, grandchild.id)
    assert manager.query_collection_work(scope, collection.id).total == 1
    assert {
        value.target.id
        for value in manager.query_collection_work(
            scope, collection.id, include_nested=True
        ).items
    } == {
        child.id,
        grandchild.id,
    }

    def connect(source: UUID, target: UUID) -> None:
        manager.create_relationship(
            {
                "kind": "relates_to",
                "source": {"kind": "work_item", "id": source},
                "target": {"kind": "work_item", "id": target},
            }
        )

    connect(parent.id, child.id)
    connect(child.id, grandchild.id)
    connect(grandchild.id, parent.id)
    connect(grandchild.id, outsider.id)
    root = ResourceRef(ResourceKind.WORK_ITEM, parent.id)
    paths = manager.traverse_relationships(
        scope,
        root,
        {
            "relationship_kinds": ["relates_to"],
            "direction": "both",
            "include_paths": True,
        },
    )
    assert len(paths.edges) == 4 and len(paths.nodes) == 3
    assert len({value.target for value in paths.paths}) == 3
    assert all(
        len(set(value.resources)) == len(value.resources) for value in paths.paths
    )
    assert export_relationship_traversal(paths)["root"]["id"] == str(parent.id)
    limited = manager.traverse_relationships(
        scope,
        root,
        {"relationship_kinds": ["relates_to"], "maximum_nodes": 1, "maximum_edges": 1},
    )
    assert limited.truncated and len(limited.edges) <= 1 and len(limited.nodes) <= 1
    manager.archive_work_item(scope, grandchild.id, grandchild.version)
    visible = manager.traverse_relationships(
        scope, root, {"relationship_kinds": ["relates_to"]}
    )
    assert [value.target.id for value in visible.nodes] == [child.id]
    assert all(
        grandchild.id not in (edge.source.id, edge.target.id) for edge in visible.edges
    )


def test_context_reuses_dependency_knowledge_and_outcomes(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item(
        {"title": "Implement", "description": "Current specification"}
    )
    waiting = manager.create_work_item({"title": "Prerequisite"})
    link = manager.create_relationship(
        {
            "kind": "depends_on",
            "source": {"kind": "work_item", "id": item.id},
            "target": {"kind": "work_item", "id": waiting.id},
        }
    )
    direct = manager.get_dependency_context(scope, item.id)
    assert direct.ready == manager.get_dependency_readiness(scope, item.id).ready
    assert [value.relationship.id for value in direct.prerequisites] == [link.id]
    assert item.id in {
        value.target.id for value in manager.query_blocked_work(scope).items
    }
    assert waiting.id in {
        value.target.id for value in manager.query_ready_work(scope).items
    }
    assert manager.query_prerequisites(scope, item.id).nodes[0].target.id == waiting.id
    assert manager.query_dependents(scope, waiting.id).nodes[0].target.id == item.id
    found = manager.create_knowledge_record(
        {
            "kind": "finding",
            "title": "Observed behavior",
            "scope": {"kind": "work_item", "resource_id": item.id},
            "details": {"observation": "A repeatable behavior"},
        }
    )
    assert (
        manager.query_applicable_knowledge(scope, item.id).items
        == manager.list_applicable_knowledge(scope, item.id).items
    )
    criterion = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Verify outputs"}, 1
    )
    assessed = manager.assess_acceptance_criterion(
        {
            "work_item_id": item.id,
            "definition_revision": 2,
            "criterion_id": criterion.id,
            "criterion_revision": 1,
            "result": "unsatisfied",
            "rationale": "Outputs differ",
            "expected_assessment_id": None,
        }
    )
    manager.accept_work_outcome_with_exception(
        scope,
        item.id,
        {
            "definition_revision": 2,
            "expected_acceptance_id": None,
            "reason": "Preview only",
        },
    )
    history = manager.get_workspace_history_summary(scope)
    before = manager.get_work_item(scope, item.id)
    result = manager.build_context(
        scope,
        {
            "subject": {"kind": "work_item", "id": item.id},
            "profile": "review",
            "include": ["findings", "knowledge", "dependencies", "blockers"],
            "exclude": ["results"],
        },
    )
    assert result.definition_revision == 2 and result.resource_version == before.version
    assert {note.code for note in result.diagnostics if note.critical} >= {
        "work_blocked",
        "required_criteria_failed",
        "acceptance_exception",
    }
    assert result.sections[Section.RESULTS].state is ContextSectionState.OMITTED
    assert result.sections[Section.EVIDENCE].state is ContextSectionState.COMPLETE
    assert not result.sections[Section.EVIDENCE].data
    assert result.sections[Section.KNOWLEDGE].data[0]["included_in"] == "findings"
    output = export_context_package(result)
    assert str(found.id) in str(output["sections"]["findings"]["data"])
    assert str(assessed.id) in str(output["sections"]["assessments"]["data"])
    assert (
        result.sections[Section.OUTCOMES].data[0]["definition_baseline_id"] is not None
    )
    assert len(serialize_context_package(result)) == result.manifest.serialized_bytes
    assert manager.get_workspace_history_summary(scope) == history
    assert manager.get_work_item(scope, item.id) == before
    assert {profile.name for profile in manager.list_context_profiles()} == {
        "minimal",
        "planning",
        "implementation",
        "review",
        "handover",
        "historical",
    }
    assert manager.get_context_profile("implementation").version == 1
    manager.update_work_item(
        scope, item.id, {"description": "Revised definition"}, before.version
    )
    assert item.id in {
        row.target.id for row in manager.query_stale_outcomes(scope).items
    }


def test_context_limits_continuation_and_anchor(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Original", "description": "界" * 3000})
    ref = ResourceRef(ResourceKind.WORK_ITEM, item.id)
    for name in ("First", "Second", "Third"):
        manager.create_child_work_item(scope, item.id, {"title": name})
        manager.create_work_blocker(scope, item.id, {"title": name})
    updated = manager.update_work_item(
        scope, item.id, {"title": "Edited"}, item.version
    )
    full = manager.get_work_context(
        scope,
        item.id,
        {
            "profile": "planning",
            "budget": {"section_limits": {"descendants": 1}},
        },
    )
    assert full.sections[Section.DESCENDANTS].state is ContextSectionState.PARTIAL
    assert full.sections[Section.DESCENDANTS].continuation == 1
    page = manager.get_work_context(
        scope,
        item.id,
        {
            "profile": "planning",
            "section_offsets": {"descendants": 1},
        },
    )
    first, rest = (
        full.sections[Section.DESCENDANTS].data,
        page.sections[Section.DESCENDANTS].data,
    )
    assert len(rest) == 2 and all(first[0]["id"] != entry["id"] for entry in rest)
    bounded = manager.get_work_context(
        scope,
        item.id,
        {
            "profile": "planning",
            "budget": {
                "maximum_resources": 1,
                "maximum_relationships": 0,
                "maximum_serialized_bytes": 4800,
            },
        },
    )
    assert (
        0
        < len(serialize_context_package(bounded))
        == bounded.manifest.serialized_bytes
        <= 4800
    )
    assert (
        bounded.manifest.resource_count == 1
        and bounded.manifest.relationship_count == 0
    )
    assert bounded.manifest.truncated
    assert "serialized_byte_limit" in bounded.manifest.truncation_reasons
    assert any(
        note.code == "work_blocked" and note.critical for note in bounded.diagnostics
    )
    historical = manager.get_work_context(
        scope,
        item.id,
        {"profile": "historical", "historical_anchor": {"resource_version": 1}},
    )
    assert historical.resource_version == 1 and historical.definition_revision == 1
    assert historical.manifest.history_coverage_complete
    state = manager.query_historical_context(scope, ref, {"resource_version": 1})
    assert (
        state.state is not None and state.state.revision.snapshot["title"] == "Original"
    )
    assert not state.later_related
    late = manager.record_work_result(
        {
            "work_item_id": item.id,
            "definition_revision": updated.definition_revision,
            "summary": "Result recorded after the anchor",
        }
    )
    anchored = manager.query_historical_context(
        scope,
        ref,
        {"resource_version": 1},
        include_later=True,
    )
    assert all(
        relation.link.target.id != late.id for relation in anchored.known_related
    )
    assert any(
        relation.link.target.id == late.id for relation in anchored.later_related
    )
    assert anchored.state == state.state
    changed = manager.query_changed_resources(
        scope,
        {"grammar_version": 1, "family": "work_item"},
        since=item.created_at,
    )
    assert updated.id in {row.target.id for row in changed.items}
    for options, code in [
        ({"profile": "historical"}, ErrorCode.UNSUPPORTED_HISTORICAL_QUERY),
        (
            {"include": ["history"], "exclude": ["history"]},
            ErrorCode.INVALID_CONTEXT_SECTION,
        ),
        ({"profile": "bad-profile"}, ErrorCode.INVALID_CONTEXT_PROFILE),
        ({"expansion": {"descendant_depth": 99}}, ErrorCode.INVALID_CONTEXT_EXPANSION),
        ({"budget": {"maximum_resources": 101}}, ErrorCode.INVALID_CONTEXT_BUDGET),
        (
            {"budget": {"maximum_serialized_bytes": 3}},
            ErrorCode.CONTEXT_BUDGET_EXCEEDED,
        ),
    ]:
        with pytest.raises(WorkManagerError) as failure:
            manager.get_resource_context(scope, ref, cast(ContextOptions, options))
        assert failure.value.code is code


def test_context_and_query_hold_one_sqlite_snapshot_during_committed_write(
    manager: WorkManager,
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Before"})
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
    original_record = DiscoveryView.record
    original_plan = SectionAssembler.plan
    task: Future[None] | None = None
    phase = "query"

    def write() -> None:
        with open_work_manager(database) as worker:
            current = worker.get_work_item(scope, item.id)
            worker.update_work_item(
                scope, item.id, {"title": "After " + phase}, current.version
            )
            if phase == "context":
                worker.create_work_blocker(scope, item.id, {"title": "Late blocker"})

    def commit_change() -> None:
        nonlocal task
        if task is None:
            task = executor.submit(write)
            task.result(timeout=10)

    def read_record(
        view: DiscoveryView, ref: ResourceRef, family: ResourceFamily
    ) -> DiscoveryRecord | None:
        commit_change()
        return original_record(view, ref, family)

    def plan(
        assembler: SectionAssembler, section: Section, limit: int, offset: int
    ) -> SectionPlan:
        commit_change()
        return original_plan(assembler, section, limit, offset)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with monkeypatch.context() as query_patch:
            query_patch.setattr(DiscoveryView, "record", read_record)
            query = manager.query_resources(
                scope, {"grammar_version": 1, "family": "work_item"}
            )
        assert query.items[0].document["title"] == "Before"
        assert manager.get_work_item(scope, item.id).title.value == "After query"
        task, phase = None, "context"
        monkeypatch.setattr(SectionAssembler, "plan", plan)
        result = manager.get_work_context(scope, item.id, {"profile": "implementation"})
    assert result.sections[Section.DEFINITION].data[0]["title"] == "After query"
    assert not result.sections[Section.BLOCKERS].data
    assert all(note.code != "work_blocked" for note in result.diagnostics)
    assert manager.get_work_item(scope, item.id).title.value == "After context"
    assert not manager.get_dependency_context(scope, item.id).ready


def test_archived_governing_decision_and_bounded_project_scope(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project = manager.create_work_item({"title": "Delivery"})
    child = manager.create_child_work_item(scope, project.id, {"title": "Plan"})
    grandchild = manager.create_child_work_item(scope, child.id, {"title": "Implement"})
    draft = manager.create_decision(
        {
            "title": "Storage",
            "scope": {"kind": "work_item", "resource_id": project.id},
            "details": {
                "decision": "Use SQL",
                "rationale": "Keep relational constraints",
            },
        }
    )
    accepted = manager.accept_decision(scope, draft.id, draft.version)
    governing = manager.archive_knowledge_record(scope, accepted.id, accepted.version)
    relevant = manager.query_applicable_decisions(scope, child.id, accepted_only=True)
    assert relevant.items[0].record.id == governing.id
    assert relevant.items[0].scope_distance == 1
    assert manager.search_knowledge_records(scope, "relational").total == 0
    descendant = manager.create_knowledge_record(
        {
            "kind": "finding",
            "title": "Descendant finding",
            "scope": {"kind": "work_item", "resource_id": grandchild.id},
            "details": {"observation": "Observed below the first level"},
        }
    )
    limited = manager.get_project_context(
        scope,
        project.id,
        {"expansion": {"descendant_depth": 1}},
    )
    complete = manager.get_project_context(
        scope,
        project.id,
        {"expansion": {"descendant_depth": 2}},
    )
    assert all(
        str(descendant.id) not in str(entry)
        for entry in limited.sections[Section.FINDINGS].data
    )
    assert any(
        str(descendant.id) in str(entry)
        for entry in complete.sections[Section.FINDINGS].data
    )


def test_dependency_continuation_counts_only_visible_edges(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    root = manager.create_work_item({"title": "Dependent work"})
    visible: set[str] = set()
    for index in range(5):
        prereq = manager.create_work_item({"title": f"Prerequisite {index}"})
        manager.create_relationship(
            {
                "kind": "depends_on",
                "source": {"kind": "work_item", "id": root.id},
                "target": {"kind": "work_item", "id": prereq.id},
            }
        )
        if index % 2:
            manager.archive_work_item(scope, prereq.id, prereq.version)
        else:
            visible.add(str(prereq.id))
    options: ContextOptions = {
        "profile": "minimal",
        "include": ["dependencies"],
        "expansion": {"dependency_depth": 1},
        "budget": {"section_limits": {"dependencies": 2}},
    }
    first = manager.get_work_context(scope, root.id, options).sections[
        Section.DEPENDENCIES
    ]
    assert first.continuation == 2 and first.data[0] == {"ready": False}
    next_page = manager.get_work_context(
        scope,
        root.id,
        {**options, "section_offsets": {"dependencies": 2}},
    ).sections[Section.DEPENDENCIES]
    assert len(next_page.data) == 2 and next_page.continuation is None
    for target in visible:
        assert (
            sum(target in str(entry) for entry in (*first.data, *next_page.data)) == 1
        )
    count = manager.query_resources(
        scope,
        {
            "grammar_version": 1,
            "family": "work_item",
            "where": {
                "field": "unsatisfied_prerequisite_count",
                "op": "eq",
                "value": 3,
            },
        },
    )
    assert [value.target.id for value in count.items] == [root.id]


@given(
    st.lists(st.text(alphabet="ab界", min_size=1, max_size=600), max_size=12),
    st.integers(min_value=4300, max_value=7900),
    st.integers(min_value=1, max_value=6),
)
def test_context_encoding_is_bounded_and_deterministic(
    titles: list[str],
    maximum_bytes: int,
    maximum_resources: int,
) -> None:
    root = ResourceRef(ResourceKind.WORK_ITEM, UUID(int=1))
    package = ContextPackage(
        root,
        1,
        1,
        None,
        "minimal",
        1,
        QueryReadCut("fixed", datetime(2030, 1, 1, tzinfo=UTC)),
        {},
        (),
        ContextManifest((), (), 1, 0, 0, False, (), None, True, None),
    )
    # Repeated identities exercise both budget accounting and deduplication.
    records = tuple(
        ContextEntry(
            {"title": title},
            ResourceRef(ResourceKind.WORK_ITEM, UUID(int=2 + index // 2)),
        )
        for index, title in enumerate(titles)
    )
    plans = {Section.CHILDREN: SectionPlan(records, max(len(records), 1), 0)}
    options: ContextBudgetInput = {
        "maximum_resources": maximum_resources,
        "maximum_serialized_bytes": maximum_bytes,
    }
    result = fit_context(
        package,
        plans,
        options,
        (),
        critical_more=False,
        critical_unavailable=False,
        critical_offset=0,
    )
    assert (
        len(serialize_context_package(result))
        == result.manifest.serialized_bytes
        <= maximum_bytes
    )
    assert result.manifest.resource_count <= maximum_resources
    assert result.manifest.truncated == (
        len(result.sections[Section.CHILDREN].data) < len(records)
    )
    assert result == fit_context(
        package,
        plans,
        options,
        (),
        critical_more=False,
        critical_unavailable=False,
        critical_offset=0,
    )
