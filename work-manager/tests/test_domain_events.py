from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application.validation import CallerContext
from work_manager.core.events import DomainEvent, DomainEventType, SubscriptionState
from work_manager.persistence.events import EventRepository


def test_event_schema_attribution_retry_and_rollback(
    manager: WorkManager, database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = manager.initialize_storage().defaults
    scope = defaults.workspace_id
    ctx: CallerContext = {"correlation_id": "external-operation-1"}
    item = manager.create_work_item({"title": "Do work"}, ctx, idempotency_key="retry")
    assert (
        manager.create_work_item({"title": "Do work"}, ctx, idempotency_key="retry")
        == item
    )
    (event,) = manager.list_domain_events(
        scope, filters={"subject_ids": [item.id]}
    ).events
    wire = TypeAdapter(DomainEvent)
    assert wire.validate_json(wire.dump_json(event)) == event
    assert event.event_type is DomainEventType.WORK_ITEM_CREATED
    assert event.resource_version == event.definition_revision == 1
    assert event.actor_id == defaults.system_actor_id
    assert event.correlation_id == "external-operation-1"
    assert event.operation_id == manager.list_activity(scope).items[0].operation_id

    publish = EventRepository.add_domain_event

    def fail_at_outbox(
        self: EventRepository, event: DomainEvent, activity_id: UUID | None = None
    ) -> None:
        publish(self, event, activity_id)
        raise RuntimeError("outbox aborted")

    monkeypatch.setattr(EventRepository, "add_domain_event", fail_at_outbox)
    with pytest.raises(RuntimeError, match="outbox aborted"):
        manager.create_work_item({"title": "Roll back"})
    assert manager.list_work_items(scope).total == 1
    assert len(manager.list_domain_events(scope).events) == 2
    with connect(database) as db:
        assert db.execute("SELECT COUNT(*) FROM event_outbox").fetchone() == (2,)
        assert db.execute("SELECT COUNT(*) FROM activity_events").fetchone() == (2,)


def test_subscription_delivery_restart_and_configuration(
    manager: WorkManager, database: Path
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    first = manager.create_work_item({"title": "First"})
    sub = manager.create_event_subscription(
        scope, "Changes", filters={"event_types": ["work_item.created"]}
    )
    assert manager.poll_event_subscription(scope, sub.id).events == ()
    second = manager.create_work_item({"title": "Second"})
    batch = manager.poll_event_subscription(scope, sub.id)
    assert [event.subject.id for event in batch.events] == [second.id]
    assert batch.acknowledgement is not None
    assert manager.get_subscription_position(scope, sub.id).version == 1

    with open_work_manager(database) as reopened:
        assert reopened.poll_event_subscription(scope, sub.id).events == batch.events
        with pytest.raises(WorkManagerError) as invalid:
            reopened.acknowledge_event_batch(scope, sub.id, batch.next_cursor)
        assert invalid.value.code is ErrorCode.INVALID_EVENT_ACKNOWLEDGEMENT
        position = reopened.acknowledge_event_batch(
            scope, sub.id, batch.acknowledgement
        )
        assert position.version == 2
        duplicate = reopened.acknowledge_event_batch(
            scope, sub.id, batch.acknowledgement
        )
        assert duplicate.version == position.version
        assert reopened.poll_event_subscription(scope, sub.id).events == ()

    paused = manager.pause_event_subscription(scope, sub.id, sub.version)
    third = manager.create_work_item({"title": "Third"})
    with pytest.raises(WorkManagerError) as inactive:
        manager.poll_event_subscription(scope, sub.id)
    assert inactive.value.code is ErrorCode.SUBSCRIPTION_INACTIVE
    resumed = manager.resume_event_subscription(scope, sub.id, paused.version)
    pending = manager.poll_event_subscription(scope, sub.id)
    assert [event.subject.id for event in pending.events] == [third.id]
    assert pending.acknowledgement is not None
    with pytest.raises(WorkManagerError) as policy:
        manager.update_event_subscription(scope, sub.id, resumed.version, filters={})
    assert policy.value.code is ErrorCode.INVALID_SUBSCRIPTION_FILTER
    updated = manager.update_event_subscription(
        scope, sub.id, resumed.version, filters={}, continuation="continue"
    )
    with pytest.raises(WorkManagerError) as changed:
        manager.acknowledge_event_batch(scope, sub.id, pending.acknowledgement)
    assert changed.value.code is ErrorCode.INVALID_EVENT_ACKNOWLEDGEMENT
    assert manager.poll_event_subscription(scope, sub.id).events == pending.events
    reset = manager.reset_subscription_position(
        scope, sub.id, updated.version, "earliest", "Rebuild the consumer index"
    )
    assert reset.version == 3
    assert first.id in {
        event.subject.id
        for event in manager.poll_event_subscription(scope, sub.id).events
    }
    current = manager.get_event_subscription(scope, sub.id)
    assert (
        manager.retire_event_subscription(scope, sub.id, current.version).state
        is SubscriptionState.RETIRED
    )
    with connect(database) as db:
        assert db.execute(
            "SELECT action FROM event_subscription_history ORDER BY sequence"
        ).fetchall() == [
            ("created",),
            ("paused",),
            ("active",),
            ("updated",),
            ("position_reset",),
            ("retired",),
        ]


def test_event_visibility_and_cursors(manager: WorkManager, database: Path) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    foreign = manager.create_workspace({"name": "Other"})
    hidden = manager.create_work_item({"title": "Hidden"})
    before = manager.get_event_stream_boundaries(scope)
    manager.archive_work_item(scope, hidden.id, hidden.version)
    assert (
        manager.list_domain_events(scope, filters={"subject_ids": [hidden.id]}).events
        == ()
    )
    history = manager.replay_domain_events(scope, visibility="historical", limit=1)
    assert history.next_cursor is not None
    for cursor in (history.next_cursor, history.next_cursor[:-10]):
        with pytest.raises(WorkManagerError) as invalid:
            manager.list_domain_events(scope, cursor=cursor)
        assert invalid.value.code is ErrorCode.INVALID_EVENT_CURSOR
    with pytest.raises(WorkManagerError) as scoped:
        manager.list_domain_events(foreign.id, cursor=before.earliest_cursor)
    assert scoped.value.code is ErrorCode.INVALID_EVENT_CURSOR
    with pytest.raises(WorkManagerError) as invalid_filter:
        manager.create_event_subscription(
            scope, "Invalid", filters={"event_types": ["not.public"]}
        )
    assert invalid_filter.value.code is ErrorCode.INVALID_SUBSCRIPTION_FILTER
    with pytest.raises(WorkManagerError) as hidden_filter:
        manager.create_event_subscription(
            scope, "Unavailable", filters={"subject_ids": [hidden.id]}
        )
    assert hidden_filter.value.code is ErrorCode.INVALID_SUBSCRIPTION_FILTER

    with connect(database) as db:
        db.execute("UPDATE event_stream SET earliest_sequence = 1")
    with pytest.raises(WorkManagerError) as expired:
        manager.replay_domain_events(scope, cursor=before.earliest_cursor)
    assert expired.value.code is ErrorCode.EVENT_CURSOR_EXPIRED
    with connect(database) as db:
        db.execute("UPDATE event_stream SET generation = ?", (uuid4().hex,))
    with pytest.raises(WorkManagerError) as incompatible:
        manager.replay_domain_events(scope, cursor=before.latest_cursor)
    assert incompatible.value.code is ErrorCode.EVENT_STREAM_GENERATION_MISMATCH


def test_concurrent_writers_do_not_skip_committed_events(
    database: Path, manager: WorkManager
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    sub = manager.create_event_subscription(scope, "Concurrent")
    start = Barrier(4)

    def create(index: int) -> None:
        with open_work_manager(database) as writer:
            start.wait(timeout=5)
            writer.create_work_item({"title": f"Item {index}"})

    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(create, range(4)))
    delivered: list[UUID] = []
    for _ in range(4):
        batch = manager.poll_event_subscription(scope, sub.id, limit=1)
        (event,) = batch.events
        delivered.append(event.event_id)
        assert batch.acknowledgement is not None
        manager.acknowledge_event_batch(scope, sub.id, batch.acknowledgement)
    assert len(set(delivered)) == 4
    assert manager.poll_event_subscription(scope, sub.id).events == ()
    assert delivered == [
        event.event_id
        for event in manager.list_domain_events(
            scope, filters={"event_types": ["work_item.created"]}
        ).events
    ]


def test_acknowledgement_rechecks_subject_visibility(manager: WorkManager) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    subscription = manager.create_event_subscription(scope, "Visible changes")
    item = manager.create_work_item({"title": "Temporary visibility"})
    issued = manager.poll_event_subscription(scope, subscription.id)
    assert issued.acknowledgement is not None and len(issued.events) == 1
    manager.archive_work_item(scope, item.id, item.version)
    with pytest.raises(WorkManagerError) as lost_visibility:
        manager.acknowledge_event_batch(scope, subscription.id, issued.acknowledgement)
    assert lost_visibility.value.code is ErrorCode.EVENT_ACKNOWLEDGEMENT_CONFLICT
    assert manager.get_subscription_position(scope, subscription.id).version == 1
    assert manager.poll_event_subscription(scope, subscription.id).events == ()


@settings(max_examples=12, deadline=None)
@given(st.integers(min_value=0, max_value=8), st.integers(min_value=1, max_value=4))
def test_cursor_progression_preserves_every_matching_event(
    total: int, limit: int
) -> None:
    with (
        TemporaryDirectory() as root,
        open_work_manager(Path(root) / "events.db") as manager,
    ):
        scope = manager.initialize_storage().defaults.workspace_id
        subscription = manager.create_event_subscription(
            scope, "Cursor property", filters={"event_types": ["work_item.created"]}
        )
        expected = [
            manager.create_work_item({"title": f"Work {index}"}).id
            for index in range(total)
        ]
        observed: list[UUID] = []
        while (
            batch := manager.poll_event_subscription(
                scope, subscription.id, limit=limit
            )
        ).events:
            assert (
                manager.poll_event_subscription(
                    scope, subscription.id, limit=limit
                ).events
                == batch.events
            )
            observed.extend(event.subject.id for event in batch.events)
            assert batch.acknowledgement is not None
            manager.acknowledge_event_batch(
                scope, subscription.id, batch.acknowledgement
            )
        assert observed == expected


def test_event_services_share_bound_transaction(manager: WorkManager) -> None:
    from work_manager.application.events.queries import EventQueryOperations
    from work_manager.application.events.subscriptions import (
        EventSubscriptionOperations,
    )
    from work_manager.application.productivity import BoundStorage

    scope = manager.initialize_storage().defaults.workspace_id
    with manager.storage.transaction(write=True) as repo:
        bound = BoundStorage(repo, writable=True)
        service = EventSubscriptionOperations(bound)
        subscription = service.create_event_subscription(scope, "Direct")
        assert (
            WorkManager(bound).get_event_subscription(scope, subscription.id)
            == subscription
        )
        page = EventQueryOperations(bound).list_domain_events(scope)
        assert page.events == WorkManager(bound).list_domain_events(scope).events
        assert (
            not WorkManager(bound)
            .replay_domain_events(scope, cursor=page.position_cursor)
            .events
        )
    assert manager.get_event_subscription(scope, subscription.id) == subscription
