from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

from work_manager import ErrorCode, WorkManager, WorkManagerError, schema
from work_manager.application import (
    ApplicabilityReasonKind,
    AssumptionAssessment,
    AssumptionDetails,
    CreateDecision,
    CreateKnowledgeRecord,
    DecisionDetails,
    DecisionStatus,
    FindingDetails,
    KnowledgeKind,
    KnowledgePatch,
    QualitativeLevel,
    RiskDetails,
    RiskStatus,
    export_accepted_decision_snapshot,
    export_knowledge_context,
    export_knowledge_record,
    export_work_knowledge_context,
)
from work_manager.application.validation import ExternalReferenceInput
from work_manager.core.shared import ActivityType

AT = datetime(2027, 8, 5, 12, tzinfo=UTC)


@contextmanager
def rejects(code: ErrorCode) -> Generator[None, None, None]:
    with pytest.raises(WorkManagerError) as failure:
        yield
    assert failure.value.code is code


def test_records_and_embedded_markdown(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    original = "Original user request\n"
    body = (
        "# Setup\n\n```python\nraise RuntimeError('stored text')\n```\n"
        "\n| A | B |\n| - | - |\n"
    )
    work = manager.quick_capture({"content": original})
    changed = manager.update_work_item(
        scope,
        work.id,
        {"description": body, "intent": "Explain", "expected_outcome": "Read it"},
        work.version,
    )
    assert changed.definition_revision == work.definition_revision + 1
    assert manager.get_work_item(scope, work.id).description == body
    assert changed.provenance.original_content == original
    done = manager.complete_work_item(scope, work.id, changed.version)
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.update_work_item(
            scope, done.id, {"description": "Rewrite"}, done.version
        )
    assert manager.list_knowledge_records(scope).total == 0

    note = manager.create_note({"title": "Small note"})
    command = {
        "title": "Guide",
        "content": body,
        "scope": {"kind": "work_item", "resource_id": done.id},
    }
    document = manager.create_document(
        {
            "title": "Guide",
            "content": body,
            "scope": {"kind": "work_item", "resource_id": done.id},
        },
        idempotency_key="guide",
    )
    assert (
        manager.create_knowledge_record(
            cast(CreateKnowledgeRecord, {**command, "kind": "document"}),
            idempotency_key="guide",
        )
        == document
    )
    with rejects(ErrorCode.IDEMPOTENCY_CONFLICT):
        manager.create_document({"title": "Other"}, idempotency_key="guide")
    assert manager.get_document(scope, document.id).content == body
    assert manager.list_documents(scope, {"text": "runtimeerror"}).items == [document]
    assert document.created_by is not None
    assert manager.list_knowledge_records(
        scope, {"title": "Guide", "created_by": document.created_by}
    ).items == [document]
    assert manager.list_notes(scope).items == [note]
    assert manager.get_work_item(scope, work.id) == done

    before = manager.list_activity(scope).total
    assert (
        manager.update_document(scope, document.id, {"content": body}, document.version)
        == document
    )
    assert manager.list_activity(scope).total == before
    refined = manager.update_document(
        scope, document.id, {"summary": "Refined"}, document.version
    )
    assert (
        refined.id == document.id
        and refined.content == body
        and refined.content_revision == 2
    )
    annotated = manager.update_document(
        scope, refined.id, {"metadata": {"team": "Core"}}, refined.version
    )
    assert annotated.version == refined.version + 1
    assert annotated.content_revision == refined.content_revision
    with rejects(ErrorCode.VERSION_CONFLICT):
        manager.update_document(
            scope, annotated.id, {"content": "Stale"}, document.version
        )
    with rejects(ErrorCode.IMMUTABLE_FIELD):
        manager.update_knowledge_record(
            scope,
            annotated.id,
            cast(KnowledgePatch, {"kind": "risk"}),
            annotated.version,
        )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.create_knowledge_record(
            cast(CreateKnowledgeRecord, {"kind": "unknown", "title": "Unsupported"})
        )
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.create_knowledge_record(
            cast(CreateKnowledgeRecord, {"kind": "note", "title": " "})
        )
    with rejects(ErrorCode.INVALID_KNOWLEDGE_DETAILS):
        manager.update_knowledge_record(
            scope, note.id, {"details": {"statement": "Wrong"}}, note.version
        )

    archived = manager.archive_knowledge_record(scope, annotated.id, annotated.version)
    assert archived.content_revision == annotated.content_revision
    with rejects(ErrorCode.KNOWLEDGE_RECORD_NOT_FOUND):
        manager.get_document(scope, archived.id)
    assert manager.get_document(scope, archived.id, include_archived=True) == archived
    alive = manager.unarchive_knowledge_record(scope, archived.id, archived.version)
    deleted = manager.delete_knowledge_record(scope, alive.id, alive.version)
    assert manager.list_knowledge_records(scope, {"deletion_state": "only"}).items == [
        deleted
    ]
    restored = manager.restore_knowledge_record(scope, deleted.id, deleted.version)
    assert manager.get_document(scope, restored.id) == restored
    assert restored.content_revision == annotated.content_revision


def test_scopes_relationships_and_visible_work_context(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    lead = manager.create_work_item({"title": "Project"})
    child = manager.create_child_work_item(scope, lead.id, {"title": "Child"})
    unrelated = manager.create_work_item({"title": "Unrelated"})
    bucket = manager.create_collection({"name": "Outer"})
    iteration = manager.create_collection(
        {"name": "Iteration", "parent_collection_id": bucket.id}
    )
    manager.add_collection_member(scope, iteration.id, child.id)
    task_doc = manager.create_document(
        {
            "title": "Task doc",
            "scope": {"kind": "work_item", "resource_id": child.id},
        }
    )
    global_doc = manager.create_document({"title": "Global"})
    project_doc = manager.create_document(
        {
            "title": "Project how-to",
            "scope": {"kind": "work_item", "resource_id": lead.id},
        }
    )
    release_doc = manager.create_document(
        {
            "title": "Release doc",
            "scope": {"kind": "collection", "resource_id": iteration.id},
        }
    )
    outer_doc = manager.create_document(
        {
            "title": "Parent collection",
            "scope": {"kind": "collection", "resource_id": bucket.id},
        }
    )
    artifact: ExternalReferenceInput = {
        "uri": "file:///never-read/maybe.md",
        "kind": "file",
        "revision": "abc",
        "content_hash": "sha256:abc",
    }
    external = manager.create_note(
        {
            "title": "External",
            "scope": {"kind": "external_resource", "reference": artifact},
        }
    )
    child = manager.add_work_reference(scope, child.id, artifact, child.version)
    assert manager.list_knowledge_records(
        scope, {"scope_reference": artifact}
    ).items == [external]

    link = manager.create_relationship(
        {
            "kind": "documents",
            "source": {"kind": "knowledge_record", "id": task_doc.id},
            "target": {"kind": "work_item", "id": child.id},
        }
    )
    second = manager.create_relationship(
        {
            "kind": "relates_to",
            "source": {"kind": "work_item", "id": child.id},
            "target": {"kind": "knowledge_record", "id": task_doc.id},
        }
    )
    assert manager.get_knowledge_context(scope, task_doc.id).related_work.total == 1
    assert manager.list_knowledge_records(
        scope, {"related_work_item_id": child.id}
    ).items == [task_doc]
    paired = manager.create_relationship(
        {
            "kind": "relates_to",
            "source": {"kind": "knowledge_record", "id": task_doc.id},
            "target": {"kind": "knowledge_record", "id": project_doc.id},
        }
    )
    assert manager.list_knowledge_records(
        scope, {"related_knowledge_id": project_doc.id}
    ).items == [task_doc]
    assert manager.list_related_work(scope, child.id).total == 0
    assert manager.get_coordination_context(scope, child.id).relationships.total == 0
    assert (
        manager.list_work_items(scope, {"relationship_kind": "relates_to"}).total == 0
    )
    assert manager.get_dependency_readiness(scope, child.id).ready
    assert manager.get_work_item(scope, child.id) == child

    first = manager.list_applicable_knowledge(scope, child.id)
    assert {result.record.id for result in first.items} == {
        task_doc.id,
        global_doc.id,
        project_doc.id,
        release_doc.id,
    }
    [direct] = [result for result in first.items if result.record.id == task_doc.id]
    assert direct.directly_associated and direct.scope_distance == 0
    assert {reason.relationship_id for reason in direct.applicability_reasons} == {
        None,
        link.id,
        second.id,
    }
    parent = manager.get_knowledge_applicability(scope, child.id, project_doc.id)
    assert (
        parent is not None
        and parent.scope_distance == 1
        and not parent.directly_associated
    )
    assert (
        parent.applicability_reasons[0].kind is ApplicabilityReasonKind.ANCESTOR_SCOPE
    )
    enhanced = manager.list_applicable_knowledge(
        scope,
        child.id,
        {"include_nested_collections": True, "match_external_references": True},
    )
    assert {value.record.id for value in enhanced.items} == {
        task_doc.id,
        global_doc.id,
        project_doc.id,
        release_doc.id,
        outer_doc.id,
        external.id,
    }
    context = manager.get_work_knowledge_context(scope, child.id, {"limit": 1})
    assert context.truncated and context.documents.has_more
    assert export_work_knowledge_context(context)["documents"]["total"] == 4
    assert manager.get_project_knowledge_context(scope, lead.id).documents.total == 4
    assert manager.get_work_knowledge_context(scope, unrelated.id).documents.total == 1
    assert manager.get_knowledge_summary(scope).by_kind[KnowledgeKind.DOCUMENT] == 5

    removed = manager.remove_relationship(scope, link.id, link.version)
    assert manager.get_relationship(scope, link.id, include_removed=True) == removed
    assert manager.restore_relationship(scope, link.id, removed.version).id == link.id
    assert manager.get_relationship(scope, paired.id) == paired
    other = manager.create_workspace({"name": "Elsewhere"})
    remote = manager.create_work_item({"title": "Remote", "workspace_id": other.id})
    with rejects(ErrorCode.INVALID_KNOWLEDGE_SCOPE):
        manager.create_document(
            {
                "title": "Wrong scope",
                "scope": {"kind": "work_item", "resource_id": remote.id},
            }
        )
    with rejects(ErrorCode.INVALID_KNOWLEDGE_SCOPE):
        manager.change_knowledge_scope(
            scope,
            global_doc.id,
            {"kind": "workspace", "resource_id": other.id},
            global_doc.version,
        )
    with rejects(ErrorCode.KNOWLEDGE_RECORD_NOT_FOUND):
        manager.get_knowledge_context(other.id, task_doc.id)
    with rejects(ErrorCode.INVALID_KNOWLEDGE_RELATIONSHIP):
        manager.create_relationship(
            {
                "kind": "documents",
                "source": {"kind": "knowledge_record", "id": external.id},
                "target": {"kind": "work_item", "id": child.id},
            }
        )
    moved = manager.change_knowledge_scope(
        scope,
        global_doc.id,
        {"kind": "work_item", "resource_id": unrelated.id},
        global_doc.version,
    )
    assert (
        moved.id == global_doc.id
        and moved.content_revision == global_doc.content_revision + 1
    )


def test_accepted_decisions_are_immutable_and_superseded_explicitly(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    with rejects(ErrorCode.VALIDATION_ERROR):
        manager.create_adr(
            cast(CreateDecision, {"title": "Malformed", "details": None})
        )
    item = manager.create_work_item({"title": "Implementation"})
    operator = manager.create_actor(
        {"key": "reviewer", "name": "Reviewer", "kind": "human"}
    )
    reason_ref: ExternalReferenceInput = {
        "uri": "repo:decision",
        "kind": "commit",
        "revision": "abcdef",
    }
    draft = manager.create_adr(
        {
            "title": "Storage",
            "details": {
                "context": "Persistent data",
                "alternatives": [
                    {"title": "Flat files", "rationale": "Manual queries"}
                ],
            },
            "references": [reason_ref],
        }
    )
    assert manager.get_adr(scope, draft.id) == draft
    assert manager.list_adrs(scope).items == [draft]
    with rejects(ErrorCode.DECISION_CONTENT_REQUIRED):
        manager.accept_decision(scope, draft.id, draft.version)
    proposed = manager.update_decision_draft(
        scope,
        draft.id,
        {
            "details": {
                "decision": "Use SQL",
                "consequences": {"negative": ["Extra dependency"]},
            }
        },
        draft.version,
    )
    with rejects(ErrorCode.DECISION_RATIONALE_REQUIRED):
        manager.accept_decision(scope, proposed.id, proposed.version)
    with rejects(ErrorCode.DECISION_REASON_REQUIRED):
        manager.reject_decision(scope, proposed.id, proposed.version)
    rejected = manager.reject_decision(
        scope, proposed.id, proposed.version, reason="Review needed"
    )
    assert (
        isinstance(rejected.details, DecisionDetails)
        and rejected.details.rejection_reason == "Review needed"
    )
    with rejects(ErrorCode.INVALID_DECISION_TRANSITION):
        manager.accept_decision(scope, rejected.id, rejected.version)
    renewed = manager.reopen_decision_proposal(
        scope, rejected.id, rejected.version, reason="Review complete"
    )
    ready = manager.update_decision_draft(
        scope,
        renewed.id,
        {"details": {"rationale": "Relational constraints"}},
        renewed.version,
    )
    adopted = manager.accept_decision(
        scope, ready.id, ready.version, {"actor_id": operator.id}
    )
    snapshot = manager.get_accepted_decision_snapshot(scope, adopted.id)
    assert snapshot.accepted_by == operator.id
    assert (
        snapshot.revision.content_revision
        == ready.content_revision
        == adopted.content_revision
    )
    assert snapshot.revision.snapshot["references"] == [reason_ref]
    assert (
        manager.get_decision_revision(scope, adopted.id, 1).snapshot["title"]
        == "Storage"
    )
    assert manager.list_decision_revisions(scope, adopted.id).total == 3
    assert manager.get_decision_status(scope, adopted.id) is DecisionStatus.ACCEPTED
    rendered = manager.render_adr_markdown(scope, adopted.id)
    assert rendered == manager.render_adr_markdown(scope, adopted.id)
    assert all(
        text in rendered
        for text in (
            "Accepted",
            "Flat files",
            "Extra dependency",
            "Relational constraints",
        )
    )
    assert "Positive consequences" not in rendered

    with rejects(ErrorCode.ACCEPTED_DECISION_IMMUTABLE):
        manager.update_knowledge_record(
            scope, adopted.id, {"details": {"rationale": "Rewritten"}}, adopted.version
        )
    with rejects(ErrorCode.ACCEPTED_DECISION_IMMUTABLE):
        manager.remove_knowledge_reference(
            scope, adopted.id, reason_ref, adopted.version
        )
    with rejects(ErrorCode.KNOWLEDGE_HISTORICAL_PROTECTION):
        manager.delete_knowledge_record(scope, adopted.id, adopted.version)
    corrected = manager.correct_decision_record(
        scope,
        adopted.id,
        {"title": "Storage engine"},
        adopted.version,
        reason="Editorial title",
    )
    assert corrected.content_revision == adopted.content_revision
    assert manager.get_accepted_decision_snapshot(scope, adopted.id) == snapshot
    archived = manager.archive_knowledge_record(scope, corrected.id, corrected.version)
    assert manager.list_decisions(scope).total == 0
    assert manager.list_current_decisions(scope, item.id).items[0].record == archived
    assert manager.get_work_item(scope, item.id) == item

    different = manager.create_decision(
        {
            "title": "Different",
            "scope": {"kind": "work_item", "resource_id": item.id},
            "details": {"decision": "Other", "rationale": "Scope"},
        }
    )
    with rejects(ErrorCode.DECISION_SCOPE_MISMATCH):
        manager.supersede_decision(
            scope,
            archived.id,
            different.id,
            archived.version,
            different.version,
            reason="Try",
        )
    assert manager.get_decision_status(scope, different.id) is DecisionStatus.PROPOSED
    choice = manager.create_decision(
        {
            "title": "New storage",
            "details": {"decision": "Use PostgreSQL", "rationale": "Remote deployment"},
        }
    )
    result = manager.supersede_decision(
        scope,
        archived.id,
        choice.id,
        archived.version,
        choice.version,
        reason="Replace",
    )
    assert manager.get_decision_status(scope, archived.id) is DecisionStatus.SUPERSEDED
    assert (
        manager.get_current_decision(scope, archived.id) == result.replacement_decision
    )
    assert manager.get_decision_successors(scope, archived.id).items == [
        result.relationship
    ]
    assert manager.get_decision_predecessors(scope, choice.id).items == [
        result.relationship
    ]
    chain = manager.get_decision_supersession_chain(scope, archived.id)
    assert chain.records == (result.previous_decision, result.replacement_decision)
    assert manager.get_decision_supersession_chain(
        scope, archived.id, {"limit": 1}
    ).truncated
    with rejects(ErrorCode.DECISION_SUPERSESSION_CYCLE):
        manager.supersede_decision(
            scope,
            choice.id,
            archived.id,
            result.replacement_decision.version,
            result.previous_decision.version,
            reason="Cycle",
        )
    with rejects(ErrorCode.KNOWLEDGE_HISTORICAL_PROTECTION):
        manager.remove_relationship(
            scope, result.relationship.id, result.relationship.version
        )
    with rejects(ErrorCode.INVALID_KNOWLEDGE_RELATIONSHIP):
        manager.create_relationship(
            {
                "kind": "supersedes",
                "source": {"kind": "knowledge_record", "id": choice.id},
                "target": {"kind": "knowledge_record", "id": archived.id},
            }
        )
    historical = manager.get_work_knowledge_context(scope, item.id).historical_decisions
    assert [match.record.id for match in historical.items] == [archived.id]
    assert (
        manager.get_knowledge_context(
            scope, archived.id, {"include_archived": True}
        ).current_decision
        == result.replacement_decision
    )
    assert manager.get_accepted_decision_snapshot(scope, adopted.id) == snapshot
    event_kinds = {
        event.event_type
        for event in manager.get_decision_history(scope, adopted.id).items
    }
    assert {
        ActivityType.DECISION_PROPOSED,
        ActivityType.DECISION_REJECTED,
        ActivityType.DECISION_REOPENED,
        ActivityType.DECISION_ACCEPTED,
        ActivityType.DECISION_SUPERSEDED,
        ActivityType.DECISION_CORRECTED,
    } <= event_kinds
    assert export_accepted_decision_snapshot(snapshot)["accepted_by"] == str(
        operator.id
    )


def test_findings_assumptions_risks_and_references(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    investigation = manager.create_work_item({"title": "Investigate"})
    complete = manager.complete_work_item(
        scope, investigation.id, investigation.version
    )
    initial_count = manager.list_work_items(scope).total
    reference: ExternalReferenceInput = {
        "kind": "file",
        "uri": "file:///never-read/evidence.md",
        "content_hash": "sha256:abc",
        "description": "Observed fixture",
    }
    finding = manager.record_finding(
        {
            "title": "Observed",
            "details": {"observation": "Writer serialized", "confidence": "high"},
            "provenance": {"origin": "discovered", "source_work_item_id": complete.id},
            "references": [reference, reference],
        }
    )
    assert isinstance(finding.details, FindingDetails)
    assert finding.details.confidence is QualitativeLevel.HIGH
    assert manager.list_knowledge_references(scope, finding.id).total == 1
    assert manager.list_work_findings(scope, complete.id).items == [finding]
    assert manager.list_knowledge_records(
        scope, {"source_work_item_id": complete.id}
    ).items == [finding]
    revised = manager.update_finding(
        scope, finding.id, {"details": {"limitations": "SQLite only"}}, finding.version
    )
    assert (
        isinstance(revised.details, FindingDetails)
        and revised.details.observation == "Writer serialized"
    )
    assert revised.provenance == finding.provenance and revised.content_revision == 2
    assert manager.list_work_items(scope).total == initial_count
    follow = manager.create_work_from_finding(
        scope, finding.id, {"title": "Follow up"}, idempotency_key="follow"
    )
    assert (
        manager.create_work_from_finding(
            scope, finding.id, {"title": "Follow up"}, idempotency_key="follow"
        )
        == follow
    )
    assert follow.provenance.source_knowledge_record_id == finding.id
    assert (
        manager.get_knowledge_context(scope, finding.id).related_work.items[0].work_item
        == follow
    )
    assert manager.get_work_item(scope, complete.id) == complete
    with rejects(ErrorCode.TERMINAL_WORK_ITEM):
        manager.add_work_reference(scope, complete.id, reference, complete.version)
    work = manager.add_work_reference(scope, follow.id, reference, follow.version)
    assert work.definition_revision == follow.definition_revision + 1
    assert manager.list_work_references(scope, follow.id).total == 1
    assert manager.add_work_reference(scope, work.id, reference, work.version) == work
    without = manager.remove_work_reference(scope, work.id, reference, work.version)
    assert not without.references
    with rejects(ErrorCode.INVALID_EXTERNAL_REFERENCE):
        manager.add_knowledge_reference(
            scope,
            revised.id,
            {"uri": "https://example.org/?access_token=sample"},
            revised.version,
        )
    changed = manager.remove_knowledge_reference(
        scope, revised.id, reference, revised.version
    )
    assert (
        not changed.references
        and changed.content_revision == revised.content_revision + 1
    )

    assumption = manager.create_assumption(
        {
            "title": "Assumption",
            "details": {"statement": "Small workload", "review_at": AT},
        }
    )
    assert (
        manager.list_assumptions_due_for_review(
            scope, as_of=AT - timedelta(seconds=1)
        ).total
        == 0
    )
    assert manager.list_assumptions_due_for_review(scope, as_of=AT).items == [
        assumption
    ]
    with rejects(ErrorCode.INVALID_ASSUMPTION_ASSESSMENT):
        manager.assess_assumption(
            scope, assumption.id, "contradicted", assumption.version
        )
    assessed = manager.assess_assumption(
        scope,
        assumption.id,
        "contradicted",
        assumption.version,
        reason="Workload doubled",
    )
    assert isinstance(assessed.details, AssumptionDetails)
    assert assessed.details.assessment is AssumptionAssessment.CONTRADICTED
    assert (
        assessed.details.assessed_by is not None
        and assessed.content_revision == assumption.content_revision
    )
    assert manager.list_assumptions(scope, {"assessment": "contradicted"}).items == [
        assessed
    ]
    assert manager.get_work_item(scope, complete.id) == complete

    risk = manager.create_risk(
        {"title": "Contention", "details": {"statement": "Too many writers"}}
    )
    assert isinstance(risk.details, RiskDetails)
    assert risk.details.likelihood is risk.details.impact is None
    measured = manager.update_risk(
        scope,
        risk.id,
        {"details": {"likelihood": "low", "mitigation": "Serialize"}},
        risk.version,
    )
    assert (
        isinstance(measured.details, RiskDetails)
        and measured.details.likelihood is QualitativeLevel.LOW
    )
    manager.create_relationship(
        {
            "kind": "relates_to",
            "source": {"kind": "knowledge_record", "id": risk.id},
            "target": {"kind": "work_item", "id": follow.id},
        }
    )
    with rejects(ErrorCode.INVALID_RISK_STATUS):
        manager.set_risk_status(scope, measured.id, "accepted", measured.version)
    closed = manager.set_risk_status(
        scope, measured.id, "closed", measured.version, reason="Serialized in storage"
    )
    assert (
        isinstance(closed.details, RiskDetails)
        and closed.details.status is RiskStatus.CLOSED
    )
    assert closed.content_revision == measured.content_revision
    assert manager.list_risks(scope, {"risk_status": "closed"}).items == [closed]
    context = manager.get_risk_context(scope, closed.id)
    assert (
        context.related_work.total == 1
        and manager.get_dependency_readiness(scope, follow.id).ready
    )
    assert export_knowledge_context(context)["related_work"]["items"][0]["work_item"][
        "id"
    ] == str(follow.id)
    document = export_knowledge_record(closed)
    assert document["kind"] == "risk" and document["details"]["status"] == "closed"
    assert schema.work_manager_export_adapter.validate_python(
        {
            "schema_version": "0.1.0",
            "workspaces": [],
            "actors": [],
            "work_items": [],
            "knowledge_records": [document],
        }
    ).get("knowledge_records") == [document]
    assert manager.get_work_item(scope, follow.id) == without
    deleted_source = manager.delete_work_item(scope, complete.id, complete.version)
    assert manager.get_finding(scope, finding.id) == changed
    assert (
        manager.get_knowledge_context(scope, finding.id).source_work == deleted_source
    )
    with rejects(ErrorCode.RESOURCE_DELETED):
        manager.create_document(
            {
                "title": "New association",
                "scope": {"kind": "work_item", "resource_id": deleted_source.id},
            }
        )
