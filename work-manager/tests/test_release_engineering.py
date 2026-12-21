"""Exercise release engineering scenarios across the embedded application."""

from work_manager import WorkManager
from work_manager.application.discovery.context_models import Section
from work_manager.core.outcomes import AcceptanceState, VerificationStatus
from work_manager.core.work import Disposition, Origin


def test_engineering_plan_and_changed_requirement(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project_type = manager.resolve_work_type_by_key(scope, "project")
    project = manager.create_work_item(
        {"title": "Delivery", "type_id": project_type.id}
    )
    prepare = manager.create_child_work_item(scope, project.id, {"title": "Prepare"})
    implement = manager.create_child_work_item(
        scope, project.id, {"title": "Implement"}
    )
    manager.add_dependency(scope, implement.id, prepare.id)
    assert not manager.get_dependency_readiness(scope, implement.id).ready
    manager.complete_work_item(scope, prepare.id, prepare.version)
    assert manager.get_dependency_readiness(scope, implement.id).ready
    actor = manager.create_actor(
        {"key": "engineer", "name": "Engineer", "kind": "human"}
    )
    manager.create_assignment(
        {"actor_id": actor.id, "work_item_id": implement.id, "role": "assignee"}
    )
    assigned = manager.list_actor_assigned_work(scope, actor.id)
    assert [work.id for work in assigned.items] == [implement.id]
    implement = manager.set_expected_outcome(
        scope, implement.id, "Preserve history", implement.version
    )
    criterion = manager.create_acceptance_criterion(
        scope, implement.id, {"title": "History is readable"}, implement.version
    )
    implement = manager.get_work_item(scope, implement.id)
    selected = manager.select_work_item(scope, implement.id, implement.version)
    assert selected.started_at is None
    context = manager.get_work_context(
        scope, selected.id, {"profile": "implementation"}
    )
    definition = context.sections[Section.DEFINITION].data[0]
    assert definition["expected_outcome"] == "Preserve history"
    started = manager.start_work_item(scope, selected.id, selected.version)
    first_revision = started.definition_revision
    result = manager.record_work_result(
        {
            "work_item_id": started.id,
            "definition_revision": first_revision,
            "summary": "History retained",
        }
    )
    evidence = manager.register_evidence(
        {
            "work_item_id": started.id,
            "definition_revision": first_revision,
            "kind": "test_result",
            "title": "History check",
            "summary": "History was readable",
            "criterion_ids": [criterion.id],
        }
    )
    manager.assess_acceptance_criterion(
        {
            "work_item_id": started.id,
            "definition_revision": first_revision,
            "criterion_id": criterion.id,
            "criterion_revision": criterion.criterion_revision,
            "result": "satisfied",
            "rationale": "Reviewed history",
            "evidence_ids": [evidence.id],
            "expected_assessment_id": None,
        }
    )
    assessment = manager.assess_work_outcome(
        {
            "work_item_id": started.id,
            "definition_revision": first_revision,
            "result": "achieved",
            "rationale": "History was readable",
            "work_result_id": result.id,
            "expected_assessment_id": None,
        }
    )
    completed = manager.complete_work_item(scope, started.id, started.version)
    accepted = manager.accept_work_outcome(
        scope,
        completed.id,
        {
            "definition_revision": first_revision,
            "expected_acceptance_id": None,
            "outcome_assessment_id": assessment.id,
        },
    )
    current = manager.get_current_outcome_acceptance(scope, completed.id)
    assert current.state is AcceptanceState.ACCEPTED
    assert current.record == accepted
    reopened = manager.reopen_work_item(
        scope, completed.id, completed.version, reason="Clarify the output"
    )
    revised = manager.set_expected_outcome(
        scope, reopened.id, "Preserve history and expose it", reopened.version
    )
    assert (
        manager.get_work_verification_status(scope, revised.id)
        is VerificationStatus.STALE
    )
    manager.reassociate_evidence(
        scope,
        evidence.id,
        {
            "definition_revision": revised.definition_revision,
            "criterion_ids": [criterion.id],
            "reason": "The history reading test still applies",
        },
        evidence.version,
    )
    reassessed = manager.assess_acceptance_criterion(
        {
            "work_item_id": revised.id,
            "definition_revision": revised.definition_revision,
            "criterion_id": criterion.id,
            "criterion_revision": criterion.criterion_revision,
            "result": "satisfied",
            "rationale": "Existing criterion still holds",
            "evidence_ids": [evidence.id],
            "expected_assessment_id": None,
        }
    )
    assert manager.list_outcome_acceptance_history(scope, revised.id).items == [
        accepted
    ]
    assert (
        manager.get_current_outcome_acceptance(scope, revised.id).state
        is AcceptanceState.STALE
    )
    assert manager.get_current_criterion_assessment(scope, criterion.id) == reassessed
    assert manager.check_history_integrity(scope).valid


def test_discovered_defect_is_deferred_while_implementation_continues(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    source = manager.create_work_item({"title": "Build a component"})
    active = manager.start_work_item(scope, source.id, source.version)
    defect = manager.capture_discovered_work(
        {
            "content": "Incorrect status on retry",
            "source_work_item_id": active.id,
            "type_key": "bug",
            "reason": "Observed during implementation",
        }
    )
    deferred = manager.defer_work_item(
        scope, defect.id, defect.version, reason="Finish the original work"
    )
    assert deferred.provenance.source_work_item_id == active.id
    assert deferred.provenance.origin is Origin.DISCOVERED
    assert manager.list_deferred_work(scope).items == [deferred]
    assert manager.get_work_item(scope, source.id) == active
    ready = manager.resume_deferred_work(scope, defect.id, deferred.version)
    refined = manager.update_work_item(
        scope,
        defect.id,
        {"description": "Compare the first and second retries"},
        ready.version,
    )
    selected = manager.select_work_item(scope, defect.id, refined.version)
    assert selected.disposition is Disposition.SELECTED
    assert selected.started_at is None and selected.status_id == defect.status_id
    assert selected.provenance == defect.provenance
    assert manager.list_selected_work(scope).items == [selected]


def test_decision_evolution_keeps_the_former_decision_in_history(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Storage implementation"})
    original = manager.create_adr(
        {
            "title": "Reuse shared process",
            "scope": {"kind": "work_item", "resource_id": work.id},
            "details": {
                "decision": "Run in one process",
                "rationale": "Simpler lifecycle",
            },
        }
    )
    accepted = manager.accept_decision(scope, original.id, original.version)
    assert [
        item.record.id for item in manager.list_current_decisions(scope, work.id).items
    ] == [accepted.id]
    finding = manager.record_finding(
        {
            "title": "Independent restart required",
            "scope": {"kind": "work_item", "resource_id": work.id},
            "details": {
                "observation": "The worker must survive service restarts",
                "confidence": "high",
            },
        }
    )
    replacement = manager.create_adr(
        {
            "title": "Independent worker",
            "scope": {"kind": "work_item", "resource_id": work.id},
            "details": {
                "decision": "Run the worker separately",
                "rationale": finding.title.value,
            },
        }
    )
    manager.supersede_decision(
        scope,
        accepted.id,
        replacement.id,
        accepted.version,
        replacement.version,
        reason="Independent worker restarts",
    )
    assert [
        item.record.id for item in manager.list_current_decisions(scope, work.id).items
    ] == [replacement.id]
    historic = manager.get_historical_decision_context(
        scope, accepted.id, {"resource_version": accepted.version}
    )
    assert historic.state is not None
    assert historic.state.revision.snapshot["title"] == original.title.value
    log = manager.export_decision_log(scope, selection="history").markdown
    assert original.title.value in log and replacement.title.value in log
