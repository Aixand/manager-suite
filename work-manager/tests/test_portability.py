from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from threading import Event
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application.portability.codec import (
    content_digest,
    parse_package,
    serialize_package,
)
from work_manager.application.portability.validation import (
    ConfigurationMapping,
    ImportConfiguration,
)
from work_manager.core.events import DomainEvent
from work_manager.core.history import RevisionKind
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef
from work_manager.persistence.events import EventRepository
from work_manager.persistence.portability_catalog import PortabilityCatalogRepository


def test_export_validation_resources_profiles_and_corruption(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project = manager.create_work_item({"title": "Portable project"})
    child = manager.create_child_work_item(
        scope, project.id, {"title": "Portable child"}
    )
    hidden = manager.create_child_work_item(
        scope, project.id, {"title": "Archived child"}
    )
    manager.archive_work_item(scope, hidden.id, hidden.version)
    other = manager.create_workspace({"name": "Other"})
    foreign = manager.create_work_item({"title": "Outside", "workspace_id": other.id})
    manager.add_dependency(scope, child.id, project.id)

    package = manager.export_workspace(scope)
    wire = serialize_package(package)
    assert serialize_package(deepcopy(package)) == wire
    assert str(foreign.id).encode() not in wire
    assert manager.inspect_import_package(wire).manifest == package["manifest"]
    assert manager.validate_import_package(wire).valid
    with pytest.raises(WorkManagerError) as excessive_nesting:
        parse_package(wire, maximum_depth=3)
    assert excessive_nesting.value.code is ErrorCode.PACKAGE_LIMIT_EXCEEDED
    assert package["manifest"]["resource_counts"]["work_items"] == 3

    subtree = manager.export_project(scope, project.id, {"include": ["dependencies"]})
    assert {entry["id"] for entry in subtree["resources"]["work_items"]} == {
        str(project.id),
        str(child.id),
    }
    assert str(hidden.id).encode() not in serialize_package(subtree)
    assert len(subtree["resources"].get("relationships", [])) == 1
    assert manager.validate_import_package(subtree).valid

    result = manager.export_selected_resources(
        scope,
        query={
            "grammar_version": 1,
            "family": "work_item",
            "where": {"field": "title", "op": "eq", "value": "Portable child"},
        },
    )
    assert result["manifest"]["scope"]["roots"] == [
        {"kind": "work_item", "id": str(child.id)}
    ]
    assert {record["id"] for record in result["resources"]["work_items"]} == {
        str(project.id),
        str(child.id),
    }
    assert manager.validate_import_package(result).valid

    collection = manager.create_collection({"name": "Selection"})
    manager.add_collection_member(scope, collection.id, child.id)
    selected_collection = manager.export_collection(scope, collection.id)
    assert len(selected_collection["resources"].get("memberships", [])) == 1
    assert manager.validate_import_package(selected_collection).valid

    broken = deepcopy(package)
    broken["resources"]["work_items"][0]["title"] = "Altered"
    assert (
        manager.validate_import_package(broken).errors[0].code
        is ErrorCode.PACKAGE_INTEGRITY_ERROR
    )
    unsupported = wire.replace(
        b'"format_version":"1.0.0"', b'"format_version":"2.0.0"', 1
    )
    assert (
        manager.validate_import_package(unsupported).errors[0].code
        is ErrorCode.UNSUPPORTED_PORTABILITY_VERSION
    )
    with pytest.raises(WorkManagerError) as limited:
        manager.export_workspace(scope, {"max_resources": 1})
    assert limited.value.code is ErrorCode.EXPORT_LIMIT_EXCEEDED


def test_import_preview_is_read_only_and_detects_bad_graph(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Definition"})
    content = manager.export_work_item(scope, item.id, {"profile": "definition"})
    count = manager.list_activity(scope).total
    plan = manager.preview_import(
        content,
        {
            "mode": "remap_identity",
            "target_workspace_id": None,
            "conflict_policy": "reject",
            "configuration_mappings": [],
        },
    )
    assert plan.executable and plan.target_workspace_id != scope
    assert any(
        mapping.family == "work_items"
        and mapping.source_identity != mapping.target_identity
        for mapping in plan.identity_mapping
    )
    assert manager.list_activity(scope).total == count

    bad = deepcopy(content)
    bad["resources"]["work_items"][0]["parent_id"] = str(item.id)
    bad["manifest"]["integrity"]["digest"] = content_digest(bad)
    assert any(
        "cycle" in issue.message
        for issue in manager.validate_import_package(bad).errors
    )


def test_export_keeps_one_read_cut_during_wal_write(
    database: Path, manager: WorkManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Version one"})
    with connect(database) as sqlite:
        assert sqlite.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
    entered, updated = Event(), Event()
    catalog = PortabilityCatalogRepository.portability_catalog

    def paused(
        self: PortabilityCatalogRepository,
        workspace_id: UUID,
        families: frozenset[str],
        maximum: int,
    ) -> dict[str, list[JsonObject]]:
        entered.set()
        assert updated.wait(timeout=5)
        return catalog(self, workspace_id, families, maximum)

    monkeypatch.setattr(PortabilityCatalogRepository, "portability_catalog", paused)

    def mutate() -> None:
        assert entered.wait(timeout=5)
        with open_work_manager(database) as writer:
            writer.update_work_item(
                scope, work.id, {"title": "Version two"}, work.version
            )
        updated.set()

    with ThreadPoolExecutor() as pool:
        writer = pool.submit(mutate)
        package = manager.export_workspace(scope)
        writer.result()
    (original,) = package["resources"]["work_items"]
    assert original["version"] == 1 and original["title"] == "Version one"
    assert manager.get_work_item(scope, work.id).title.value == "Version two"


def test_faithful_import_preserves_immutable_records_and_suppresses_history_events(
    manager: WorkManager,
    tmp_path: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Original identity"})
    decision = manager.create_adr(
        {
            "title": "Persisted decision",
            "scope": {"kind": "work_item", "resource_id": work.id},
            "details": {
                "decision": "Keep the submitted files.",
                "rationale": "For the record.",
            },
        }
    )
    adopted = manager.accept_decision(scope, decision.id, decision.version)
    successor_draft = manager.create_adr(
        {
            "title": "Updated policy",
            "scope": {"kind": "work_item", "resource_id": work.id},
            "details": {
                "decision": "Archive the submitted files.",
                "rationale": "Keep stable references.",
            },
        }
    )
    successor = manager.supersede_decision(
        scope,
        adopted.id,
        successor_draft.id,
        adopted.version,
        successor_draft.version,
        reason="Adopt archive policy",
    )
    criterion = manager.create_acceptance_criterion(
        scope, work.id, {"title": "Keep content"}, work.version
    )
    evidence = manager.register_evidence(
        {
            "work_item_id": work.id,
            "definition_revision": 2,
            "kind": "test_result",
            "title": "Observed",
            "summary": "Recorded observation",
            "criterion_ids": [criterion.id],
        }
    )
    result_record = manager.record_work_result(
        {
            "work_item_id": work.id,
            "definition_revision": 2,
            "summary": "Retained content",
        }
    )
    assessment = manager.assess_acceptance_criterion(
        {
            "work_item_id": work.id,
            "definition_revision": 2,
            "criterion_id": criterion.id,
            "criterion_revision": criterion.criterion_revision,
            "result": "satisfied",
            "rationale": "Reviewed evidence",
            "expected_assessment_id": None,
            "evidence_ids": [evidence.id],
        }
    )
    outcome = manager.assess_work_outcome(
        {
            "work_item_id": work.id,
            "definition_revision": 2,
            "work_result_id": result_record.id,
            "result": "achieved",
            "rationale": "Confirmed result",
            "expected_assessment_id": None,
        }
    )
    acceptance = manager.accept_work_outcome(
        scope,
        work.id,
        {
            "definition_revision": 2,
            "outcome_assessment_id": outcome.id,
            "expected_acceptance_id": None,
        },
    )
    package = manager.export_workspace(scope)
    source_db = tmp_path / "independent.db"
    with open_work_manager(source_db) as target:
        target.initialize_storage()
        plan = target.prepare_import_plan(
            package,
            {
                "mode": "preserve_identity",
                "target_workspace_id": None,
                "conflict_policy": "reject",
                "configuration_mappings": [],
            },
        )
        assert plan.executable, plan.validation.errors
        result = target.execute_import(plan, idempotency_key="copy-original")
        assert target.execute_import(plan, idempotency_key="copy-original") == result
        assert target.get_import_result(scope, result.operation_id) == result
        assert target.get_work_item(scope, work.id) == manager.get_work_item(
            scope, work.id
        )
        assert target.get_work_definition_baseline(
            scope, work.id, 2
        ) == manager.get_work_definition_baseline(scope, work.id, 2)
        assert target.get_evidence(scope, evidence.id) == evidence
        assert target.get_criterion_assessment(scope, assessment.id) == assessment
        assert target.get_outcome_assessment(scope, outcome.id) == outcome
        assert (
            target.get_current_outcome_acceptance(scope, work.id).record == acceptance
        )
        assert target.get_accepted_decision_snapshot(
            scope, adopted.id
        ) == manager.get_accepted_decision_snapshot(scope, adopted.id)
        assert (
            target.get_current_decision(scope, adopted.id)
            == successor.replacement_decision
        )
        assert target.list_activity(scope) == manager.list_activity(scope)
        events = target.list_domain_events(scope).events
        assert [entry.event_type.value for entry in events] == [
            "portability.import_completed"
        ]
        assert events[0].operation_id == result.operation_id


def test_definition_import_remaps_references_and_starts_new_history(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project = manager.create_work_item({"title": "Definition project"})
    child = manager.create_child_work_item(
        scope,
        project.id,
        {
            "title": "Child",
            "metadata": {"original_text": str(project.id)},
        },
    )
    criterion = manager.create_acceptance_criterion(
        scope, child.id, {"title": "Works"}, child.version
    )
    manager.add_dependency(scope, child.id, project.id)
    package = manager.export_project(scope, project.id, {"profile": "definition"})
    plan = manager.prepare_import_plan(
        package,
        {
            "mode": "remap_identity",
            "target_workspace_id": None,
            "conflict_policy": "reject",
            "configuration_mappings": [],
        },
    )
    transferred = manager.execute_import(plan)
    assert transferred.workspace_id != scope
    targets = {
        value.source_identity: UUID(value.target_identity)
        for value in transferred.identity_mapping
        if value.family in {"work_items", "acceptance_criteria"}
    }
    copied = manager.get_work_item(transferred.workspace_id, targets[str(child.id)])
    assert copied.parent_id == targets[str(project.id)]
    assert copied.version == copied.definition_revision == 1
    assert copied.metadata == child.metadata
    assert copied.provenance.origin.value == "imported"
    baseline = manager.get_work_definition_baseline(transferred.workspace_id, copied.id)
    assert baseline.criteria[0].criterion_id == targets[str(criterion.id)]
    assert manager.check_history_integrity(transferred.workspace_id).valid
    assert manager.list_activity(transferred.workspace_id).total == 0
    assert (
        manager.list_domain_events(transferred.workspace_id).events[0].event_type.value
        == "portability.import_completed"
    )


def test_project_transfer_preserves_only_the_history_requested(
    manager: WorkManager, tmp_path: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project_type = manager.resolve_work_type_by_key(scope, "project")
    project = manager.create_work_item(
        {"title": "Portable", "type_id": project_type.id}
    )
    task = manager.create_child_work_item(scope, project.id, {"title": "Build"})
    guide = manager.create_document(
        {"title": "Guide", "scope": {"kind": "work_item", "resource_id": project.id}}
    )
    outcome = manager.record_work_result(
        {"work_item_id": task.id, "definition_revision": 1, "summary": "Built"}
    )
    full = manager.export_project(
        scope, project.id, {"profile": "full", "include": ["knowledge", "outcomes"]}
    )
    assert manager.validate_import_package(full).valid
    definitions = manager.export_project(scope, project.id, {"profile": "definition"})
    assert manager.validate_import_package(definitions).valid
    with open_work_manager(tmp_path / "project-import.sqlite") as target:
        target.initialize_storage()
        preserve: ImportConfiguration = {
            "mode": "preserve_identity",
            "target_workspace_id": None,
            "conflict_policy": "reject",
            "configuration_mappings": [],
        }
        report = target.execute_import(target.prepare_import_plan(full, preserve))
        assert report.workspace_id == scope
        assert target.get_work_item(scope, task.id) == task
        assert target.get_knowledge_record(scope, guide.id) == guide
        assert target.get_work_result(scope, outcome.id) == outcome
        ref = ResourceRef(ResourceKind.WORK_ITEM, task.id)
        assert target.get_resource_revision(
            scope, ref, 1
        ) == manager.get_resource_revision(scope, ref, 1)

        copied = target.execute_import(
            target.prepare_import_plan(
                definitions, {**preserve, "mode": "remap_identity"}
            )
        )
        assert copied.workspace_id != scope
        mapping = {
            entry.source_identity: UUID(entry.target_identity)
            for entry in copied.identity_mapping
            if entry.family == "work_items"
        }
        copied_task = target.get_work_item(copied.workspace_id, mapping[str(task.id)])
        assert copied_task.id != task.id
        assert copied_task.parent_id == mapping[str(project.id)]
        assert target.list_work_results(copied.workspace_id, copied_task.id).total == 0
        assert target.check_history_integrity(copied.workspace_id).valid


def test_current_state_recovers_pinned_template_revision(
    manager: WorkManager, tmp_path: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    template = manager.create_work_template(
        scope, {"name": "Review", "definition": {"title": "Original review"}}
    )
    schedule = manager.create_recurrence(
        scope,
        {
            "name": "Review schedule",
            "template_id": template.id,
            "schedule": {
                "frequency": "daily",
                "timezone": "UTC",
                "local_time": "09:00",
            },
            "starts_at": datetime.fromisoformat("2029-01-01T09:00:00Z"),
        },
    )
    changed = manager.update_work_template(
        scope, template.id, {"definition": {"title": "New review"}}, template.version
    )
    package = manager.export_workspace(scope, {"profile": "current_state"})
    with open_work_manager(tmp_path / "transferred.db") as target:
        target.initialize_storage()
        plan = target.prepare_import_plan(
            package,
            {
                "mode": "preserve_identity",
                "target_workspace_id": None,
                "conflict_policy": "reject",
                "configuration_mappings": [],
            },
        )
        assert plan.executable, plan.validation.errors
        assert target.execute_import(plan).workspace_id == scope
        assert target.get_work_template(scope, template.id) == changed
        assert target.get_recurrence(scope, schedule.id) == schedule
        ref = ResourceRef(ResourceKind.WORK_TEMPLATE, template.id)
        assert (
            target.get_resource_revision(
                scope, ref, 1, RevisionKind.DOMAIN_BASELINE
            ).snapshot
            == manager.get_resource_revision(
                scope, ref, 1, RevisionKind.DOMAIN_BASELINE
            ).snapshot
        )
        assert target.check_history_integrity(scope).valid


def test_current_resources_add_to_existing_workspace_with_explicit_configuration(
    manager: WorkManager,
    tmp_path: Path,
) -> None:
    original = manager.initialize_storage().defaults
    item = manager.create_work_item({"title": "Transfer"})
    package = manager.export_work_item(original.workspace_id, item.id)
    with open_work_manager(tmp_path / "compatible.db") as target:
        destination = target.initialize_storage().defaults
        statuses = {
            value.key: value.id
            for value in target.list_status_definitions(destination.workspace_id)
        }
        mapping: list[ConfigurationMapping] = [
            {
                "family": "actors",
                "source_id": original.system_actor_id,
                "target_id": destination.system_actor_id,
            },
            {
                "family": "work_types",
                "source_id": original.work_type_id,
                "target_id": destination.work_type_id,
            },
        ]
        mapping.extend(
            {
                "family": "statuses",
                "source_id": value.id,
                "target_id": statuses[value.key],
            }
            for value in manager.list_status_definitions(original.workspace_id)
        )
        options: ImportConfiguration = {
            "mode": "preserve_identity",
            "target_workspace_id": destination.workspace_id,
            "conflict_policy": "reuse_identical",
            "configuration_mappings": mapping,
        }
        plan = target.prepare_import_plan(package, options)
        assert plan.executable, plan.conflicts
        assert target.execute_import(plan).created_counts["work_items"] == 1
        assert target.get_work_item(destination.workspace_id, item.id).id == item.id
        retry = target.prepare_import_plan(package, options)
        assert retry.executable, retry.conflicts
        reused = target.execute_import(retry)
        assert reused.reused_counts["work_items"] == 1
        assert reused.created_counts.get("work_items", 0) == 0
        assert (
            target.get_work_definition_baseline(
                destination.workspace_id, item.id
            ).workspace_id
            == destination.workspace_id
        )


def test_import_rolls_back_resources_when_receipt_publication_fails(
    manager: WorkManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Rollback transfer"})
    package = manager.export_workspace(scope)
    with open_work_manager(tmp_path / "failed.db") as target:
        target.initialize_storage()
        plan = target.prepare_import_plan(
            package,
            {
                "mode": "preserve_identity",
                "target_workspace_id": None,
                "conflict_policy": "reject",
                "configuration_mappings": [],
            },
        )
        publish = EventRepository.add_domain_event

        def fail(
            self: EventRepository, event: DomainEvent, activity_id: UUID | None = None
        ) -> None:
            publish(self, event, activity_id)
            raise RuntimeError("receipt aborted")

        with monkeypatch.context() as injection:
            injection.setattr(EventRepository, "add_domain_event", fail)
            with pytest.raises(RuntimeError, match="receipt aborted"):
                target.execute_import(plan, idempotency_key="transfer")
        assert all(value.id != scope for value in target.list_workspaces().items)
        target.execute_import(plan, idempotency_key="transfer")
        assert target.get_work_item(scope, item.id) == item


def test_selective_full_transfer_preserves_original_batch_ordinals(
    manager: WorkManager,
    tmp_path: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first, selected = manager.bulk_capture(
        [{"content": "First"}, {"content": "Selected"}]
    ).items
    package = manager.export_work_item(scope, selected.id, {"profile": "full"})
    assert str(first.id).encode() not in serialize_package(package)
    activity = next(
        value
        for value in package["resources"].get("activity_events", [])
        if value["target"]["id"] == str(selected.id)
    )
    assert activity.get("operation_index") == 2
    operation = next(
        value
        for value in package["resources"].get("history_operations", [])
        if value["id"] == activity.get("operation_id")
    )
    assert operation.get("partial") is True
    with open_work_manager(tmp_path / "selected.db") as destination:
        destination.initialize_storage()
        plan = destination.prepare_import_plan(
            package,
            {
                "mode": "preserve_identity",
                "target_workspace_id": None,
                "conflict_policy": "reject",
                "configuration_mappings": [],
            },
        )
        destination.execute_import(plan)
        assert destination.check_history_integrity(scope).valid
        assert destination.get_work_item(scope, selected.id) == selected
        assert destination.list_work_items(scope).total == 1


@settings(max_examples=10, deadline=None)
@given(st.lists(st.uuids(), min_size=1, max_size=4, unique=True))
def test_closure_round_trip_and_remapping_for_a_generated_work_chain(
    values: list[UUID],
) -> None:
    with (
        TemporaryDirectory() as root,
        open_work_manager(Path(root) / "chain.db") as manager,
    ):
        scope = manager.initialize_storage().defaults.workspace_id
        parent = manager.create_work_item({"title": "Root"})
        chain = [parent]
        for identifier in values:
            parent = manager.create_child_work_item(
                scope,
                parent.id,
                {
                    "title": "Child",
                    "metadata": {"opaque_id": str(identifier)},
                },
            )
            chain.append(parent)
        package = manager.export_work_item(scope, parent.id, {"profile": "definition"})
        wire = serialize_package(package)
        assert parse_package(wire) == package
        assert {row["id"] for row in package["resources"]["work_items"]} == {
            str(work.id) for work in chain
        }
        plan = manager.prepare_import_plan(
            wire,
            {
                "mode": "remap_identity",
                "target_workspace_id": None,
                "conflict_policy": "reject",
                "configuration_mappings": [],
            },
        )
        applied = manager.execute_import(plan)
        mapping = {
            UUID(value.source_identity): UUID(value.target_identity)
            for value in applied.identity_mapping
            if value.family == "work_items"
        }
        assert set(mapping).isdisjoint(mapping.values())
        for source in chain:
            target = manager.get_work_item(applied.workspace_id, mapping[source.id])
            assert target.parent_id == (
                mapping[source.parent_id] if source.parent_id else None
            )
            assert target.metadata == source.metadata
