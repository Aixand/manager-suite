from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application.bulk.dispatch import command_target
from work_manager.application.bulk.models import (
    BulkCommandInput,
    BulkOperationInput,
    BulkTargetInput,
    BulkWorkMutationInput,
)
from work_manager.application.discovery.saved_views import CreateSavedView
from work_manager.application.discovery.validation import QuerySpecInput
from work_manager.core.shared import ResourceKind

WORK_QUERY: QuerySpecInput = {
    "grammar_version": 1,
    "family": "work_item",
    "sort": [{"field": "title"}],
}


def test_saved_view_scope_execution_and_history(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    other = manager.create_workspace({"name": "Isolated"})
    first = manager.create_work_item({"title": "Alpha"})
    manager.create_work_item({"title": "Beta"})
    manager.create_work_item({"title": "Private", "workspace_id": other.id})
    with pytest.raises(WorkManagerError) as failure:
        manager.create_saved_view(
            scope,
            {
                "name": "Invalid",
                "filter": WORK_QUERY,
                "presentation": {"layout": "board", "group_by": "metadata"},
            },
        )
    assert failure.value.code is ErrorCode.INVALID_VIEW_GROUPING
    with pytest.raises(WorkManagerError) as failure:
        manager.create_saved_view(
            scope,
            cast(
                CreateSavedView,
                {
                    "name": "Legacy",
                    "filter": {"status_id": "legacy"},
                },
            ),
        )
    assert failure.value.code is ErrorCode.UNSUPPORTED_QUERY_VERSION
    view = manager.create_saved_view(
        scope,
        {
            "name": "Board",
            "filter": WORK_QUERY,
            "presentation": {
                "layout": "board",
                "group_by": "status_id",
                "visible_fields": ["title", "priority"],
            },
        },
    )
    assert (
        manager.validate_saved_view(WORK_QUERY, view.presentation).grammar_version == 1
    )
    history = manager.get_workspace_history_summary(scope)
    now = datetime(2029, 1, 1, tzinfo=UTC)
    direct = manager.query_resources(scope, WORK_QUERY, page_size=1, as_of=now)
    saved = manager.execute_saved_view(scope, view.id, page_size=1, as_of=now)
    assert direct.items == saved.items and saved.total == direct.total == 2
    assert saved.next_cursor is not None
    more = manager.execute_saved_view(scope, view.id, cursor=saved.next_cursor)
    assert more.read_cut == saved.read_cut and more.items[0].document["title"] == "Beta"
    assert (
        manager.aggregate_saved_view(
            scope, view.id, group_by=["status_id"]
        ).resource_count
        == 2
    )
    assert manager.get_workspace_history_summary(scope) == history
    update = manager.update_saved_view(
        scope, view.id, {"name": "Renamed"}, view.version
    )
    with pytest.raises(WorkManagerError) as failure:
        manager.execute_saved_view(scope, view.id, cursor=saved.next_cursor)
    assert failure.value.code in {
        ErrorCode.STALE_CURSOR,
        ErrorCode.CURSOR_QUERY_MISMATCH,
    }
    with pytest.raises(WorkManagerError) as failure:
        manager.update_saved_view(scope, view.id, {"name": "Conflict"}, view.version)
    assert failure.value.code is ErrorCode.VERSION_CONFLICT
    with pytest.raises(WorkManagerError) as failure:
        manager.get_saved_view(other.id, view.id)
    assert failure.value.code is ErrorCode.SAVED_VIEW_NOT_FOUND
    archived = manager.archive_saved_view(scope, update.id, update.version)
    assert manager.list_saved_views(scope).total == 0
    assert (
        manager.get_saved_view_context(
            scope, view.id, include_archived=True
        ).revisions.total
        == 3
    )
    duplicate = manager.duplicate_saved_view(scope, view.id)
    assert duplicate.id != view.id and duplicate.version == 1
    manager.archive_work_item(scope, first.id, first.version)
    assert manager.execute_saved_view(scope, duplicate.id).total == 1
    with open_work_manager(database) as reopened:
        assert (
            reopened.restore_saved_view(scope, archived.id, archived.version).version
            == 4
        )
        assert reopened.list_saved_views(scope).total == 2
        assert reopened.check_history_integrity(scope).valid


def test_atomic_heterogeneous_execution_previews_receipts_and_retries(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first = manager.create_work_item({"title": "Set priority"})
    second = manager.create_work_item({"title": "Defer"})
    request: BulkOperationInput = {
        "commands": [
            {
                "command_type": "set_work_priority",
                "target_id": first.id,
                "expected_version": first.version,
                "payload": {"priority": "high"},
            },
            {
                "command_type": "defer_work",
                "target_id": second.id,
                "expected_version": second.version,
                "payload": {"reason": "Waiting on review"},
            },
            {
                "command_type": "create_work_item",
                "payload": {"title": "Follow through"},
            },
        ]
    }
    history = manager.get_workspace_history_summary(scope)
    preview = manager.preview_bulk_operation(scope, request)
    assert preview.valid and preview.target_count == 3
    assert [value.state for value in preview.results] == ["proposed"] * 3
    assert preview.results[2].target is None
    assert manager.get_workspace_history_summary(scope) == history
    assert manager.list_work_items(scope).total == 2
    applied = manager.execute_bulk_operation(
        scope, request, idempotency_key="atomic", context={"correlation_id": "batch"}
    )
    assert (
        applied.committed
        and applied.successful_count == 3
        and applied.operation_id == applied.id
    )
    assert applied.id is not None
    replay = manager.execute_bulk_operation(
        scope, request, idempotency_key="atomic", context={"correlation_id": "batch"}
    )
    assert replay == applied
    detail = manager.get_bulk_operation_context(scope, applied.id)
    assert detail.operation == applied
    assert detail.activity.total == 4
    assert all(
        event.operation_id == applied.id and event.correlation_id == "batch"
        for event in detail.activity.items
    )
    assert manager.list_work_items(scope).total == 3
    assert manager.get_work_item(scope, second.id).disposition.value == "deferred"
    assert manager.check_history_integrity(scope).valid
    assert all(value.after_version == 2 for value in applied.results[:2])


def test_combined_invariant_rolls_back_and_invalid_batch_is_visible(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    a = manager.create_work_item({"title": "First"})
    b = manager.create_work_item({"title": "Second"})
    request: BulkOperationInput = {
        "commands": [
            {
                "command_type": "add_dependency",
                "target_id": a.id,
                "expected_version": a.version,
                "payload": {"prerequisite_id": b.id},
            },
            {
                "command_type": "add_dependency",
                "target_id": b.id,
                "expected_version": b.version,
                "payload": {"prerequisite_id": a.id},
            },
            {"command_type": "create_work_item", "payload": {"title": "No write"}},
        ]
    }
    baseline = manager.get_workspace_history_summary(scope)
    preview = manager.preview_bulk_operation(scope, request)
    assert not preview.valid and [value.state for value in preview.results] == [
        "proposed",
        "failed",
        "not_attempted",
    ]
    assert preview.results[1].error_code is ErrorCode.DEPENDENCY_CYCLE
    failed = manager.execute_bulk_operation(scope, request)
    assert not failed.committed and failed.successful_count == 0
    assert [value.state for value in failed.results] == [
        "rolled_back",
        "failed",
        "not_attempted",
    ]
    assert manager.list_prerequisites(scope, a.id).total == 0
    assert manager.get_workspace_history_summary(scope) == baseline
    duplicate = {
        "command_type": "move_to_backlog",
        "target_id": a.id,
        "expected_version": a.version,
    }
    repeated = manager.execute_bulk_operation(
        scope, cast(BulkOperationInput, {"commands": [duplicate, duplicate]})
    )
    assert repeated.results[1].error_code is ErrorCode.BULK_TARGET_CONFLICT
    with pytest.raises(WorkManagerError) as failure:
        manager.execute_bulk_operation(
            scope, cast(BulkOperationInput, {"commands": [{"command_type": "unknown"}]})
        )
    assert failure.value.code is ErrorCode.UNSUPPORTED_BULK_COMMAND
    invalid_payload = manager.preview_bulk_operation(
        scope,
        {
            "commands": [
                {
                    "command_type": "set_work_priority",
                    "target_id": a.id,
                    "expected_version": a.version,
                    "payload": {"priority": 3},
                },
            ]
        },
    )
    assert invalid_payload.results[0].error_code is ErrorCode.INVALID_BULK_COMMAND
    assert manager.get_work_item(scope, a.id) == a


def test_query_selection_deduplication_staleness_and_convenience_calls(
    manager: WorkManager,
    database: Path,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    a, b = manager.bulk_capture([{"content": "A"}, {"content": "B"}]).items
    assert {item.id for item in manager.list_inbox(scope).items} == {a.id, b.id}
    explicit: BulkTargetInput = {
        "identifiers": [a.id, {"id": a.id, "expected_version": a.version}, b.id]
    }
    assert len(manager.resolve_bulk_targets(scope, explicit).items) == 2
    review: BulkWorkMutationInput = {
        "selection": {"query": WORK_QUERY},
        "command_type": "select_work",
    }
    preview = manager.preview_bulk_work_mutation(scope, review)
    assert preview.selection is not None
    with open_work_manager(database) as another_writer:
        c = another_writer.quick_capture({"content": "C"})
    with pytest.raises(WorkManagerError) as stale:
        manager.bulk_mutate_work_items(
            scope, {**review, "selection_token": preview.selection.selection_token}
        )
    assert stale.value.code is ErrorCode.BULK_SELECTION_STALE
    with pytest.raises(WorkManagerError) as no_review:
        manager.bulk_mutate_work_items(scope, review)
    assert no_review.value.code is ErrorCode.BULK_SELECTION_STALE
    with pytest.raises(WorkManagerError) as too_many:
        manager.resolve_bulk_targets(scope, {"query": WORK_QUERY, "maximum_targets": 2})
    assert too_many.value.code is ErrorCode.BULK_TARGET_LIMIT_EXCEEDED
    chosen = manager.bulk_select_work(
        scope, {"query": WORK_QUERY}, fresh_selection=True
    )
    assert chosen.committed and chosen.successful_count == 3
    collection = manager.create_collection({"name": "Selected"})
    assert manager.bulk_add_collection_memberships(
        scope, {"identifiers": [a.id, b.id]}, collection.id
    ).committed
    assert manager.bulk_remove_collection_memberships(
        scope, {"identifiers": [a.id, b.id]}, collection.id
    ).committed
    assert manager.bulk_move_work(scope, {"identifiers": [a.id, b.id]}, c.id).committed
    assert manager.bulk_defer_work(
        scope, {"identifiers": [a.id]}, reason="Further review"
    ).committed
    with open_work_manager(database, max_batch_size=1) as limited:
        with pytest.raises(WorkManagerError) as failure:
            limited.execute_bulk_operation(
                scope,
                {
                    "commands": [
                        {
                            "command_type": "create_work_item",
                            "payload": {"title": "One"},
                        }
                    ]
                    * 2
                },
            )
        assert failure.value.code is ErrorCode.BATCH_LIMIT_EXCEEDED


def test_no_op_batch_leaves_domain_history_unchanged(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    item = manager.create_work_item({"title": "Stable"})
    baseline = manager.get_workspace_history_summary(scope)
    request: BulkOperationInput = {
        "commands": [
            {
                "command_type": "update_work_item",
                "target_id": item.id,
                "expected_version": item.version,
                "payload": {},
            },
        ]
    }
    result = manager.execute_bulk_operation(scope, request, idempotency_key="no-op")
    assert (
        result.committed
        and result.operation_id is None
        and result.results[0].state == "no_change"
    )
    assert result == manager.execute_bulk_operation(
        scope, request, idempotency_key="no-op"
    )
    assert baseline == manager.get_workspace_history_summary(scope)
    assert manager.check_history_integrity(scope).valid


@given(st.uuids(), st.integers(min_value=1, max_value=2**24))
def test_targeted_bulk_mutation_requires_explicit_version(
    identifier: object, version: int
) -> None:
    request = cast(
        BulkCommandInput, {"command_type": "move_work", "target_id": identifier}
    )
    with pytest.raises(WorkManagerError) as failure:
        command_target(request)
    assert failure.value.code is ErrorCode.INVALID_BULK_COMMAND
    request["expected_version"] = version
    result = command_target(request)
    assert (
        result is not None
        and result.kind is ResourceKind.WORK_ITEM
        and result.id == identifier
    )
