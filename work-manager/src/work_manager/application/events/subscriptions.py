from dataclasses import dataclass, replace
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, TypeAdapter

from work_manager.application.discovery.tokens import fingerprint
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.events.cursors import EventCursors
from work_manager.application.events.queries import (
    CURSOR,
    EventFilterInput,
    allow_subjects,
    event_cursors,
    parse_event_filter,
    scan_events,
)
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import EventStore, Storage
from work_manager.application.validation import (
    CallerContext,
    Name,
    Text,
    Version,
    validate,
)
from work_manager.application.visibility import ID, LIMIT, VISIBILITY, VisibilityInput
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.events import (
    DomainEvent,
    EventConsumerPosition,
    EventConsumptionBatch,
    EventSubscription,
    StoredConsumerPosition,
    SubscriptionAuditEntry,
    SubscriptionState,
)
from work_manager.core.shared import new_id, utc_now

_NAME = TypeAdapter(Name)
_VERSION = TypeAdapter(Version)
_OFFSET = TypeAdapter(Annotated[int, Field(ge=0, le=2**63 - 1)])
_STATE = TypeAdapter(Literal["active", "paused", "retired"])
_CONTINUATION = TypeAdapter(Literal["continue", "reset"])
_BOOLEAN = TypeAdapter(bool)
_REASON = TypeAdapter(Annotated[Text, Field(min_length=1, max_length=4000)])


def _subscription(repo: EventStore, scope: UUID, identifier: UUID) -> EventSubscription:
    subscription = repo.event_subscription(scope, identifier)
    if subscription is None:
        raise WorkManagerError(
            ErrorCode.SUBSCRIPTION_NOT_FOUND, "Event subscription is unavailable"
        )
    return subscription


def _editable(subscription: EventSubscription, expected: int) -> None:
    if expected != subscription.version:
        raise WorkManagerError(
            ErrorCode.SUBSCRIPTION_VERSION_CONFLICT,
            "Subscription configuration has changed",
        )
    if subscription.state is SubscriptionState.RETIRED:
        raise WorkManagerError(
            ErrorCode.SUBSCRIPTION_INACTIVE, "Event subscription is retired"
        )


def _active(subscription: EventSubscription) -> None:
    if subscription.state is not SubscriptionState.ACTIVE:
        raise WorkManagerError(
            ErrorCode.SUBSCRIPTION_INACTIVE, "Event subscription is inactive"
        )


def _binding(subscription: EventSubscription) -> str:
    # The revision pins the filter and visibility policy, including changes back
    # to an earlier configuration. Each position reset creates a new revision.
    return f"{subscription.id}:{subscription.version}"


def _position(
    cursors: EventCursors,
    subscription: EventSubscription,
    position: StoredConsumerPosition,
) -> EventConsumerPosition:
    return EventConsumerPosition(
        subscription.id,
        cursors.stream.generation,
        cursors.issue(
            "subscription",
            position.acknowledged_sequence,
            binding=_binding(subscription),
        ),
        position.version,
    )


def _audit(
    repo: EventStore,
    subscription: EventSubscription,
    position: StoredConsumerPosition,
    actor: UUID,
    action: str,
    reason: str | None,
) -> None:
    repo.record_subscription_change(
        SubscriptionAuditEntry(
            subscription,
            actor,
            subscription.updated_at,
            action,
            reason,
            position.acknowledged_sequence,
            position.version,
        )
    )


def _save_config(repo: EventStore, value: EventSubscription) -> EventSubscription:
    updated = replace(value, version=value.version + 1, updated_at=utc_now())
    if not repo.save_event_subscription(updated, value.version):
        raise WorkManagerError(
            ErrorCode.SUBSCRIPTION_VERSION_CONFLICT,
            "Subscription configuration has changed",
        )
    return updated


def _move_position(
    repo: EventStore, current: StoredConsumerPosition, sequence: int
) -> StoredConsumerPosition:
    updated = replace(
        current, acknowledged_sequence=sequence, version=current.version + 1
    )
    if not repo.save_event_position(updated, current.version):
        raise WorkManagerError(
            ErrorCode.EVENT_ACKNOWLEDGEMENT_CONFLICT,
            "Subscription position has changed",
        )
    return updated


def _reset_reason(reason: str | None) -> str:
    if reason is None or not reason.strip():
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "A reason is required to reset the subscription position",
        )
    return validate(_REASON, reason.strip())


def _delivery(events: tuple[DomainEvent, ...]) -> str:
    return fingerprint({"events": [str(event.event_id) for event in events]})


@dataclass(slots=True)
class EventSubscriptionOperations:
    _storage: Storage

    def create_event_subscription(
        self,
        workspace_id: UUID,
        name: str,
        context: CallerContext | None = None,
        *,
        filters: EventFilterInput | None = None,
        visibility: VisibilityInput = "available",
        start: str = "latest",
    ) -> EventSubscription:
        scope = validate(ID, workspace_id)
        title = validate(_NAME, name)
        mode = DiscoveryVisibility(validate(VISIBILITY, visibility))
        options = parse_event_filter(filters)
        checkpoint = validate(CURSOR, start)
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            cursors = event_cursors(repo, scope, ctx)
            allow_subjects(DiscoveryView(repo, scope, mode), options)
            now = utc_now()
            value = EventSubscription(
                new_id(),
                scope,
                title,
                options,
                mode,
                SubscriptionState.ACTIVE,
                cursors.actor,
                now,
                now,
                1,
            )
            position = StoredConsumerPosition(
                value.id, cursors.checkpoint(checkpoint), 1
            )
            repo.add_event_subscription(value, position)
            _audit(repo, value, position, cursors.actor, "created", ctx.get("reason"))
            return value

    def get_event_subscription(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        context: CallerContext | None = None,
    ) -> EventSubscription:
        scope = validate(ID, workspace_id)
        identifier = validate(ID, subscription_id)
        with self._storage.transaction() as repo:
            event_cursors(repo, scope, caller_context(context))
            return _subscription(repo, scope, identifier)

    def list_event_subscriptions(
        self,
        workspace_id: UUID,
        context: CallerContext | None = None,
        *,
        state: Literal["active", "paused", "retired"] | None = None,
        limit: int = 50,
        offset: int = 0,
        available_only: bool = False,
    ) -> tuple[EventSubscription, ...]:
        scope = validate(ID, workspace_id)
        mode = SubscriptionState(validate(_STATE, state)) if state is not None else None
        size, skip = validate(LIMIT, limit), validate(_OFFSET, offset)
        available = validate(_BOOLEAN, available_only)
        with self._storage.transaction() as repo:
            event_cursors(repo, scope, caller_context(context))
            return repo.event_subscriptions(
                scope, mode, size, skip, available_only=available
            )

    def update_event_subscription(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        name: str | None = None,
        filters: EventFilterInput | None = None,
        visibility: VisibilityInput | None = None,
        continuation: Literal["continue", "reset"] | None = None,
        start: str | None = None,
    ) -> EventSubscription:
        scope = validate(ID, workspace_id)
        identifier = validate(ID, subscription_id)
        expected = validate(_VERSION, expected_version)
        title = validate(_NAME, name) if name is not None else None
        mode = (
            DiscoveryVisibility(validate(VISIBILITY, visibility))
            if visibility is not None
            else None
        )
        options = parse_event_filter(filters) if filters is not None else None
        policy = (
            validate(_CONTINUATION, continuation) if continuation is not None else None
        )
        if (policy == "reset") != (start is not None):
            raise WorkManagerError(
                ErrorCode.INVALID_EVENT_CURSOR,
                "A filter reset requires an explicit starting position",
            )
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            cursors = event_cursors(repo, scope, ctx)
            current = _subscription(repo, scope, identifier)
            _editable(current, expected)
            proposed = replace(
                current,
                name=title or current.name,
                filter=options or current.filter,
                visibility=mode or current.visibility,
            )
            changed = (proposed.filter, proposed.visibility) != (
                current.filter,
                current.visibility,
            )
            if changed:
                if policy is None:
                    raise WorkManagerError(
                        ErrorCode.INVALID_SUBSCRIPTION_FILTER,
                        "Filter and visibility changes require a continuation policy",
                    )
                allow_subjects(
                    DiscoveryView(repo, scope, proposed.visibility), proposed.filter
                )
            if proposed == current and start is None:
                return current
            position = repo.event_position(current.id)
            reason = ctx.get("reason")
            if start is not None:
                reason = _reset_reason(reason)
                sequence = cursors.checkpoint(
                    validate(CURSOR, start), subscription_binding=_binding(current)
                )
                position = _move_position(repo, position, sequence)
            updated = _save_config(repo, proposed)
            _audit(
                repo,
                updated,
                position,
                cursors.actor,
                "updated_and_reset" if start is not None else "updated",
                reason,
            )
            return updated

    def _set_event_subscription_state(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        state: SubscriptionState,
    ) -> EventSubscription:
        scope = validate(ID, workspace_id)
        identifier = validate(ID, subscription_id)
        expected = validate(_VERSION, expected_version)
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            cursors = event_cursors(repo, scope, ctx)
            current = _subscription(repo, scope, identifier)
            if current.version == expected and current.state is state:
                return current
            _editable(current, expected)
            updated = _save_config(repo, replace(current, state=state))
            _audit(
                repo,
                updated,
                repo.event_position(current.id),
                cursors.actor,
                state.value,
                ctx.get("reason"),
            )
            return updated

    def pause_event_subscription(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> EventSubscription:
        return self._set_event_subscription_state(
            workspace_id,
            subscription_id,
            expected_version,
            context,
            SubscriptionState.PAUSED,
        )

    def resume_event_subscription(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> EventSubscription:
        return self._set_event_subscription_state(
            workspace_id,
            subscription_id,
            expected_version,
            context,
            SubscriptionState.ACTIVE,
        )

    def retire_event_subscription(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> EventSubscription:
        return self._set_event_subscription_state(
            workspace_id,
            subscription_id,
            expected_version,
            context,
            SubscriptionState.RETIRED,
        )

    def get_subscription_position(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        context: CallerContext | None = None,
    ) -> EventConsumerPosition:
        scope = validate(ID, workspace_id)
        identifier = validate(ID, subscription_id)
        with self._storage.transaction() as repo:
            cursors = event_cursors(repo, scope, caller_context(context))
            value = _subscription(repo, scope, identifier)
            return _position(cursors, value, repo.event_position(value.id))

    def reset_subscription_position(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        expected_version: int,
        start: str,
        reason: str,
        context: CallerContext | None = None,
    ) -> EventConsumerPosition:
        scope = validate(ID, workspace_id)
        identifier = validate(ID, subscription_id)
        expected = validate(_VERSION, expected_version)
        checkpoint = validate(CURSOR, start)
        why = _reset_reason(reason)
        with self._storage.transaction(write=True) as repo:
            cursors = event_cursors(repo, scope, caller_context(context))
            current = _subscription(repo, scope, identifier)
            _editable(current, expected)
            sequence = cursors.checkpoint(
                checkpoint, subscription_binding=_binding(current)
            )
            position = _move_position(repo, repo.event_position(current.id), sequence)
            updated = _save_config(repo, current)
            _audit(repo, updated, position, cursors.actor, "position_reset", why)
            return _position(cursors, updated, position)

    def poll_event_subscription(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        context: CallerContext | None = None,
        *,
        limit: int = 50,
    ) -> EventConsumptionBatch:
        scope = validate(ID, workspace_id)
        identifier = validate(ID, subscription_id)
        size = validate(LIMIT, limit)
        with self._storage.transaction() as repo:
            cursors = event_cursors(repo, scope, caller_context(context))
            value = _subscription(repo, scope, identifier)
            _active(value)
            start = repo.event_position(value.id).acknowledged_sequence
            cursors.require_retained(start)
            view = DiscoveryView(repo, scope, value.visibility)
            result = scan_events(
                repo, view, value.filter, start, cursors.stream.latest_sequence, size
            )
            binding = _binding(value)
            return EventConsumptionBatch(
                value.id,
                value.version,
                result.events,
                cursors.issue("subscription", start, binding=binding),
                cursors.issue("subscription", result.through, binding=binding),
                cursors.issue(
                    "acknowledgement",
                    start,
                    end=result.through,
                    binding=binding,
                    delivery_digest=_delivery(result.events),
                )
                if result.through > start
                else None,
                result.has_more,
            )

    def acknowledge_event_batch(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        acknowledgement: str,
        context: CallerContext | None = None,
    ) -> EventConsumerPosition:
        scope = validate(ID, workspace_id)
        identifier = validate(ID, subscription_id)
        token = validate(CURSOR, acknowledgement)
        with self._storage.transaction(write=True) as repo:
            cursors = event_cursors(repo, scope, caller_context(context))
            value = _subscription(repo, scope, identifier)
            _active(value)
            issued = cursors.decode(token, acknowledgement=True)
            if issued["purpose"] != "acknowledgement" or issued["binding"] != _binding(
                value
            ):
                raise WorkManagerError(
                    ErrorCode.INVALID_EVENT_ACKNOWLEDGEMENT,
                    "Acknowledgement does not match the subscription configuration",
                )
            position = repo.event_position(value.id)
            start, end = issued["start"], issued["end"]
            if end <= position.acknowledged_sequence:
                return _position(cursors, value, position)
            if start != position.acknowledged_sequence:
                raise WorkManagerError(
                    ErrorCode.EVENT_ACKNOWLEDGEMENT_CONFLICT,
                    "Acknowledgement does not start at the current position",
                )
            view = DiscoveryView(repo, scope, value.visibility)
            result = scan_events(repo, view, value.filter, start, end, 100)
            if (
                result.through != end
                or _delivery(result.events) != issued["delivery_digest"]
            ):
                raise WorkManagerError(
                    ErrorCode.EVENT_ACKNOWLEDGEMENT_CONFLICT,
                    "Event visibility changed. Poll again before acknowledging",
                )
            return _position(cursors, value, _move_position(repo, position, end))
