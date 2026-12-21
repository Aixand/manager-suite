from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import (
    DiscoveredWork,
    QuickCapture,
    RefinementPatch,
    export_intake_relationship,
    export_work_item,
)
from work_manager.application.validation import DispositionInput, MaturityInput
from work_manager.core.intake import RelationshipKind
from work_manager.core.shared import ActivityType
from work_manager.core.work import Disposition, Maturity, Origin


@contextmanager
def fails(code: ErrorCode) -> Generator[None, None, None]:
    with pytest.raises(WorkManagerError) as exc:
        yield
    assert exc.value.code is code


def test_quick_capture_preserves_exact_content_across_refinement_and_restart(
    manager: WorkManager, database: Path
) -> None:
    defaults = manager.initialize_storage().defaults
    scope = defaults.workspace_id
    raw = " \r\n\t" + "🚀" * 130 + "  \r\nSecond line — **Markdown**\n\n"
    item = manager.quick_capture(
        {
            "content": raw,
            "references": [{"uri": "repo:original"}],
            "metadata": {"signal": True},
        },
        idempotency_key="capture",
    )
    assert (
        manager.quick_capture(
            {
                "content": raw,
                "metadata": {"signal": True},
                "references": [{"uri": "repo:original"}],
            },
            idempotency_key="capture",
        )
        == item
    )
    with fails(ErrorCode.IDEMPOTENCY_CONFLICT):
        manager.quick_capture({"content": raw + " "}, idempotency_key="capture")
    assert item.title.value == "🚀" * 120
    assert item.description == item.provenance.original_content == raw
    assert item.provenance.origin is Origin.QUICK_CAPTURE
    assert item.type_id == manager.resolve_work_type_by_key(scope, "unclassified").id
    assert (
        item.type_id != defaults.work_type_id and item.status_id == defaults.status_id
    )
    assert item.disposition is Disposition.INBOX and item.maturity is Maturity.CAPTURED
    assert item.parent_id is None and item.version == item.definition_revision == 1
    assert manager.count_inbox(scope) == 1
    for content in ("", " \r\n\t\u2003"):
        with fails(ErrorCode.EMPTY_CAPTURE_CONTENT):
            manager.quick_capture({"content": content})
    with fails(ErrorCode.VALIDATION_ERROR):
        manager.quick_capture(cast(QuickCapture, {"content": 2}))
    revised = manager.refine_work_item(
        scope,
        item.id,
        {
            "title": "Refined",
            "description": "## Current\nDifferent text",
            "references": [{"uri": "repo:new"}],
        },
        1,
    )
    assert revised.id == item.id and revised.definition_revision == 2
    assert revised.description != raw and revised.provenance == item.provenance
    assert (
        revised.references[0].uri == "repo:new"
        and revised.provenance.references[0].uri == "repo:original"
    )
    assert (
        revised.maturity is Maturity.CAPTURED
        and revised.disposition is Disposition.INBOX
    )
    assert (
        manager.refine_work_item(scope, item.id, {"title": " Refined "}, 2) == revised
    )
    with fails(ErrorCode.IMMUTABLE_FIELD):
        manager.refine_work_item(
            scope,
            item.id,
            cast(RefinementPatch, {"provenance": {"original_content": "changed"}}),
            2,
        )
    classified = manager.classify_work_item(
        scope, item.id, manager.resolve_work_type_by_key(scope, "bug").id, 2
    )
    assert (
        classified.definition_revision == 3 and classified.provenance == item.provenance
    )
    assert (
        classified.maturity is item.maturity
        and classified.disposition is item.disposition
    )
    archived = manager.archive_work_item(scope, item.id, 3)
    assert manager.count_inbox(scope) == 0
    assert (
        manager.get_intake_context(
            scope, item.id, {"archive_state": "any"}
        ).original_content
        == raw
    )
    active = manager.unarchive_work_item(scope, item.id, archived.version)
    deleted = manager.delete_work_item(scope, item.id, active.version)
    restored = manager.restore_work_item(scope, item.id, deleted.version)
    with open_work_manager(database) as restart:
        assert restart.get_work_item(scope, item.id) == restored
        assert restart.get_intake_context(scope, item.id).original_content == raw
        events = restart.list_activity(
            scope, {"target_kind": "work_item", "target_id": item.id}
        ).items
        assert (
            sum(event.event_type is ActivityType.WORK_ITEM_CAPTURED for event in events)
            == 1
        )
        assert (
            sum(event.event_type is ActivityType.WORK_ITEM_REFINED for event in events)
            == 1
        )
        assert events[-2].changes["definition_revision"] == {"before": 1, "after": 2}


def test_discovery_and_follow_up_use_historical_scoped_provenance(
    manager: WorkManager,
) -> None:
    home = manager.initialize_storage().defaults
    workplace = manager.create_workspace(
        {"name": "Engineering"}, {"actor_id": home.system_actor_id}
    )
    scope = workplace.id
    defaults = manager.get_workspace_defaults(scope)
    source = manager.create_work_item(
        {"title": "Source", "workspace_id": scope}, {"actor_id": workplace.created_by}
    )
    source = manager.archive_work_item(scope, source.id, 1)
    command: DiscoveredWork = {
        "content": "\n Note the bug\ncontext",
        "type_key": "bug",
        "source_work_item_id": source.id,
        "source_actor_id": workplace.created_by,
        "reason": "Found during implementation",
        "references": [{"uri": "file:///repository/code.py", "kind": "document"}],
    }
    discovered = manager.capture_discovered_work(
        command, {"workspace_id": scope}, idempotency_key="bug"
    )
    assert (
        manager.capture_discovered_work(
            command, {"workspace_id": scope}, idempotency_key="bug"
        )
        == discovered
    )
    assert (
        discovered.title.value == "Note the bug"
        and discovered.provenance.origin is Origin.DISCOVERED
    )
    assert discovered.provenance.source_actor_id == workplace.created_by
    assert discovered.created_by == defaults.system_actor_id != workplace.created_by
    assert (
        discovered.parent_id is None
        and discovered.type_id == manager.resolve_work_type_by_key(scope, "bug").id
    )
    assert discovered.provenance.references[0].uri == "file:///repository/code.py"
    assert manager.get_work_item(scope, source.id, include_archived=True) == source
    assert manager.list_discovered_work(
        scope, {"type_key": "bug", "source_actor_id": workplace.created_by}
    ).items == [discovered]
    assert manager.list_work_items(
        scope, {"source_work_item_id": source.id, "origin": "discovered"}
    ).items == [discovered]
    note = manager.list_activity(
        scope, {"target_kind": "work_item", "target_id": discovered.id}
    ).items[0]
    assert (
        note.event_type is ActivityType.WORK_ITEM_DISCOVERED
        and note.reason == "Found during implementation"
    )
    assert manager.list_work_item_memberships(scope, discovered.id).total == 0
    with fails(ErrorCode.INVALID_REFERENCE):
        manager.capture_discovered_work(
            {"title": "Wrong source scope", "source_work_item_id": source.id}
        )
    with fails(ErrorCode.INVALID_REFERENCE):
        manager.capture_discovered_work(
            {
                "title": "Wrong actor",
                "workspace_id": scope,
                "source_work_item_id": source.id,
                "source_actor_id": home.system_actor_id,
            }
        )
    with fails(ErrorCode.EMPTY_CAPTURE_CONTENT):
        manager.capture_discovered_work(
            {"workspace_id": scope, "source_work_item_id": source.id}
        )
    archived_deleted = manager.delete_work_item(scope, source.id, source.version)
    follow_up = manager.create_follow_up_work(
        {
            "title": "Add tests",
            "source_work_item_id": source.id,
            "workspace_id": scope,
            "reason": "Improve coverage",
        }
    )
    assert follow_up.id != source.id and follow_up.provenance.origin is Origin.DERIVED
    assert follow_up.description == "" and follow_up.provenance.original_content is None
    assert (
        follow_up.provenance.reason == "Improve coverage"
        and follow_up.status_id == defaults.status_id
    )
    assert manager.list_follow_up_work(scope).items == [follow_up]
    assert (
        manager.get_intake_context(scope, follow_up.id).source_work_item
        == archived_deleted
    )
    manager.defer_work_item(scope, discovered.id, 1, reason="Next cycle")
    assert manager.list_deferred_work(scope).items[0].id == discovered.id


def test_progressive_triage_is_atomic_and_reuses_organization(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    parent = manager.create_work_item({"title": "Root"})
    other = manager.create_workspace({"name": "Other"})
    remote = manager.create_collection({"name": "Remote", "workspace_id": other.id})
    add = manager.create_collection({"name": "Add"})
    remove = manager.create_collection({"name": "Remove"})
    item = manager.quick_capture({"content": "Original\nRaw"})
    membership = manager.add_collection_member(scope, remove.id, item.id)
    before = manager.list_activity(scope).total
    with fails(ErrorCode.INVALID_PARENT):
        manager.triage_work_item(
            scope,
            item.id,
            {"parent_id": uuid4(), "title": "Discard", "add_collections": [add.id]},
            1,
        )
    with fails(ErrorCode.RESOURCE_NOT_FOUND):
        manager.triage_work_item(
            scope,
            item.id,
            {
                "parent_id": parent.id,
                "title": "Discard",
                "add_collections": [add.id, remote.id],
            },
            1,
        )
    assert manager.get_work_item(scope, item.id) == item
    assert manager.list_collection_members(scope, add.id).total == 0
    assert manager.get_membership(scope, membership.id) == membership
    assert manager.list_activity(scope).total == before
    result = manager.triage_work_item(
        scope,
        item.id,
        {
            "title": "Reviewed",
            "description": "## Details",
            "type_key": "bug",
            "parent_id": parent.id,
            "add_collections": [add.id],
            "remove_collections": [remove.id],
            "maturity": "prepared",
            "disposition": "backlog",
            "reason": "Triage findings",
            "references": [{"uri": "repo:docs"}, {"uri": "repo:docs"}],
            "metadata": {"source": "QA"},
        },
        1,
    )
    assert (
        result.id == item.id and result.version == 2 and result.definition_revision == 2
    )
    assert result.provenance == item.provenance and result.status_id == item.status_id
    assert result.parent_id == parent.id and result.maturity is Maturity.PREPARED
    assert result.disposition is Disposition.BACKLOG and len(result.references) == 1
    assert manager.list_backlog(
        scope, {"ancestor_id": parent.id, "collection_id": add.id, "type_key": "bug"}
    ).items == [result]
    assert manager.list_inbox(scope, {"collection_id": add.id}).total == 0
    assert (
        manager.get_membership(scope, membership.id, include_deleted=True).version == 2
    )
    new_member = manager.list_collection_members(scope, add.id).items[0].membership
    assert new_member.version == 1
    assert (
        manager.triage_work_item(
            scope,
            item.id,
            {
                "references": [{"uri": "repo:docs"}],
                "add_collections": [add.id],
                "remove_collections": [remove.id],
            },
            2,
        )
        == result
    )
    with fails(ErrorCode.VERSION_CONFLICT):
        manager.triage_work_item(scope, item.id, {"title": "Stale"}, 1)
    events = manager.list_activity(
        scope, {"target_kind": "work_item", "target_id": item.id}
    ).items
    assert [e.event_type for e in events] == [
        ActivityType.WORK_ITEM_TRIAGED,
        ActivityType.WORK_ITEM_CAPTURED,
    ]
    assert events[0].reason == "Triage findings"
    assert events[0].changes["memberships_added"] == {
        "before": [],
        "after": [str(new_member.id)],
    }
    assert events[0].changes["memberships_removed"] == {
        "before": [str(membership.id)],
        "after": [],
    }


def test_dispositions_maturity_review_and_selection_remain_independent(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.quick_capture({"content": "Plan"})
    collection = manager.create_collection({"name": "Queue independence"})
    membership = manager.add_collection_member(scope, collection.id, item.id)
    prepared = manager.set_work_maturity(
        scope, item.id, "prepared", 1, reason="Ready to discuss"
    )
    assert (
        prepared.maturity is Maturity.PREPARED
        and prepared.disposition is Disposition.INBOX
    )
    assert manager.list_inbox(scope, {"maturity": "prepared"}).items == [prepared]
    early = manager.set_work_maturity(scope, item.id, "classified", 2)
    backlog = manager.move_to_backlog(scope, item.id, 3)
    assert manager.count_backlog(scope) == 1 and manager.count_inbox(scope) == 0
    assert early.definition_revision == backlog.definition_revision == 1
    selected = manager.select_work_item(scope, item.id, 4, reason="Write alternatives")
    assert (
        selected.maturity is Maturity.CLASSIFIED
        and selected.status_id == item.status_id
    )
    assert manager.list_selected_work(scope, {"maturity": "classified"}).items == [
        selected
    ]
    assert manager.select_work_item(scope, item.id, 5) == selected
    inbox = manager.unselect_work_item(scope, item.id, 5, destination="inbox")
    assert inbox.disposition is Disposition.INBOX and manager.count_inbox(scope) == 1
    due = datetime(2025, 7, 5, 7, tzinfo=UTC)
    deferred = manager.defer_work_item(scope, item.id, 6, review_at=due, reason="Later")
    assert deferred.deferral is not None and deferred.deferral.review_at == due
    assert (
        deferred.deferral.deferred_by == item.created_by
        and deferred.deferral.reason == "Later"
    )
    assert (
        export_work_item(deferred).get("deferral", {}).get("review_at")
        == "2025-07-05T07:00:00Z"
    )
    assert (
        manager.defer_work_item(scope, item.id, 7, review_at=due, reason="Later")
        == deferred
    )
    assert (
        manager.list_deferred_work_due_for_review(
            scope, as_of=due - timedelta(seconds=1)
        ).total
        == 0
    )
    assert manager.list_deferred_work_due_for_review(scope, as_of=due).items == [
        deferred
    ]
    assert manager.list_deferred_work(
        scope, {"review_from": due, "review_to": due}
    ).items == [deferred]
    assert (
        manager.get_work_item(scope, item.id) == deferred
        and manager.list_selected_work(scope).total == 0
    )
    resumed = manager.resume_deferred_work(scope, item.id, 7)
    assert resumed.disposition is Disposition.BACKLOG and resumed.deferral is None
    assert manager.resume_deferred_work(scope, item.id, 8) == resumed
    via_generic = manager.set_work_disposition(scope, item.id, "deferred", 8)
    assert via_generic.deferral is not None and via_generic.deferral.review_at is None
    assert manager.list_deferred_work_due_for_review(scope).total == 0
    assert manager.list_deferred_work(scope).total == 1
    returned = manager.return_to_inbox(scope, item.id, 9)
    assert (
        returned.deferral is None
        and returned.definition_revision == 1
        and returned.maturity is Maturity.CLASSIFIED
    )
    assert manager.get_membership(scope, membership.id) == membership
    with fails(ErrorCode.VALIDATION_ERROR):
        manager.set_work_maturity(scope, item.id, cast(MaturityInput, "invalid"), 10)
    with fails(ErrorCode.VALIDATION_ERROR):
        manager.set_work_disposition(
            scope, item.id, cast(DispositionInput, "invalid"), 10
        )
    events = manager.list_activity(
        scope, {"target_kind": "work_item", "target_id": item.id}
    ).items
    assert len(events) == 10
    prior = next(
        event for event in events if event.event_type is ActivityType.WORK_ITEM_RESUMED
    )
    change = prior.changes["deferral"]
    assert (
        isinstance(change, dict)
        and change["after"] is None
        and isinstance(change["before"], dict)
    )


def test_completed_definitions_are_protected_and_active_revisions_increment(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    active = manager.create_work_item({"title": "Active"})
    completed = manager.create_work_item({"title": "Completed"})
    cancelled = manager.create_work_item({"title": "Cancelled"})
    active = manager.start_work_item(scope, active.id, active.version)
    completed = manager.complete_work_item(scope, completed.id, completed.version)
    cancelled = manager.cancel_work_item(scope, cancelled.id, cancelled.version)
    updated = manager.refine_work_item(
        scope, active.id, {"expected_outcome": "New requirement"}, active.version
    )
    assert updated.definition_revision == 2 and updated.status_id == active.status_id
    for mutate in (
        lambda: manager.refine_work_item(
            scope, completed.id, {"title": "Rewrite"}, completed.version
        ),
        lambda: manager.update_work_item(
            scope, completed.id, {"intent": "Rewrite"}, completed.version
        ),
        lambda: manager.triage_work_item(
            scope,
            completed.id,
            {"references": [{"uri": "repo:new"}]},
            completed.version,
        ),
        lambda: manager.classify_work_item(
            scope,
            completed.id,
            manager.resolve_work_type_by_key(scope, "bug").id,
            completed.version,
        ),
        lambda: manager.move_to_backlog(scope, completed.id, completed.version),
        lambda: manager.select_work_item(scope, cancelled.id, cancelled.version),
    ):
        with fails(ErrorCode.TERMINAL_WORK_ITEM):
            mutate()
    annotation = manager.refine_work_item(
        scope, completed.id, {"metadata": {"label": "Recorded"}}, completed.version
    )
    assert (
        annotation.status_id == completed.status_id
        and annotation.definition_revision == 1
    )
    successor = manager.create_follow_up_work(
        {
            "title": "Follow up",
            "source_work_item_id": completed.id,
            "reason": "New requirement",
        }
    )
    assert (
        manager.get_intake_context(scope, successor.id).source_work_item == annotation
    )
    assert (
        manager.list_inbox(scope).total == 2
        and manager.list_inbox(scope, {"include_terminal": True}).total == 4
    )
    assert manager.get_work_item(scope, completed.id) == annotation
    superseded = manager.supersede_work_item(
        scope, completed.id, successor.id, annotation.version
    )
    assert superseded.status_id == annotation.status_id
    assert superseded.definition_revision == annotation.definition_revision
    assert superseded.title == annotation.title


def test_duplicate_and_supersession_history_and_queue_filters(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    old, canonical, third = [
        manager.quick_capture({"content": title})
        for title in ("Old", "Canonical", "Third")
    ]
    marked = manager.mark_duplicate(scope, old.id, canonical.id, 1, reason="Same need")
    assert marked.definition_revision == 1 and marked.provenance == old.provenance
    assert manager.get_duplicate_target(scope, old.id) == canonical
    assert manager.mark_duplicate(scope, old.id, canonical.id, 2) == marked
    assert manager.list_duplicates(scope, canonical.id).items == [marked]
    assert manager.count_inbox(scope) == 2
    assert manager.list_inbox(scope, {"duplicate_state": "only"}).items == [marked]
    assert manager.list_inbox(scope, {"duplicate_state": "any"}).total == 3
    with fails(ErrorCode.DUPLICATE_TARGET_CONFLICT):
        manager.mark_duplicate(scope, old.id, third.id, 2)
    with fails(ErrorCode.INVALID_DUPLICATE_TARGET):
        manager.mark_duplicate(scope, canonical.id, canonical.id, 1)
    with fails(ErrorCode.DUPLICATE_CYCLE):
        manager.mark_duplicate(scope, canonical.id, old.id, 1)
    unmarked = manager.unmark_duplicate(scope, old.id, 2)
    assert (
        manager.get_duplicate_target(scope, old.id) is None
        and manager.count_inbox(scope) == 3
    )
    assert manager.unmark_duplicate(scope, old.id, 3) == unmarked
    historical = manager.list_duplicate_history(scope, old.id).items[0]
    assert historical.deleted_at is not None and historical.reason == "Same need"
    assert export_intake_relationship(historical)["kind"] == "duplicates"
    chosen = manager.select_work_item(scope, old.id, 3)
    replaced = manager.supersede_work_item(
        scope, old.id, third.id, chosen.version, reason="Changed requirement"
    )
    assert (
        replaced.disposition is Disposition.SELECTED
        and replaced.definition_revision == 1
    )
    assert manager.list_selected_work(scope).total == 0
    assert manager.list_selected_work(scope, {"supersession_state": "only"}).items == [
        replaced
    ]
    with fails(ErrorCode.SUPERSESSION_CONFLICT):
        manager.supersede_work_item(scope, old.id, canonical.id, replaced.version)
    with fails(ErrorCode.SUPERSESSION_CYCLE):
        manager.supersede_work_item(scope, third.id, old.id, 1)
    context = manager.get_intake_context(scope, old.id)
    assert context.item == replaced and context.superseded_by is not None
    link = context.superseded_by
    assert link.source.id == third.id and link.target.id == old.id
    assert (
        link.kind is RelationshipKind.SUPERSEDES
        and link.reason == "Changed requirement"
    )
    assert manager.get_intake_context(scope, third.id).supersedes.items == [link]
    foreign = manager.create_workspace({"name": "Other"})
    remote = manager.create_work_item({"title": "Remote", "workspace_id": foreign.id})
    with fails(ErrorCode.INVALID_SUPERSESSION):
        manager.supersede_work_item(scope, third.id, remote.id, 1)
    with fails(ErrorCode.INVALID_DUPLICATE_TARGET):
        manager.mark_duplicate(scope, third.id, remote.id, 1)


def test_bulk_operations_and_atomic_decomposition(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    parent = manager.create_work_item({"title": "Parent"})
    collection = manager.create_collection({"name": "Collection"})
    manager.add_collection_member(scope, collection.id, parent.id)
    with pytest.raises(WorkManagerError) as failed_decomp:
        manager.decompose_work_item(
            scope,
            parent.id,
            [{"title": "Valid"}, {"title": "Bad", "type_key": "no-such-type"}],
            1,
        )
    assert failed_decomp.value.code is ErrorCode.BATCH_OPERATION_FAILED
    assert (
        failed_decomp.value.details is not None
        and failed_decomp.value.details["index"] == 1
    )
    assert manager.count_children(scope, parent.id) == 0
    result = manager.decompose_work_item(
        scope,
        parent.id,
        [{"title": "Part 1", "type_key": "bug"}, {"title": "Part 2"}],
        1,
        idempotency_key="decomp",
    )
    assert len(result.children) == 2
    assert (
        result.parent.version == 2
        and result.parent.definition_revision == 1
        and result.parent.status_id == parent.status_id
    )
    assert manager.list_children(scope, parent.id).items == result.children
    for item in result.children:
        assert (
            item.provenance.origin is Origin.DERIVED
            and item.provenance.source_work_item_id == parent.id
        )
        assert manager.list_work_item_memberships(scope, item.id).total == 0
    with open_work_manager(database) as reopened:
        retry = reopened.decompose_work_item(
            scope,
            parent.id,
            [{"title": "Part 1", "type_key": "bug"}, {"title": "Part 2"}],
            1,
            idempotency_key="decomp",
        )
    assert retry == result
    assert (
        manager.list_activity(
            scope, {"target_kind": "work_item", "target_id": parent.id}
        )
        .items[0]
        .event_type
        is ActivityType.WORK_ITEM_DECOMPOSED
    )
    assert (
        manager.list_follow_up_work(scope, {"source_work_item_id": parent.id}).total
        == 2
    )
    baseline = manager.list_work_items(scope).total
    with pytest.raises(WorkManagerError) as bad_capture:
        manager.bulk_capture(
            [{"content": "First"}, {"content": "Second", "parent_id": uuid4()}],
            idempotency_key="batch",
        )
    assert bad_capture.value.code is ErrorCode.BATCH_OPERATION_FAILED
    assert (
        bad_capture.value.details is not None
        and bad_capture.value.details["index"] == 1
    )
    assert manager.list_work_items(scope).total == baseline
    batch = manager.bulk_capture(
        [{"content": "First"}, {"content": "Second"}], idempotency_key="batch"
    )
    assert (
        manager.bulk_capture(
            [{"content": "First"}, {"content": "Second"}], idempotency_key="batch"
        )
        == batch
    )
    with fails(ErrorCode.IDEMPOTENCY_CONFLICT):
        manager.bulk_capture([{"content": "Changed"}], idempotency_key="batch")
    first, second = batch.items
    with pytest.raises(WorkManagerError) as bad_triage:
        manager.bulk_triage(
            scope,
            [
                {
                    "work_item_id": first.id,
                    "expected_version": 1,
                    "command": {"title": "Revised"},
                },
                {
                    "work_item_id": second.id,
                    "expected_version": 2,
                    "command": {"title": "Stale"},
                },
            ],
        )
    assert bad_triage.value.code is ErrorCode.BATCH_OPERATION_FAILED
    assert (
        bad_triage.value.details is not None
        and bad_triage.value.details["error_code"] == "VERSION_CONFLICT"
    )
    assert manager.get_work_item(scope, first.id) == first
    result_triage = manager.bulk_triage(
        scope,
        [
            {
                "work_item_id": first.id,
                "expected_version": 1,
                "command": {"title": "Revised"},
            },
            {
                "work_item_id": second.id,
                "expected_version": 1,
                "command": {"maturity": "prepared"},
            },
        ],
    )
    assert len(result_triage.items) == 2
    with fails(ErrorCode.BATCH_OPERATION_FAILED):
        manager.bulk_set_disposition(
            scope,
            [
                {
                    "work_item_id": first.id,
                    "expected_version": 2,
                    "disposition": "selected",
                },
                {
                    "work_item_id": first.id,
                    "expected_version": 2,
                    "disposition": "backlog",
                },
            ],
        )
    assert manager.get_work_item(scope, first.id).disposition is Disposition.INBOX
    selected = manager.bulk_set_disposition(
        scope,
        [
            {
                "work_item_id": first.id,
                "expected_version": 2,
                "disposition": "selected",
            },
            {
                "work_item_id": second.id,
                "expected_version": 2,
                "disposition": "selected",
            },
        ],
    )
    assert {item.id for item in manager.list_selected_work(scope).items} == {
        item.id for item in selected.items
    }
    summary = manager.get_intake_summary(scope, {"disposition": "selected", "limit": 1})
    assert summary.total == 2 and summary.by_disposition == {Disposition.SELECTED: 2}
    assert summary.by_origin == {Origin.QUICK_CAPTURE: 2} and summary.by_work_type == {
        "unclassified": 2
    }
    assert summary.by_maturity == {Maturity.CAPTURED: 1, Maturity.PREPARED: 1}
    assert manager.get_intake_summary(scope, {"origin": "quick_capture"}).total == 2


def test_batch_limit_is_configurable(database: Path) -> None:
    with open_work_manager(database, max_batch_size=2) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        with fails(ErrorCode.BATCH_LIMIT_EXCEEDED):
            manager.bulk_capture([{"content": "Work"} for _ in range(3)])
        assert manager.count_inbox(scope) == 0
        assert (
            len(manager.bulk_capture([{"content": "A"}, {"content": "B"}]).items) == 2
        )


def test_bulk_capture_accepts_tagged_discovery_and_follow_up(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    source = manager.create_work_item({"title": "Source"})
    result = manager.bulk_capture(
        [
            {"content": "Quick"},
            {
                "kind": "discovered",
                "command": {
                    "title": "Bug",
                    "source_work_item_id": source.id,
                    "type_key": "bug",
                    "reason": "While testing",
                },
            },
            {
                "kind": "follow_up",
                "command": {"title": "Follow-up", "source_work_item_id": source.id},
            },
        ]
    )
    assert [item.provenance.origin for item in result.items] == [
        Origin.QUICK_CAPTURE,
        Origin.DISCOVERED,
        Origin.DERIVED,
    ]
    assert manager.list_discovered_work(
        scope, {"source_work_item_id": source.id}
    ).items == [result.items[1]]
    assert manager.list_follow_up_work(
        scope, {"source_work_item_id": source.id}
    ).items == [result.items[2]]
