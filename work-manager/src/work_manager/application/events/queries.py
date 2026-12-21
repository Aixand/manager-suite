from dataclasses import dataclass
from typing import Annotated, TypeVar
from uuid import UUID

from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.common import require_workspace, resolve_caller
from work_manager.application.discovery.tokens import fingerprint
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.events.cursors import EventCursors
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import (
    EventContextStore,
    EventStore,
    Storage,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Text,
    validate,
)
from work_manager.application.visibility import ID, LIMIT, VISIBILITY, VisibilityInput
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.events import (
    DomainEvent,
    DomainEventPage,
    DomainEventType,
    EventFilter,
    EventStreamBoundaries,
)
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import ResourceKind, ResourceRef

CURSOR = TypeAdapter(Annotated[str, Field(min_length=1, max_length=4096)])
_SCAN_SIZE = 512
T = TypeVar("T")


@with_config(ConfigDict(extra="forbid", strict=True))
class EventFilterInput(TypedDict, total=False):
    event_types: Annotated[list[Text], Field(max_length=100)]
    subject_kinds: Annotated[list[Text], Field(max_length=64)]
    subject_ids: Annotated[list[Identifier], Field(max_length=64)]
    operation_ids: Annotated[list[Identifier], Field(max_length=64)]
    correlation_ids: Annotated[
        list[Annotated[Text, Field(max_length=512)]], Field(max_length=64)
    ]


_FILTER = TypeAdapter(EventFilterInput)


def _ordered(values: list[T]) -> tuple[T, ...]:
    return tuple(sorted(set(values), key=str))


def parse_event_filter(value: EventFilterInput | None) -> EventFilter:
    try:
        options = _FILTER.validate_python({} if value is None else value, strict=True)
        return EventFilter(
            _ordered(
                [DomainEventType(name) for name in options.get("event_types", [])]
            ),
            _ordered([ResourceKind(name) for name in options.get("subject_kinds", [])]),
            _ordered(options.get("subject_ids", [])),
            _ordered(options.get("operation_ids", [])),
            _ordered(options.get("correlation_ids", [])),
        )
    except ValueError as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_SUBSCRIPTION_FILTER,
            "Event filter contains unsupported values",
        ) from exc


def allow_subjects(view: DiscoveryView, filters: EventFilter) -> None:
    kinds = filters.subject_kinds or tuple(ResourceKind)
    if any(
        not any(view.visible(ResourceRef(kind, identifier)) for kind in kinds)
        for identifier in filters.subject_ids
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_SUBSCRIPTION_FILTER,
            "An event subject is unavailable in this workspace",
        )


def event_cursors(
    repo: EventContextStore, scope: UUID, ctx: CallerContext
) -> EventCursors:
    require_workspace(repo, scope)
    return EventCursors(
        scope, resolve_caller(repo, scope, ctx), repo.event_stream(scope)
    )


def filter_binding(filters: EventFilter, visibility: DiscoveryVisibility) -> str:
    return fingerprint(
        {"filter": structured_document(filters), "visibility": visibility.value}
    )


@dataclass(frozen=True, slots=True)
class EventScan:
    events: tuple[DomainEvent, ...]
    through: int
    has_more: bool


def scan_events(
    repo: EventStore,
    view: DiscoveryView,
    filters: EventFilter,
    start: int,
    end: int,
    limit: int,
) -> EventScan:
    through = repo.event_scan_window(view.scope, start, end, _SCAN_SIZE)
    entries = repo.scan_domain_events(view.scope, start, through, filters, _SCAN_SIZE)
    events: list[DomainEvent] = []
    last = start
    for entry in entries:
        if view.visible(entry.event.subject):
            if len(events) == limit:
                return EventScan(tuple(events), last, True)
            events.append(entry.event)
        last = entry.committed_sequence
    return EventScan(tuple(events), through, False)


@dataclass(slots=True)
class EventQueryOperations:
    _storage: Storage

    def get_event_stream_boundaries(
        self, workspace_id: UUID, context: CallerContext | None = None
    ) -> EventStreamBoundaries:
        scope = validate(ID, workspace_id)
        with self._storage.transaction() as repo:
            cursors = event_cursors(repo, scope, caller_context(context))
            stream = cursors.stream
            return EventStreamBoundaries(
                stream.generation,
                cursors.issue("checkpoint", stream.earliest_sequence),
                cursors.issue("checkpoint", stream.latest_sequence),
            )

    def get_domain_event(
        self,
        workspace_id: UUID,
        event_id: UUID,
        context: CallerContext | None = None,
        *,
        visibility: VisibilityInput = "available",
    ) -> DomainEvent:
        scope = validate(ID, workspace_id)
        identifier = validate(ID, event_id)
        mode = DiscoveryVisibility(validate(VISIBILITY, visibility))
        with self._storage.transaction() as repo:
            event_cursors(repo, scope, caller_context(context))
            view = DiscoveryView(repo, scope, mode)
            entry = repo.domain_event(scope, identifier)
            if entry is None or not view.visible(entry.event.subject):
                raise WorkManagerError(
                    ErrorCode.EVENT_NOT_FOUND, "Domain event is unavailable"
                )
            return entry.event

    def list_domain_events(
        self,
        workspace_id: UUID,
        context: CallerContext | None = None,
        *,
        filters: EventFilterInput | None = None,
        visibility: VisibilityInput = "available",
        cursor: str | None = None,
        limit: int = 50,
    ) -> DomainEventPage:
        scope = validate(ID, workspace_id)
        mode = DiscoveryVisibility(validate(VISIBILITY, visibility))
        options = parse_event_filter(filters)
        size = validate(LIMIT, limit)
        with self._storage.transaction() as repo:
            cursors = event_cursors(repo, scope, caller_context(context))
            view = DiscoveryView(repo, scope, mode)
            binding = filter_binding(options, mode)
            start, end = (
                cursors.stream.earliest_sequence,
                cursors.stream.latest_sequence,
            )
            if cursor is not None:
                decoded = cursors.decode(validate(CURSOR, cursor))
                start = decoded["start"]
                if decoded["purpose"] == "page" and decoded["binding"] == binding:
                    end = decoded["end"]
                elif decoded["purpose"] != "checkpoint":
                    raise WorkManagerError(
                        ErrorCode.INVALID_EVENT_CURSOR,
                        "Event cursor does not match this query",
                    )
            result = scan_events(repo, view, options, start, end, size)
            return DomainEventPage(
                result.events,
                cursors.issue("page", result.through, end=end, binding=binding)
                if result.through < end
                else None,
                result.has_more,
                cursors.issue("checkpoint", result.through),
            )

    def replay_domain_events(
        self,
        workspace_id: UUID,
        context: CallerContext | None = None,
        *,
        filters: EventFilterInput | None = None,
        visibility: VisibilityInput = "available",
        cursor: str | None = None,
        limit: int = 50,
    ) -> DomainEventPage:
        return self.list_domain_events(
            workspace_id,
            context,
            filters=filters,
            visibility=visibility,
            cursor=cursor,
            limit=limit,
        )
