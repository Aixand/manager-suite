from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import connect
from typing import cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application.templates.models import (
    CreateWorkTemplate,
    TemplateInstantiationInput,
    TemplateNode,
)
from work_manager.application.templates.rules import definition_from_spec
from work_manager.core.outcomes import VerificationStatus
from work_manager.core.work import Disposition, Maturity


@contextmanager
def rejects(code: ErrorCode) -> Generator[None, None, None]:
    with pytest.raises(WorkManagerError) as failure:
        yield
    assert failure.value.code is code


def test_template_parameters_revisions_and_persistence(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    command: CreateWorkTemplate = {
        "name": "Release Review",
        "definition": {
            "title": "Review {{artifact}}",
            "description": "Pass count {{number}} at {{due}}",
            "expected_outcome": "Artifacts are reviewed",
            "criteria": [
                {"title": "Sign off {{artifact}}", "required_parameter": "required"}
            ],
            "bindings": {
                "priority": "urgency",
                "due_at": "due",
                "estimated_minutes": "number",
            },
        },
        "parameters": [
            {"key": "artifact", "type": "string", "required": True},
            {"key": "number", "type": "integer", "default": 15},
            {"key": "required", "type": "boolean", "default": False},
            {"key": "urgency", "type": "priority", "default": "high"},
            {"key": "due", "type": "datetime", "default": "2028-03-01T12:00:00+08:00"},
        ],
    }
    initial = manager.create_work_template(scope, command, idempotency_key="new")
    assert initial == manager.create_work_template(
        scope, command, idempotency_key="new"
    )
    with rejects(ErrorCode.TEMPLATE_KEY_CONFLICT):
        manager.create_work_template(
            scope, {**command, "name": "ＲＥＬＥＡＳＥ_review"}
        )
    assert manager.list_work_items(scope).total == 0
    with rejects(ErrorCode.TEMPLATE_PARAMETER_REQUIRED):
        manager.preview_template_instantiation(scope, initial.id)
    with rejects(ErrorCode.INVALID_TEMPLATE_PARAMETER):
        manager.instantiate_work_template(
            scope, initial.id, {"parameters": {"artifact": "Build", "number": "15"}}
        )
    with rejects(ErrorCode.UNKNOWN_TEMPLATE_PARAMETER):
        manager.instantiate_work_template(
            scope, initial.id, {"parameters": {"artifact": "Build", "secret": True}}
        )
    before = manager.get_workspace_history_summary(scope)
    preview = manager.preview_template_instantiation(
        scope,
        initial.id,
        {"parameters": {"artifact": "{{not_evaluated}}"}},
    )
    assert preview.nodes[0]["title"] == "Review {{not_evaluated}}"
    assert manager.get_workspace_history_summary(scope) == before
    offer: TemplateInstantiationInput = {"parameters": {"artifact": "Build"}}
    result = manager.instantiate_work_template(
        scope, initial.id, offer, idempotency_key="build"
    )
    assert result == manager.instantiate_work_template(
        scope, initial.id, offer, idempotency_key="build"
    )
    work = manager.get_work_item(scope, result.root_id)
    assert work.definition_revision == work.version == 1 and work.planning is not None
    assert work.planning.estimated_minutes == 15
    assert work.planning.due_at == datetime(2028, 3, 1, 4, tzinfo=UTC)
    assert work.planning.priority.value == "high"
    assert work.provenance.source_template_id == initial.id
    assert work.provenance.template_content_revision == 1
    baseline = manager.get_work_definition_baseline(scope, work.id)
    assert result.criterion_mapping["root"] == (baseline.criteria[0].criterion_id,)
    assert not baseline.criteria[0].required
    admin = manager.update_work_template(
        scope, initial.id, {"description": "For each release"}, initial.version
    )
    assert admin.content_revision == 1 and admin.version == 2
    changed = manager.update_work_template(
        scope,
        initial.id,
        {"definition": {"title": "Replacement {{artifact}}"}},
        admin.version,
    )
    assert changed.content_revision == 2
    assert (
        manager.update_work_template(scope, initial.id, {}, changed.version) == changed
    )
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.update_work_template(scope, initial.id, {"name": "Outdated"}, 1)
    pinned = manager.instantiate_work_template(
        scope,
        initial.id,
        {"template_content_revision": 1, "parameters": {"artifact": "Pinned"}},
    )
    assert manager.get_work_item(scope, pinned.root_id).title.value == "Review Pinned"
    outside = manager.create_workspace({"name": "Other"})
    with rejects(ErrorCode.TEMPLATE_NOT_FOUND):
        manager.get_work_template(outside.id, initial.id)
    inactive = manager.deactivate_work_template(scope, initial.id, changed.version)
    with rejects(ErrorCode.TEMPLATE_INACTIVE):
        manager.instantiate_work_template(scope, initial.id, offer)
    assert manager.list_work_templates(scope).total == 0
    assert manager.get_work_item(scope, work.id) == work
    assert (
        manager.get_template_context(scope, initial.id).recent_instantiations.total == 2
    )
    with open_work_manager(database) as reopened:
        assert (
            reopened.get_work_template(scope, initial.id, include_inactive=True)
            == inactive
        )
        assert [
            value.revision_number
            for value in reopened.list_template_revisions(scope, initial.id).items
        ] == [2, 1]
        assert reopened.reactivate_work_template(
            scope, initial.id, inactive.version
        ).active
        assert reopened.check_history_integrity(scope).valid


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (
            {
                "nodes": [
                    {"key": "a", "parent_key": "b", "title": "A"},
                    {"key": "b", "parent_key": "a", "title": "B"},
                ]
            },
            ErrorCode.TEMPLATE_HIERARCHY_CYCLE,
        ),
        (
            {
                "nodes": [
                    {"key": "a", "title": "A"},
                    {"key": "b", "parent_key": "a", "title": "B"},
                ],
                "relationships": [
                    {"source_key": "a", "target_key": "b", "kind": "depends_on"},
                    {"source_key": "b", "target_key": "a", "kind": "depends_on"},
                ],
            },
            ErrorCode.TEMPLATE_DEPENDENCY_CYCLE,
        ),
        (
            {"definition": {"title": "{{ arbitrary.expression }}"}},
            ErrorCode.INVALID_TEMPLATE_DEFINITION,
        ),
        (
            {
                "definition": {"title": "Title"},
                "parameters": [{"key": "value", "type": "boolean", "default": 1}],
            },
            ErrorCode.INVALID_TEMPLATE_PARAMETER,
        ),
        (
            {"nodes": [{"key": "same", "title": "A"}, {"key": "same", "title": "B"}]},
            ErrorCode.INVALID_TEMPLATE_DEFINITION,
        ),
        (
            {"definition": {"title": "{{missing}}"}},
            ErrorCode.UNKNOWN_TEMPLATE_PARAMETER,
        ),
        (
            {"nodes": [{"key": f"work-{i}", "title": "Work"} for i in range(101)]},
            ErrorCode.TEMPLATE_LIMIT_EXCEEDED,
        ),
    ],
)
def test_template_graph_and_parameter_validation(
    manager: WorkManager,
    change: dict[str, object],
    code: ErrorCode,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    with rejects(code):
        manager.create_work_template(
            scope, cast(CreateWorkTemplate, {"name": "Invalid", **change})
        )
    assert manager.list_work_templates(scope).total == 0


def test_duplicate_and_clone_remap_canonical_records(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    root = manager.create_work_item(
        {
            "title": "Build {{literal}}",
            "metadata": {
                "component": {"name": "core", "api_key": "fixture"},
                "ignored": 1,
            },
        }
    )
    root = manager.update_work_item(
        scope,
        root.id,
        {"intent": "Publish", "expected_outcome": "Usable release"},
        root.version,
    )
    criterion = manager.create_acceptance_criterion(
        scope, root.id, {"title": "Verify release"}, root.definition_revision
    )
    root = manager.get_work_item(scope, root.id)
    due = datetime(2028, 1, 1, tzinfo=UTC)
    root = manager.update_work_planning(
        scope,
        root.id,
        {"priority": "high", "estimated_minutes": 45, "due_at": due},
        root.version,
    )
    child_a = manager.create_child_work_item(scope, root.id, {"title": "Write"})
    child_b = manager.create_child_work_item(scope, root.id, {"title": "Verify"})
    external = manager.create_work_item({"title": "External prerequisite"})
    internal = manager.add_dependency(scope, child_b.id, child_a.id)
    outside = manager.add_dependency(scope, child_a.id, external.id)
    collection = manager.create_collection({"name": "Release"})
    member = manager.add_collection_member(scope, collection.id, child_a.id)
    person = manager.create_actor(
        {"name": "Reviewer", "key": "reviewer", "kind": "human"}
    )
    assignment = manager.create_assignment(
        {"work_item_id": child_b.id, "actor_id": person.id, "role": "reviewer"}
    )
    manager.create_work_blocker(scope, root.id, {"title": "Do not copy this blocker"})
    result = manager.record_work_result(
        {
            "work_item_id": root.id,
            "definition_revision": root.definition_revision,
            "summary": "Already built",
        }
    )
    evidence = manager.register_evidence(
        {
            "work_item_id": root.id,
            "definition_revision": root.definition_revision,
            "kind": "review",
            "title": "Release review",
            "summary": "Release verified",
            "criterion_ids": [criterion.id],
        }
    )
    manager.assess_acceptance_criterion(
        {
            "work_item_id": root.id,
            "definition_revision": root.definition_revision,
            "criterion_id": criterion.id,
            "criterion_revision": criterion.criterion_revision,
            "result": "satisfied",
            "rationale": "Reviewed",
            "evidence_ids": [evidence.id],
            "expected_assessment_id": None,
        }
    )
    manager.assess_work_outcome(
        {
            "work_item_id": root.id,
            "definition_revision": root.definition_revision,
            "result": "achieved",
            "rationale": "Reviewed",
            "work_result_id": result.id,
            "expected_assessment_id": None,
        }
    )
    assert (
        manager.get_work_verification_status(scope, root.id)
        is VerificationStatus.VERIFIED
    )
    duplicate = manager.duplicate_work_item(
        scope, root.id, {"title": "Independent copy", "metadata_keys": ["component"]}
    )
    work = manager.get_work_item(scope, duplicate.root_id)
    assert work.version == work.definition_revision == 1 and work.id != root.id
    assert work.intent == root.intent and work.expected_outcome == root.expected_outcome
    assert work.maturity is Maturity.CAPTURED and work.disposition is Disposition.INBOX
    assert work.provenance.source_work_item_id == root.id
    assert work.metadata == {"component": {"name": "core"}}
    assert (
        work.planning is not None
        and work.planning.estimated_minutes == 45
        and work.planning.due_at is None
    )
    assert manager.list_blockers(scope, work.id).total == 0
    assert manager.get_work_outcome_context(scope, work.id).current_result is None
    assert duplicate.resource_mapping[criterion.id] != criterion.id
    preview = manager.preview_work_subtree_clone(scope, root.id)
    assert "external_relationships_excluded" in preview.plan.omitted_relationships
    clone = manager.clone_work_subtree(
        scope,
        root.id,
        {
            "include_external_dependencies": True,
            "include_assignments": True,
            "include_collection_memberships": True,
            "include_planning_dates": True,
        },
    )
    copied_a, copied_b = (
        clone.source_mapping[child_a.id],
        clone.source_mapping[child_b.id],
    )
    remapped = manager.get_relationship(scope, clone.resource_mapping[internal.id])
    assert remapped.source.id == copied_b and remapped.target.id == copied_a
    out = manager.get_relationship(scope, clone.resource_mapping[outside.id])
    assert out.source.id == copied_a and out.target.id == external.id
    assert (
        manager.get_membership(scope, clone.resource_mapping[member.id]).work_item_id
        == copied_a
    )
    assert (
        manager.get_assignment(
            scope, clone.resource_mapping[assignment.id]
        ).work_item_id
        == copied_b
    )
    assert [
        value.title.value for value in manager.list_children(scope, clone.root_id).items
    ] == ["Write", "Verify"]
    assert manager.get_work_item(scope, root.id) == root
    extracted = manager.create_template_from_work(
        scope,
        root.id,
        {
            "name": "Reusable build",
            "selected_descendant_ids": [child_a.id, child_b.id],
            "include_internal_dependencies": True,
        },
    )
    assert extracted.source_work_item_id == root.id
    run = manager.instantiate_work_template(scope, extracted.id)
    assert manager.get_work_item(scope, run.root_id).title.value == "Build {{literal}}"
    assert len(run.work_item_ids) == 3 and len(run.relationship_ids) == 1
    other_run = manager.instantiate_work_template(scope, extracted.id)
    assert set(run.work_item_ids).isdisjoint(other_run.work_item_ids)
    for instance in (run, other_run):
        dependency = manager.get_relationship(scope, instance.relationship_ids[0])
        assert {dependency.source.id, dependency.target.id} < set(
            instance.work_item_ids
        )
        assert (
            manager.get_work_verification_status(scope, instance.root_id)
            is VerificationStatus.NOT_ASSESSED
        )
    prior_instances = [
        manager.get_work_item(scope, instance.root_id) for instance in (run, other_run)
    ]
    changed = manager.update_work_template(
        scope,
        extracted.id,
        {"definition": {"title": "Reusable release"}, "relationships": []},
        extracted.version,
    )
    assert changed.content_revision == extracted.content_revision + 1
    assert [
        manager.get_work_item(scope, instance.root_id) for instance in (run, other_run)
    ] == prior_instances
    assert manager.check_history_integrity(scope).valid


def test_graph_instantiation_and_clone_rollback(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    template = manager.create_work_template(
        scope,
        {
            "name": "Hierarchy",
            "nodes": [
                {"key": "root", "title": "Root"},
                {"key": "child", "parent_key": "root", "title": "Fail child"},
            ],
            "relationships": [
                {"source_key": "child", "target_key": "root", "kind": "depends_on"}
            ],
        },
    )
    populated = manager.instantiate_work_template(scope, template.id)
    with connect(database) as connection:
        connection.execute("""
            CREATE TRIGGER reject_copy_for_test BEFORE INSERT ON work_items
            WHEN NEW.title = 'Fail child'
            BEGIN SELECT RAISE(ABORT, 'reject fixture'); END
        """)
    work_before = manager.count_resources(
        scope, {"grammar_version": 1, "family": "work_item"}
    )
    history = manager.get_workspace_history_summary(scope)
    with pytest.raises(WorkManagerError):
        manager.instantiate_work_template(scope, template.id)
    with pytest.raises(WorkManagerError):
        manager.clone_work_subtree(scope, populated.root_id)
    assert manager.get_workspace_history_summary(scope) == history
    assert (
        manager.count_resources(scope, {"grammar_version": 1, "family": "work_item"})
        == work_before
    )
    assert manager.list_template_instantiations(scope, template.id).total == 1


@given(st.lists(st.integers(min_value=0, max_value=20), max_size=12))
def test_template_graph_preserves_hierarchy_and_dependency_precedence(
    parents: list[int],
) -> None:
    nodes: list[TemplateNode] = [{"key": "root", "title": "Root"}]
    for index, parent in enumerate(parents):
        key = nodes[parent % len(nodes)]["key"]
        nodes.append(
            {"key": f"node-{index}", "title": f"Work {index}", "parent_key": key}
        )
    definition = definition_from_spec(
        {
            "nodes": list(reversed(nodes)),
            "relationships": [
                {
                    "source_key": node["key"],
                    "target_key": node.get("parent_key") or "root",
                    "kind": "depends_on",
                }
                for node in nodes[1:]
            ],
        }
    )
    order = {node["key"]: index for index, node in enumerate(definition.nodes)}
    assert definition.root_key == "root"
    assert all(
        order[link["source_key"]] > order[link["target_key"]]
        for link in definition.relationships
    )
