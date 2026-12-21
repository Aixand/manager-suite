from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext
from work_manager.application.visibility import VisibilityInput
from work_manager.core.events import EventSubscription
from work_manager.interfaces.execution import AuthorizedApplication
from work_manager.interfaces.requests import (
    AcknowledgeInput,
    ChangeSubscription,
    EventQuery,
    PollInput,
    ResetSubscription,
    SubscribeInput,
    VersionInput,
)
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    VERSION_HEADER,
    Caller,
    expected_version,
    set_etag,
)

router = APIRouter(
    prefix="/workspaces/{workspace_id}", tags=["Events"], responses=ERROR_RESPONSES
)
_SUBSCRIPTIONS = "/event-subscriptions"
_SUBSCRIPTION = _SUBSCRIPTIONS + "/{subscription_id}"
_EVENTS = frozenset({Capability.EVENTS_READ})
_MANAGE = frozenset({Capability.EVENTS_MANAGE})
_QUERY_LIMIT = Annotated[int | None, Query(ge=1, le=100)]


def _allow_visibility(
    operation: AuthorizedApplication, visibility: VisibilityInput | None
) -> None:
    if visibility not in (None, "available"):
        operation.require(Capability.HISTORY_READ)


def _read_subscription(
    operation: AuthorizedApplication,
    scope: UUID,
    identifier: UUID,
) -> EventSubscription:
    current = operation.manager.get_event_subscription(
        scope, identifier, operation.context
    )
    if current.visibility != "available":
        operation.require(Capability.HISTORY_READ)
    return current


@router.get("/events", operation_id="list_domain_events")
def list_domain_events(
    workspace_id: UUID,
    caller: Caller,
    limit: _QUERY_LIMIT = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    visibility: VisibilityInput = "available",
) -> schema.DomainEventPage:
    """List committed, visible events in order using opaque workspace-bound cursors."""
    with caller.workspace(workspace_id, _EVENTS) as operation:
        _allow_visibility(operation, visibility)
        return operation.manager.list_domain_events(
            workspace_id,
            operation.context,
            cursor=cursor,
            visibility=visibility,
            limit=caller.page_size(limit),
        )


@router.post("/events/replay", operation_id="replay_domain_events")
def replay_domain_events(
    workspace_id: UUID,
    command: EventQuery,
    caller: Caller,
) -> schema.DomainEventPage:
    """Replay committed events with the supplied filter and checkpoint."""
    with caller.workspace(workspace_id, _EVENTS) as operation:
        _allow_visibility(operation, command.visibility)
        return operation.manager.replay_domain_events(
            workspace_id,
            operation.context,
            filters=command.filters,
            cursor=command.cursor,
            visibility=command.visibility,
            limit=caller.page_size(command.limit),
        )


@router.get("/events/boundaries", operation_id="get_event_stream_boundaries")
def event_stream_boundaries(
    workspace_id: UUID, caller: Caller
) -> schema.EventStreamBoundaries:
    with caller.workspace(workspace_id, _EVENTS) as operation:
        return operation.manager.get_event_stream_boundaries(
            workspace_id, operation.context
        )


@router.get("/events/{event_id}", operation_id="get_domain_event")
def get_domain_event(
    workspace_id: UUID,
    event_id: UUID,
    caller: Caller,
    visibility: VisibilityInput = "available",
) -> schema.DomainEvent:
    with caller.workspace(workspace_id, _EVENTS) as operation:
        _allow_visibility(operation, visibility)
        return operation.manager.get_domain_event(
            workspace_id,
            event_id,
            operation.context,
            visibility=visibility,
        )


@router.get(_SUBSCRIPTIONS, operation_id="list_event_subscriptions")
def list_event_subscriptions(
    workspace_id: UUID,
    caller: Caller,
    state: Literal["active", "paused", "retired"] | None = None,
    include_historical: bool = False,
    limit: _QUERY_LIMIT = None,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
) -> tuple[schema.EventSubscription, ...]:
    with caller.workspace(workspace_id, _EVENTS) as operation:
        if include_historical:
            operation.require(Capability.HISTORY_READ)
        return operation.manager.list_event_subscriptions(
            workspace_id,
            operation.context,
            state=state,
            limit=caller.page_size(limit),
            offset=offset,
            available_only=not include_historical,
        )


@router.post(_SUBSCRIPTIONS, operation_id="create_event_subscription", status_code=201)
def create_event_subscription(
    workspace_id: UUID,
    command: SubscribeInput,
    caller: Caller,
    response: Response,
) -> schema.EventSubscription:
    """Create a durable subscription at an explicit start or the current stream head."""
    with caller.workspace(workspace_id, _MANAGE, write=True) as operation:
        _allow_visibility(operation, command.visibility)
        result = operation.manager.create_event_subscription(
            workspace_id,
            command.name,
            operation.context,
            filters=command.filters,
            visibility=command.visibility,
            start=command.start,
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/event-subscriptions/{result.id}"
    )
    return result


@router.get(_SUBSCRIPTION, operation_id="get_event_subscription")
def get_event_subscription(
    workspace_id: UUID,
    subscription_id: UUID,
    caller: Caller,
    response: Response,
) -> schema.EventSubscription:
    with caller.workspace(workspace_id, _EVENTS) as operation:
        result = _read_subscription(operation, workspace_id, subscription_id)
    set_etag(response, result.version)
    return result


@router.patch(_SUBSCRIPTION, operation_id="update_event_subscription")
def update_event_subscription(
    workspace_id: UUID,
    subscription_id: UUID,
    command: ChangeSubscription,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.EventSubscription:
    with caller.workspace(workspace_id, _MANAGE, write=True) as operation:
        _read_subscription(operation, workspace_id, subscription_id)
        _allow_visibility(operation, command.visibility)
        result = operation.manager.update_event_subscription(
            workspace_id,
            subscription_id,
            expected_version(request, if_match, command.expected_version),
            operation.context,
            name=command.name,
            filters=command.filters,
            visibility=command.visibility,
            continuation=command.continuation,
            start=command.start,
        )
    set_etag(response, result.version)
    return result


@router.get(_SUBSCRIPTION + "/position", operation_id="get_subscription_position")
def get_subscription_position(
    workspace_id: UUID,
    subscription_id: UUID,
    caller: Caller,
) -> schema.EventConsumerPosition:
    with caller.workspace(workspace_id, _EVENTS) as operation:
        _read_subscription(operation, workspace_id, subscription_id)
        return operation.manager.get_subscription_position(
            workspace_id,
            subscription_id,
            operation.context,
        )


@router.post(
    _SUBSCRIPTION + "/position/reset", operation_id="reset_subscription_position"
)
def reset_subscription_position(
    workspace_id: UUID,
    subscription_id: UUID,
    command: ResetSubscription,
    caller: Caller,
    request: Request,
    if_match: VERSION_HEADER = None,
) -> schema.EventConsumerPosition:
    with caller.workspace(workspace_id, _MANAGE, write=True) as operation:
        _read_subscription(operation, workspace_id, subscription_id)
        return operation.manager.reset_subscription_position(
            workspace_id,
            subscription_id,
            expected_version(request, if_match, command.expected_version),
            command.start,
            command.reason,
            operation.context,
        )


@router.post(_SUBSCRIPTION + "/poll", operation_id="poll_event_subscription")
def poll_event_subscription(
    workspace_id: UUID,
    subscription_id: UUID,
    caller: Caller,
    command: PollInput | None = None,
) -> schema.EventConsumptionBatch:
    """Return an at-least-once batch without advancing the durable position."""
    with caller.workspace(workspace_id, _EVENTS) as operation:
        _read_subscription(operation, workspace_id, subscription_id)
        return operation.manager.poll_event_subscription(
            workspace_id,
            subscription_id,
            operation.context,
            limit=caller.page_size(command.limit if command is not None else None),
        )


@router.post(_SUBSCRIPTION + "/acknowledge", operation_id="acknowledge_event_batch")
def acknowledge_event_batch(
    workspace_id: UUID,
    subscription_id: UUID,
    command: AcknowledgeInput,
    caller: Caller,
) -> schema.EventConsumerPosition:
    """Advance the durable position with an explicit server-issued acknowledgement."""
    with caller.workspace(workspace_id, _EVENTS, write=True) as operation:
        _read_subscription(operation, workspace_id, subscription_id)
        return operation.manager.acknowledge_event_batch(
            workspace_id,
            subscription_id,
            command.acknowledgement,
            operation.context,
        )


def _register_state(
    action: str,
    method: Callable[[WorkManager, UUID, UUID, int, CallerContext], EventSubscription],
) -> None:
    def change(
        workspace_id: UUID,
        subscription_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.EventSubscription:
        with caller.workspace(workspace_id, _MANAGE, write=True) as operation:
            _read_subscription(operation, workspace_id, subscription_id)
            result = method(
                operation.manager,
                workspace_id,
                subscription_id,
                expected_version(
                    request, if_match, command.expected_version if command else None
                ),
                operation.context,
            )
        set_etag(response, result.version)
        return result

    router.add_api_route(
        _SUBSCRIPTION + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_event_subscription",
    )


_register_state("pause", WorkManager.pause_event_subscription)
_register_state("resume", WorkManager.resume_event_subscription)
_register_state("retire", WorkManager.retire_event_subscription)
