"""Exercise narrow collaborators and the transaction that composes them."""

from uuid import UUID, uuid4

import pytest

from work_manager import WorkManager
from work_manager.application.common import require_workspace
from work_manager.application.productivity import BoundStorage
from work_manager.core.shared import Workspace


def test_workspace_lookup_needs_only_workspace_reads(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    workspace = manager.get_workspace(scope)

    class WorkspaceLookup:
        def get_workspace(self, workspace_id: UUID) -> Workspace | None:
            return workspace if workspace_id == scope else None

    assert require_workspace(WorkspaceLookup(), scope) == workspace


def test_rollback_and_retry_share_one_transaction(manager: WorkManager) -> None:
    defaults = manager.initialize_storage().defaults
    scope = defaults.workspace_id
    events = manager.list_domain_events(scope).events
    history = manager.get_workspace_history_summary(scope)
    key = str(uuid4())

    def write(bound: WorkManager) -> tuple[UUID, UUID]:
        item = bound.create_work_item(
            {"title": "Cross-feature write"}, idempotency_key=key
        )
        assignment = bound.assign_work_item(
            scope, item.id, defaults.system_actor_id, idempotency_key=key
        )
        return item.id, assignment.id

    with pytest.raises(RuntimeError, match="abort after assignment"):
        with manager.storage.transaction(write=True) as repo:
            bound = WorkManager(BoundStorage(repo, writable=True))
            write(bound)
            assert bound.list_domain_events(scope).events != events
            raise RuntimeError("abort after assignment")

    assert manager.list_work_items(scope).total == 0
    assert manager.list_domain_events(scope).events == events
    assert manager.get_workspace_history_summary(scope) == history

    with manager.storage.transaction(write=True) as repo:
        first = write(WorkManager(BoundStorage(repo, writable=True)))
    committed = manager.list_domain_events(scope).events
    assert len(committed) == len(events) + 2
    assert write(manager) == first
    assert manager.list_domain_events(scope).events == committed
    assert manager.list_work_items(scope).total == 1
    assert manager.get_assignment(scope, first[1]).work_item_id == first[0]
    assert manager.check_history_integrity(scope).valid
