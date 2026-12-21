import csv
import io

import pytest

from work_manager import ErrorCode, WorkManager, WorkManagerError
from work_manager.core.shared import ResourceKind, ResourceRef


def test_markdown_handover_classification_and_release_membership(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    project = manager.create_work_item(
        {"title": "Project", "description": "Deploy the new service."}
    )
    issue = manager.create_child_work_item(scope, project.id, {"title": "Known issue"})
    ordinary = manager.create_child_work_item(
        scope, project.id, {"title": "Routine follow-up"}
    )
    hidden = manager.create_child_work_item(scope, project.id, {"title": "Hidden work"})
    manager.archive_work_item(scope, hidden.id, hidden.version)
    label = manager.create_label(scope, {"name": "Known issue"})
    manager.attach_label(scope, label.id, ResourceRef(ResourceKind.WORK_ITEM, issue.id))
    first = manager.render_project_handover(scope, project.id)
    assert manager.render_project_handover(scope, project.id).markdown == first.markdown
    assert first.read_cut is not None
    assert "Deploy the new service." in first.markdown
    assert "Known issue" in first.markdown and "Routine follow-up" in first.markdown
    assert "Hidden work" not in first.markdown and str(hidden.id) not in str(first.data)
    classified = manager.render_known_issues_report(scope, project.id, label.id)
    assert (
        "Known issue" in classified.markdown
        and "Routine follow-up" not in classified.markdown
    )
    release = manager.create_collection({"name": "Release 1", "kind": "release"})
    manager.add_collection_member(scope, release.id, ordinary.id)
    summary = manager.render_release_summary(scope, release.id)
    assert (
        "Routine follow-up" in summary.markdown
        and "Known issue" not in summary.markdown
    )
    with pytest.raises(WorkManagerError) as unavailable:
        manager.render_work_item_markdown(scope, hidden.id)
    assert unavailable.value.code is ErrorCode.RESOURCE_NOT_FOUND
    assert (
        "Hidden work"
        in manager.render_work_item_markdown(
            scope, hidden.id, visibility="historical"
        ).markdown
    )


def test_decision_document_uses_accepted_snapshot_and_traceability_preserves_baseline(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Work"})
    decision = manager.create_adr(
        {
            "title": "Store / records",
            "scope": {"kind": "work_item", "resource_id": work.id},
            "details": {
                "decision": "Use a relational database.",
                "rationale": "Preserve constraints.",
            },
        }
    )
    accepted = manager.accept_decision(scope, decision.id, decision.version)
    adr = manager.export_adr(scope, accepted.id, include_history=True)
    assert (
        "Preserve constraints." in adr.markdown
        and "Accepted content revision" in adr.markdown
    )
    assert "/" not in adr.filename and str(work.id) in adr.markdown
    assert (
        "Use a relational database."
        in manager.export_project_decisions(scope, work.id).markdown
    )

    criterion = manager.create_acceptance_criterion(
        scope, work.id, {"title": "=SUM(1+2)"}, work.version
    )
    evidence = manager.register_evidence(
        {
            "work_item_id": work.id,
            "definition_revision": 2,
            "kind": "test_result",
            "title": "Recorded result",
            "summary": "Observed during the test run.",
            "criterion_ids": [criterion.id],
        }
    )
    definition = manager.render_work_definition_markdown(
        scope, work.id, definition_revision=1
    )
    assert "Historical baseline `1`" in definition.markdown
    assert str(evidence.id) in manager.export_evidence_register(scope, work.id).markdown
    matrix = manager.export_traceability_matrix(scope, work.id)
    assert matrix.csv is not None and str(criterion.id) in matrix.markdown
    (row,) = csv.DictReader(io.StringIO(matrix.csv))
    assert row["criterion"] == "'=SUM(1+2)"
    assert row["definition_revision"] == "2"
    assert row["applicability"] == "unassessed"
    assert (
        "CRITERION_UNASSESSED"
        in manager.export_verification_report(scope, work.id).markdown
    )
