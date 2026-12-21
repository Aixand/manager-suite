"""Synchronous typed access to a Work Manager REST installation."""

from collections.abc import Iterator
from functools import cached_property
from types import TracebackType
from typing import TYPE_CHECKING, Annotated, Literal, Self
from uuid import UUID

import httpx
from pydantic import Field, SecretStr, TypeAdapter

from work_manager import schema
from work_manager.application.bulk.contracts import BulkOperationRequest
from work_manager.application.bulk.models import BulkOperationInput
from work_manager.application.discovery.context_models import ContextRequest
from work_manager.application.intake.validation import QuickCapture
from work_manager.application.portability.validation import ImportResult
from work_manager.application.validation import (
    CreateWorkItem,
    CreateWorkspace,
    WorkItemPatch,
    WorkItemQueryInput,
    WorkspacePatch,
)
from work_manager.application.visibility import VisibilityInput
from work_manager.interfaces.client_transport import (
    Transport as _Transport,
)
from work_manager.interfaces.client_transport import (
    request_document as _input,
)
from work_manager.interfaces.client_transport import (
    resource_path as _resource_path,
)
from work_manager.interfaces.client_transport import (
    workspace_path as _workspace_path,
)
from work_manager.interfaces.contracts import RemoteError as RemoteError
from work_manager.interfaces.requests import (
    AcknowledgeInput,
    AggregateRequest,
    ChangeSubscription,
    CompareHistory,
    EventQuery,
    ExportRequest,
    ImportExecution,
    ImportPreview,
    ImportRequest,
    MoveInput,
    PatchInput,
    PollInput,
    QueryRequest,
    ReopenInput,
    ResetSubscription,
    RestoreRevision,
    SearchRequest,
    SubscribeInput,
    TransitionInput,
    WorkspacePage,
)
from work_manager.interfaces.sdk.coordination import Dependencies, Organization
from work_manager.interfaces.sdk.knowledge import Knowledge
from work_manager.interfaces.sdk.labels import Labels
from work_manager.interfaces.sdk.lifecycle import Lifecycle
from work_manager.interfaces.sdk.outcomes import Outcomes
from work_manager.interfaces.sdk.productivity import (
    Recurrences,
    SavedViews,
    Templates,
)
from work_manager.interfaces.sdk.reporting import Reports
from work_manager.interfaces.sdk.work_details import Accountability, Planning

if TYPE_CHECKING:
    from work_manager.interfaces.rest_client import RESTOperations

_CREATE = TypeAdapter(CreateWorkItem)
_CAPTURE = TypeAdapter(QuickCapture)
_CREATE_WORKSPACE = TypeAdapter(CreateWorkspace)
_WORK_QUERY = TypeAdapter(WorkItemQueryInput)
_QUERY = TypeAdapter(QueryRequest)
_SEARCH = TypeAdapter(SearchRequest)
_AGGREGATE = TypeAdapter(AggregateRequest)
_CONTEXT = TypeAdapter(ContextRequest)
_BULK = TypeAdapter(
    Annotated[
        BulkOperationInput | BulkOperationRequest, Field(union_mode="left_to_right")
    ]
)
_WORKSPACES = TypeAdapter(WorkspacePage)
_WORKSPACE = TypeAdapter(schema.Workspace)
_ITEM = TypeAdapter(schema.WorkItem)
_ITEMS = TypeAdapter(schema.WorkItemPage)
_QUERY_PAGE = TypeAdapter(schema.QueryPage)
_QUERY_CAPABILITIES = TypeAdapter(schema.QueryCapabilities)
_SEARCH_PAGE = TypeAdapter(schema.SearchPage)
_AGGREGATION = TypeAdapter(schema.QueryAggregation)
_CONTEXT_PACKAGE = TypeAdapter(schema.ContextPackage)
_BULK_PREVIEW = TypeAdapter(schema.BulkPreview)
_BULK_RESULT = TypeAdapter(schema.BulkOperationResult)
_EVENT_PAGE = TypeAdapter(schema.DomainEventPage)
_EVENT = TypeAdapter(schema.DomainEvent)
_EVENT_BOUNDS = TypeAdapter(schema.EventStreamBoundaries)
_SUBSCRIPTION = TypeAdapter(schema.EventSubscription)
_SUBSCRIPTIONS = TypeAdapter(tuple[schema.EventSubscription, ...])
_SUBSCRIPTION_ACTION = TypeAdapter(Literal["pause", "resume", "retire"])
_WORK_AVAILABILITY = TypeAdapter(Literal["archive", "unarchive", "restore"])
_WORKSPACE_AVAILABILITY = TypeAdapter(Literal["archive", "unarchive"])
_BATCH = TypeAdapter(schema.EventConsumptionBatch)
_POSITION = TypeAdapter(schema.EventConsumerPosition)
_PACKAGE = TypeAdapter(schema.PortabilityPackage)
_MANIFEST = TypeAdapter(schema.ExportManifest)
_IMPORT_PREVIEW = TypeAdapter(ImportPreview)
_IMPORT_RESULT = TypeAdapter(ImportResult)
_REVISION = TypeAdapter(schema.Revision)
_COMPARISON = TypeAdapter(schema.RevisionComparison)
_COMPARE_HISTORY = TypeAdapter(CompareHistory)
_RESTORATION_PREVIEW = TypeAdapter(schema.RestorationPreview)


class WorkManagerClient:
    """Reuse one authenticated HTTP connection pool across requests."""

    def __init__(
        self,
        base_url: str,
        credential: str | SecretStr,
        *,
        timeout: float | httpx.Timeout = 30.0,
        maximum_response_bytes: int = 64 * 1024 * 1024,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._transport = _Transport(
            base_url,
            credential,
            timeout=timeout,
            maximum_response_bytes=maximum_response_bytes,
            transport=transport,
        )
        self.work = WorkItems(self._transport)
        self.events = Events(self._transport)
        self.knowledge = Knowledge(self._transport)
        self.outcomes = Outcomes(self._transport)
        self.templates = Templates(self._transport)
        self.recurrences = Recurrences(self._transport)
        self.saved_views = SavedViews(self._transport)
        self.accountability = Accountability(self._transport)
        self.planning = Planning(self._transport)
        self.reports = Reports(self._transport)
        self.lifecycle = Lifecycle(self._transport)
        self.labels = Labels(self._transport)
        self.organization = Organization(self._transport)
        self.dependencies = Dependencies(self._transport)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._transport.close()

    @cached_property
    def rest(self) -> "RESTOperations":
        """Use typed methods named after the published OpenAPI operations."""
        from work_manager.interfaces.rest_client import RESTOperations

        return RESTOperations(self._transport)

    def get_revision(self, workspace_id: UUID, revision_id: UUID) -> schema.Revision:
        return self._transport.send(
            "GET",
            _resource_path(workspace_id, "history/revisions", revision_id),
            _REVISION,
        )

    def compare_revisions(
        self, workspace_id: UUID, request: CompareHistory
    ) -> schema.RevisionComparison:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/history/compare",
            _COMPARISON,
            document=_input(_COMPARE_HISTORY, request),
        )

    def preview_restoration(
        self, workspace_id: UUID, revision_id: UUID
    ) -> schema.RestorationPreview:
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "history/revisions", revision_id)
            + "/restoration/preview",
            _RESTORATION_PREVIEW,
        )

    def restore_revision(
        self,
        workspace_id: UUID,
        revision_id: UUID,
        request: RestoreRevision,
        *,
        correlation_id: str | None = None,
    ) -> schema.Revision:
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "history/revisions", revision_id)
            + "/restoration",
            _REVISION,
            document=request.model_dump(mode="json"),
            correlation_id=correlation_id,
        )

    def list_workspaces(
        self, *, limit: int | None = None, offset: int = 0
    ) -> WorkspacePage:
        params = {"offset": offset}
        if limit is not None:
            params["limit"] = limit
        return self._transport.send("GET", "workspaces", _WORKSPACES, params=params)

    def create_workspace(
        self,
        command: CreateWorkspace,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.Workspace:
        return self._transport.send(
            "POST",
            "workspaces",
            _WORKSPACE,
            document=_input(_CREATE_WORKSPACE, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def get_workspace(
        self, workspace_id: UUID, *, include_archived: bool = False
    ) -> schema.Workspace:
        return self._transport.send(
            "GET",
            _workspace_path(workspace_id),
            _WORKSPACE,
            params={"include_archived": include_archived},
        )

    def update_workspace(
        self,
        workspace_id: UUID,
        patch: WorkspacePatch,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.Workspace:
        return self._transport.send(
            "PATCH",
            _workspace_path(workspace_id),
            _WORKSPACE,
            document=PatchInput[WorkspacePatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def change_workspace_availability(
        self,
        workspace_id: UUID,
        action: Literal["archive", "unarchive"],
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.Workspace:
        selected = _WORKSPACE_AVAILABILITY.validate_python(action)
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + f"/actions/{selected}",
            _WORKSPACE,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def query_capabilities(self, workspace_id: UUID) -> schema.QueryCapabilities:
        return self._transport.send(
            "GET",
            _workspace_path(workspace_id) + "/query/capabilities",
            _QUERY_CAPABILITIES,
        )

    def query(self, workspace_id: UUID, request: QueryRequest) -> schema.QueryPage:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/query",
            _QUERY_PAGE,
            document=_input(_QUERY, request),
        )

    def iter_query_pages(
        self,
        workspace_id: UUID,
        request: QueryRequest,
        *,
        maximum_pages: int,
    ) -> Iterator[schema.QueryPage]:
        if type(maximum_pages) is not int or maximum_pages < 1:
            raise ValueError("maximum_pages must be positive")
        current: QueryRequest = request.copy()
        for _ in range(maximum_pages):
            page = self.query(workspace_id, current)
            yield page
            cursor = page.get("next_cursor")
            if cursor is None:
                return
            current["cursor"] = cursor

    def search(self, workspace_id: UUID, request: SearchRequest) -> schema.SearchPage:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/search",
            _SEARCH_PAGE,
            document=_input(_SEARCH, request),
        )

    def aggregate(
        self, workspace_id: UUID, request: AggregateRequest
    ) -> schema.QueryAggregation:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/aggregate",
            _AGGREGATION,
            document=_input(_AGGREGATE, request),
        )

    def context(
        self, workspace_id: UUID, request: ContextRequest
    ) -> schema.ContextPackage:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/context",
            _CONTEXT_PACKAGE,
            document=_input(_CONTEXT, request),
        )

    def preview_bulk(
        self, workspace_id: UUID, request: BulkOperationInput | BulkOperationRequest
    ) -> schema.BulkPreview:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/bulk/preview",
            _BULK_PREVIEW,
            document=_input(_BULK, request),
        )

    def execute_bulk(
        self,
        workspace_id: UUID,
        request: BulkOperationInput | BulkOperationRequest,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.BulkOperationResult:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/bulk/execute",
            _BULK_RESULT,
            document=_input(_BULK, request),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def export_package(
        self,
        workspace_id: UUID,
        request: ExportRequest,
    ) -> schema.PortabilityPackage:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/exports",
            _PACKAGE,
            document=request.model_dump(mode="json"),
        )

    def preview_import(
        self, workspace_id: UUID, request: ImportRequest
    ) -> ImportPreview:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/imports/preview",
            _IMPORT_PREVIEW,
            document=request.model_dump(mode="json"),
        )

    def preview_export(
        self, workspace_id: UUID, request: ExportRequest
    ) -> schema.ExportManifest:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/exports/preview",
            _MANIFEST,
            document=request.model_dump(mode="json"),
        )

    def import_result(self, workspace_id: UUID, operation_id: UUID) -> ImportResult:
        return self._transport.send(
            "GET", _resource_path(workspace_id, "imports", operation_id), _IMPORT_RESULT
        )

    def execute_import(
        self,
        workspace_id: UUID,
        request: ImportExecution,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> ImportResult:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/imports/execute",
            _IMPORT_RESULT,
            document=request.model_dump(mode="json"),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )


class WorkItems:
    def __init__(self, transport: _Transport) -> None:
        self._transport = transport

    def query(
        self, workspace_id: UUID, request: WorkItemQueryInput
    ) -> schema.WorkItemPage:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/work-items/query",
            _ITEMS,
            document=_input(_WORK_QUERY, request),
        )

    def list(
        self, workspace_id: UUID, *, limit: int | None = None, offset: int = 0
    ) -> schema.WorkItemPage:
        params = {"offset": offset}
        if limit is not None:
            params["limit"] = limit
        return self._transport.send(
            "GET",
            _workspace_path(workspace_id) + "/work-items",
            _ITEMS,
            params=params,
        )

    def get(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> schema.WorkItem:
        return self._transport.send(
            "GET",
            _resource_path(workspace_id, "work-items", work_item_id),
            _ITEM,
            params={
                "include_archived": include_archived,
                "include_deleted": include_deleted,
            },
        )

    def create(
        self,
        workspace_id: UUID,
        command: CreateWorkItem,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/work-items",
            _ITEM,
            document=_input(_CREATE, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def update(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        patch: WorkItemPatch,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "PATCH",
            _resource_path(workspace_id, "work-items", work_item_id),
            _ITEM,
            document=PatchInput[WorkItemPatch](patch=patch).model_dump(mode="json"),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def capture(
        self,
        workspace_id: UUID,
        command: QuickCapture,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/work-items/capture",
            _ITEM,
            document=_input(_CAPTURE, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def transition(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        target_status_id: UUID,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "work-items", work_item_id)
            + "/actions/transition",
            _ITEM,
            document=TransitionInput(target_status_id=target_status_id).model_dump(
                mode="json"
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def move(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        new_parent_id: UUID | None,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "work-items", work_item_id) + "/actions/move",
            _ITEM,
            document=MoveInput(new_parent_id=new_parent_id).model_dump(mode="json"),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def delete(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "DELETE",
            _resource_path(workspace_id, "work-items", work_item_id),
            _ITEM,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def reopen(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: ReopenInput,
        *,
        expected_version: int | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "work-items", work_item_id)
            + "/actions/reopen",
            _ITEM,
            document=request.model_dump(mode="json"),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def change_availability(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        action: Literal["archive", "unarchive", "restore"],
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        selected = _WORK_AVAILABILITY.validate_python(action)
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "work-items", work_item_id)
            + f"/actions/{selected}",
            _ITEM,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )


class Events:
    def __init__(self, transport: _Transport) -> None:
        self._transport = transport

    def list(
        self,
        workspace_id: UUID,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        visibility: VisibilityInput = "available",
    ) -> schema.DomainEventPage:
        params: dict[str, str | int] = {"visibility": visibility}
        if limit is not None:
            params["limit"] = limit
        if cursor is not None:
            params["cursor"] = cursor
        return self._transport.send(
            "GET",
            _workspace_path(workspace_id) + "/events",
            _EVENT_PAGE,
            params=params,
        )

    def replay(self, workspace_id: UUID, request: EventQuery) -> schema.DomainEventPage:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/events/replay",
            _EVENT_PAGE,
            document=request.model_dump(mode="json"),
        )

    def get(
        self,
        workspace_id: UUID,
        event_id: UUID,
        *,
        visibility: VisibilityInput = "available",
    ) -> schema.DomainEvent:
        return self._transport.send(
            "GET",
            _resource_path(workspace_id, "events", event_id),
            _EVENT,
            params={"visibility": visibility},
        )

    def boundaries(self, workspace_id: UUID) -> schema.EventStreamBoundaries:
        return self._transport.send(
            "GET",
            _workspace_path(workspace_id) + "/events/boundaries",
            _EVENT_BOUNDS,
        )

    def subscribe(
        self, workspace_id: UUID, request: SubscribeInput
    ) -> schema.EventSubscription:
        return self._transport.send(
            "POST",
            _workspace_path(workspace_id) + "/event-subscriptions",
            _SUBSCRIPTION,
            document=request.model_dump(mode="json"),
        )

    def get_subscription(
        self, workspace_id: UUID, subscription_id: UUID
    ) -> schema.EventSubscription:
        return self._transport.send(
            "GET",
            _resource_path(workspace_id, "event-subscriptions", subscription_id),
            _SUBSCRIPTION,
        )

    def list_subscriptions(
        self,
        workspace_id: UUID,
        *,
        state: Literal["active", "paused", "retired"] | None = None,
        include_historical: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> tuple[schema.EventSubscription, ...]:
        params: dict[str, str | int | bool] = {
            "include_historical": include_historical,
            "offset": offset,
        }
        if state is not None:
            params["state"] = state
        if limit is not None:
            params["limit"] = limit
        return self._transport.send(
            "GET",
            _workspace_path(workspace_id) + "/event-subscriptions",
            _SUBSCRIPTIONS,
            params=params,
        )

    def update_subscription(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        request: ChangeSubscription,
        *,
        expected_version: int | None = None,
        correlation_id: str | None = None,
    ) -> schema.EventSubscription:
        return self._transport.send(
            "PATCH",
            _resource_path(workspace_id, "event-subscriptions", subscription_id),
            _SUBSCRIPTION,
            document=request.model_dump(mode="json"),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def change_subscription_state(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        action: Literal["pause", "resume", "retire"],
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.EventSubscription:
        selected = _SUBSCRIPTION_ACTION.validate_python(action)
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "event-subscriptions", subscription_id)
            + f"/actions/{selected}",
            _SUBSCRIPTION,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def position(
        self, workspace_id: UUID, subscription_id: UUID
    ) -> schema.EventConsumerPosition:
        return self._transport.send(
            "GET",
            _resource_path(workspace_id, "event-subscriptions", subscription_id)
            + "/position",
            _POSITION,
        )

    def reset_position(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        request: ResetSubscription,
        *,
        expected_version: int | None = None,
        correlation_id: str | None = None,
    ) -> schema.EventConsumerPosition:
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "event-subscriptions", subscription_id)
            + "/position/reset",
            _POSITION,
            document=request.model_dump(mode="json"),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def poll(
        self, workspace_id: UUID, subscription_id: UUID, *, limit: int | None = None
    ) -> schema.EventConsumptionBatch:
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "event-subscriptions", subscription_id)
            + "/poll",
            _BATCH,
            document=PollInput(limit=limit).model_dump(mode="json"),
        )

    def acknowledge(
        self,
        workspace_id: UUID,
        subscription_id: UUID,
        acknowledgement: str,
    ) -> schema.EventConsumerPosition:
        return self._transport.send(
            "POST",
            _resource_path(workspace_id, "event-subscriptions", subscription_id)
            + "/acknowledge",
            _POSITION,
            document=AcknowledgeInput(acknowledgement=acknowledgement).model_dump(
                mode="json"
            ),
        )
