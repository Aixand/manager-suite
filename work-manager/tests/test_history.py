from datetime import UTC, datetime, timedelta

import pytest

from work_manager import ErrorCode, WorkManager, WorkManagerError
from work_manager.application import (
    ChangeClass,
    ChangeOperation,
    HistoryRelation,
    RevisionKind,
    export_change_impact,
    export_historical_context,
    export_history_timeline,
    export_restoration_preview,
    export_revision,
    export_revision_comparison,
)
from work_manager.core.shared import ResourceKind, ResourceRef


def test_versioned_snapshots_diffs_and_timestamp_ties(
    manager: WorkManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    at = datetime.now(UTC) + timedelta(seconds=1)
    monkeypatch.setattr("work_manager.persistence.history_writes.utc_now", lambda: at)
    item = manager.create_work_item(
        {"title": "Initial", "metadata": {"nested": {"a/b~c": None}}},
        idempotency_key="history",
    )
    ref = ResourceRef(ResourceKind.WORK_ITEM, item.id)
    v1 = manager.get_resource_revision(scope, ref, 1)
    assert v1.snapshot_schema_version == 1 and v1.resource_version == 1
    assert v1.recorded_at == at and v1.recorded_by is not None
    assert export_revision(v1)["snapshot"]["title"] == "Initial"
    assert manager.get_revision(scope, v1.id) == v1
    same = manager.update_work_item(scope, item.id, {}, item.version)
    assert same == item
    changed = manager.update_work_item(
        scope,
        item.id,
        {"title": "Changed", "metadata": {"nested": {"new": None}}},
        item.version,
    )
    planned = manager.set_work_priority(scope, item.id, "high", changed.version)
    assert planned.version == 3 and planned.definition_revision == 2
    assert manager.get_resource_as_of(scope, ref, at).revision.resource_version == 3
    with pytest.raises(WorkManagerError) as early:
        manager.get_resource_as_of(
            scope, ref, item.created_at - timedelta(microseconds=1)
        )
    assert early.value.code is ErrorCode.HISTORICAL_STATE_UNAVAILABLE
    assert early.value.details is not None
    assert early.value.details["reason"] == "resource_not_yet_created"
    assert manager.get_resource_at_version(scope, ref, 1).revision == v1
    before = manager.get_previous_resource_revision(scope, ref, 3)
    assert before.resource_version == 2 and before.definition_revision == 2
    diff = manager.compare_resource_revisions(scope, v1.id, before.id)
    paths = {value.path: value for value in diff.changes}
    assert paths["/metadata/nested/a~1b~0c"].operation is ChangeOperation.REMOVE
    assert paths["/metadata/nested/new"].operation is ChangeOperation.ADD
    assert paths["/title"].classification is ChangeClass.DEFINITION
    assert "/version" not in paths
    encoded = export_revision_comparison(diff)
    changes = {value["path"]: value for value in encoded["changes"]}
    assert "new_value" not in changes["/metadata/nested/a~1b~0c"]
    assert "previous_value" in changes["/metadata/nested/a~1b~0c"]
    assert changes["/metadata/nested/a~1b~0c"].get("previous_value") is None
    assert "previous_value" not in changes["/metadata/nested/new"]
    assert "new_value" in changes["/metadata/nested/new"]
    assert changes["/metadata/nested/new"].get("new_value") is None
    assert not manager.compare_revision_with_current(
        scope, before.id, {"include_paths": ["/title"]}
    ).changes
    assert (
        manager.list_resource_activity(
            scope, ref, {"changed_path": "/metadata/nested/new"}
        ).total
        == 1
    )
    assert manager.get_history_coverage(scope, ref).complete
    assert manager.list_work_definition_revisions(scope, item.id).total == 2
    assert (
        manager.compare_work_definition_revisions(scope, item.id, 1, 2).changes[0].path
        == "/definition/title"
    )
    assert manager.check_history_integrity(scope).valid


def test_restore_reconciles_criteria_and_keeps_related_state(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Work"})
    first = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Original"}, 1
    )
    source = manager.get_resource_revision(
        scope,
        ResourceRef(ResourceKind.WORK_ITEM, item.id),
        2,
        RevisionKind.WORK_DEFINITION,
    )
    removed = manager.remove_acceptance_criterion(scope, first.id, first.version, 2)
    added = manager.create_acceptance_criterion(scope, item.id, {"title": "Later"}, 3)
    current = manager.update_work_item(
        scope, item.id, {"expected_outcome": "Later scope"}, 4
    )
    current = manager.set_work_priority(scope, item.id, "high", current.version)
    reviewed = manager.assess_work_outcome(
        {
            "work_item_id": item.id,
            "definition_revision": current.definition_revision,
            "result": "inconclusive",
            "rationale": "Awaiting validation",
            "expected_assessment_id": None,
        }
    )
    impact = manager.preview_definition_change(
        scope, item.id, {"expected_outcome": "A"}
    )
    assert any(value.target.id == reviewed.id for value in impact.directly_affected)
    assert export_change_impact(impact)["proposed_changes"]
    preview = manager.preview_revision_restoration(scope, source.id)
    assert (
        preview.current_version == current.version
        and preview.expected_version == current.version + 1
    )
    assert preview.definition_revision == current.definition_revision + 1
    assert any(ref.id == reviewed.id for ref in preview.stale_targets)
    assert export_restoration_preview(preview)["validation_errors"] == []
    assert manager.get_work_item(scope, item.id) == current
    with pytest.raises(WorkManagerError) as denied:
        manager.restore_work_definition_revision(
            scope,
            item.id,
            {
                "source_revision_id": source.id,
                "expected_version": current.version,
                "reason": " ",
            },
        )
    assert denied.value.code is ErrorCode.RESTORATION_REASON_REQUIRED
    restored = manager.restore_work_definition_revision(
        scope,
        item.id,
        {
            "source_revision_id": source.id,
            "expected_version": current.version,
            "reason": "Reinstate original criteria",
        },
    )
    after = manager.get_work_item(scope, item.id)
    assert after.version == current.version + 1
    assert after.definition_revision == current.definition_revision + 1
    assert after.planning == current.planning and after.status_id == current.status_id
    [returned] = manager.list_acceptance_criteria(scope, item.id).items
    assert (
        returned.id == first.id
        and returned.criterion_revision == removed.criterion_revision + 1
    )
    assert manager.get_acceptance_criterion(
        scope, added.id, include_removed=True
    ).removed_at
    assert restored.restored_from_revision_id == source.id
    [event] = manager.list_revision_restorations(
        scope, {"restoration_source_id": source.id}
    ).items
    assert {entry.target.id for entry in event.revisions} == {
        item.id,
        first.id,
        added.id,
    }
    assert manager.get_assessment_applicability(scope, reviewed.id).diagnostics
    with pytest.raises(WorkManagerError) as stale:
        manager.restore_work_definition_revision(
            scope,
            item.id,
            {
                "source_revision_id": source.id,
                "expected_version": current.version,
                "reason": "Stale request",
            },
        )
    assert stale.value.code is ErrorCode.VERSION_CONFLICT
    completed = manager.complete_work_item(scope, item.id, after.version)
    later = manager.get_resource_revision(
        scope,
        ResourceRef(ResourceKind.WORK_ITEM, item.id),
        current.definition_revision,
        RevisionKind.WORK_DEFINITION,
    )
    assert manager.preview_revision_restoration(scope, later.id).validation_errors == (
        ErrorCode.TERMINAL_WORK_ITEM,
    )
    with pytest.raises(WorkManagerError) as locked:
        manager.restore_work_definition_revision(
            scope,
            item.id,
            {
                "source_revision_id": later.id,
                "expected_version": completed.version,
                "reason": "Protected",
            },
        )
    assert locked.value.code is ErrorCode.TERMINAL_WORK_ITEM
    assert manager.list_revision_restorations(scope).total == 1


def test_knowledge_semantic_restore_and_accepted_snapshot_guard(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    note = manager.create_note({"title": "Note", "content": "Original"})
    changed = manager.update_knowledge_record(
        scope, note.id, {"content": "Updated"}, note.version
    )
    tagged = manager.update_knowledge_record(
        scope, note.id, {"metadata": {"tag": 1}}, changed.version
    )
    assert (
        tagged.content_revision == changed.content_revision
        and tagged.version == changed.version + 1
    )
    revisions = manager.list_knowledge_content_revisions(
        scope, note.id, {"direction": "asc"}
    )
    source = revisions.items[0]
    assert revisions.total == 2 and source.snapshot["content"] == "Original"
    assert manager.compare_knowledge_content_revisions(
        scope, note.id, 1, 2
    ).material_content_changed
    restored = manager.restore_knowledge_content_revision(
        scope,
        note.id,
        {
            "source_revision_id": source.id,
            "expected_version": tagged.version,
            "reason": "Restore the prose",
        },
    )
    assert restored.content_revision == 3 and restored.snapshot["metadata"] == {
        "tag": 1
    }
    assert restored.snapshot["content"] == "Original"
    decision = manager.create_decision(
        {
            "title": "Architecture",
            "details": {"decision": "One module", "rationale": "Keep it simple"},
        }
    )
    changed_decision = manager.update_knowledge_record(
        scope, decision.id, {"details": {"decision": "Two modules"}}, decision.version
    )
    accepted = manager.accept_decision(scope, decision.id, changed_decision.version)
    old = manager.get_resource_revision(
        scope,
        ResourceRef(ResourceKind.KNOWLEDGE_RECORD, decision.id),
        1,
        "knowledge_content",
    )
    assert manager.preview_revision_restoration(scope, old.id).validation_errors == (
        ErrorCode.ACCEPTED_DECISION_IMMUTABLE,
    )
    with pytest.raises(WorkManagerError) as error:
        manager.restore_knowledge_content_revision(
            scope,
            decision.id,
            {
                "source_revision_id": old.id,
                "expected_version": accepted.version,
                "reason": "Try reversal",
            },
        )
    assert error.value.code is ErrorCode.ACCEPTED_DECISION_IMMUTABLE
    semantic = manager.get_latest_resource_revision(
        scope,
        ResourceRef(ResourceKind.KNOWLEDGE_RECORD, decision.id),
        RevisionKind.DOMAIN_BASELINE,
    )
    assert semantic.content_revision == accepted.content_revision
    assert (
        manager.get_accepted_decision_snapshot(scope, decision.id).revision.snapshot
        == semantic.snapshot["content"]
    )


def test_context_provenance_and_project_timeline_use_recorded_relations(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project = manager.create_work_item({"title": "Project"})
    actor = manager.create_actor(
        {"key": "participant", "name": "Participant", "kind": "human"}
    )
    child = manager.create_child_work_item(scope, project.id, {"title": "Child"})
    initial = manager.get_latest_resource_revision(
        scope, ResourceRef(ResourceKind.WORK_ITEM, child.id)
    )
    note = manager.create_note(
        {
            "title": "Project decision memo",
            "scope": {"kind": "work_item", "resource_id": child.id},
        },
        {"actor_id": actor.id, "correlation_id": "review"},
    )
    finding = manager.create_work_item(
        {
            "title": "Discovered",
            "provenance": {
                "origin": "discovered",
                "source_work_item_id": child.id,
                "source_actor_id": actor.id,
            },
        },
        {"actor_id": actor.id, "correlation_id": "review"},
    )
    evidence = manager.register_evidence(
        {
            "work_item_id": child.id,
            "definition_revision": 1,
            "title": "Late inspection",
            "kind": "inspection",
            "summary": "Went back and checked",
            "observed_at": datetime(2020, 1, 1, tzinfo=UTC),
        }
    )
    early = manager.get_historical_work_context(
        scope, child.id, {"as_of": initial.recorded_at}
    )
    assert early.definition_baseline is not None
    assert early.definition_baseline.revision_number == 1
    assert not any(value.link.target.id == evidence.id for value in early.known_related)
    late = [
        value.record
        for value in early.later_related
        if value.link.target.id == evidence.id
    ]
    assert len(late) == 1 and late[0] is not None and late[0].recorded_at > early.as_of
    assert late[0].snapshot["observed_at"] == "2020-01-01T00:00:00Z"
    assert export_historical_context(early)["later_related"]
    provenance = manager.get_resource_provenance(
        scope, ResourceRef(ResourceKind.WORK_ITEM, finding.id)
    )
    assert {link.target.id for link in provenance.references} >= {child.id, actor.id}
    trace = manager.get_work_trace(scope, child.id)
    assert {entry.link.target.id for entry in trace.related} >= {
        note.id,
        evidence.id,
        finding.id,
    }
    assert len({entry.link.target for entry in trace.related}) == len(trace.related)
    original_tree = manager.get_project_timeline(scope, project.id)
    assert any(
        value.relation is HistoryRelation.RELATED_KNOWLEDGE
        and value.event.target.id == note.id
        for value in original_tree.entries.items
    )
    assert export_history_timeline(original_tree)["entries"]["total"] > 0
    moved = manager.move_work_item(scope, child.id, None, child.version)
    ref = ResourceRef(ResourceKind.WORK_ITEM, child.id)
    cutoff = manager.get_latest_resource_revision(scope, ref).recorded_at - timedelta(
        microseconds=1
    )
    assert child.id not in {
        value.event.target.id
        for value in manager.get_project_timeline(scope, project.id).entries.items
    }
    historical = manager.get_project_timeline(
        scope, project.id, options={"as_of": cutoff}
    )
    assert child.id in {value.event.target.id for value in historical.entries.items}
    info = manager.get_change_correlation_context(scope, "review")
    assert info.events.total == len(info.operation_ids) == 2
    assert (
        manager.list_workspace_activity(scope, {"source_actor_id": actor.id})
        .items[0]
        .target.id
        == finding.id
    )
    manager.deactivate_actor(scope, actor.id, actor.version, reason="Unavailable")
    assert any(
        event.actor_id == actor.id
        for event in manager.list_actor_activity(scope, actor.id).items
    )
    assert (
        manager.get_project_history_summary(
            scope, project.id, options={"as_of": cutoff}
        ).resource_count
        > 1
    )
    assert moved.parent_id is None


def test_change_impact_follows_explicit_dependencies_and_evaluation_links(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    provider = manager.create_work_item({"title": "Prerequisite"})
    delivered = manager.create_work_item({"title": "Dependent"})
    manager.add_dependency(scope, delivered.id, provider.id)
    manager.complete_work_item(scope, provider.id, provider.version)
    actor = manager.create_actor({"key": "owner", "name": "Owner", "kind": "human"})
    owner = manager.set_work_owner(scope, delivered.id, actor.id)
    responsibility = manager.get_change_impact(
        scope, ResourceRef(ResourceKind.ACTOR, actor.id), "actor_deactivation"
    )
    assert [entry.target.id for entry in responsibility.directly_affected] == [owner.id]
    dependencies = manager.get_change_impact(
        scope,
        ResourceRef(ResourceKind.WORK_ITEM, provider.id),
        "prerequisite_reopening",
    )
    assert [
        (entry.target.id, entry.reason) for entry in dependencies.directly_affected
    ] == [(delivered.id, "dependency_becomes_unsatisfied")]
    result = manager.record_work_result(
        {
            "work_item_id": delivered.id,
            "definition_revision": 1,
            "summary": "Reported implementation",
        }
    )
    evidence = manager.register_evidence(
        {
            "work_item_id": delivered.id,
            "definition_revision": 1,
            "kind": "test_result",
            "title": "Validation",
            "summary": "Checks passed",
            "work_result_id": result.id,
        }
    )
    outcome = manager.assess_work_outcome(
        {
            "work_item_id": delivered.id,
            "definition_revision": 1,
            "result": "achieved",
            "rationale": "Reviewed the result",
            "work_result_id": result.id,
            "evidence_ids": [evidence.id],
            "expected_assessment_id": None,
        }
    )
    accepted = manager.accept_work_outcome(
        scope, delivered.id, {"definition_revision": 1, "expected_acceptance_id": None}
    )
    invalidation = manager.get_change_impact(
        scope, ResourceRef(ResourceKind.EVIDENCE, evidence.id), "evidence_invalidation"
    )
    assert {entry.target.id for entry in invalidation.directly_affected} == {
        outcome.id,
        accepted.id,
    }
    supersession = manager.get_change_impact(
        scope, ResourceRef(ResourceKind.WORK_RESULT, result.id), "result_supersession"
    )
    assert {entry.target.id for entry in supersession.directly_affected} == {
        evidence.id,
        outcome.id,
        accepted.id,
    }
    replacement = manager.get_change_impact(
        scope,
        ResourceRef(ResourceKind.OUTCOME_ASSESSMENT, outcome.id),
        "assessment_replacement",
    )
    assert [entry.target.id for entry in replacement.directly_affected] == [accepted.id]
    assert manager.get_assessment_applicability(scope, outcome.id).applicable
    directly = manager.get_outcome_trace(
        scope, ResourceRef(ResourceKind.OUTCOME_ASSESSMENT, outcome.id)
    )
    assert directly.root.baseline is not None
    assert directly.root.baseline.definition_revision == 1
    historical = manager.get_historical_outcome_context(
        scope, ResourceRef(ResourceKind.OUTCOME_ACCEPTANCE, accepted.id)
    )
    assert historical.immutable_record is not None
    assert historical.immutable_record.snapshot["decision"] == "accepted"


def test_historical_context_bounds_baseline_criteria(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Several requirements"})
    for number in range(1, 4):
        manager.create_acceptance_criterion(
            scope, work.id, {"title": str(number)}, number
        )
    context = manager.get_historical_work_context(
        scope, work.id, {"definition_revision": 4, "limit": 1, "offset": 1}
    )
    assert context.truncated and context.baseline_criteria_total == 3
    assert context.definition_baseline is not None
    material = context.definition_baseline.snapshot["criteria"]
    assert isinstance(material, list) and len(material) == 1
    full = manager.get_revision(scope, context.definition_baseline.id).snapshot[
        "criteria"
    ]
    assert isinstance(full, list) and len(full) == 3
    assert material == full[1:2]
    assert export_historical_context(context)["baseline_criteria_total"] == 3
