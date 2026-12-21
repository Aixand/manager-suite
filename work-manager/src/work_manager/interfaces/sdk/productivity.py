from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.discovery.saved_views import (
    CreateSavedView,
    SavedViewPatch,
)
from work_manager.application.discovery.validation import QueryExecutionInput
from work_manager.application.recurrences.models import (
    CreateRecurrence,
    RecurrencePatch,
    RecurrenceState,
    RecurrenceWindow,
)
from work_manager.application.templates.cloning import (
    CloneInput,
    CreateTemplateFromWork,
    DuplicationInput,
)
from work_manager.application.templates.models import (
    CreateWorkTemplate,
    TemplateInstantiationInput,
    WorkTemplatePatch,
)
from work_manager.interfaces.client_transport import (
    Transport,
    request_document,
    resource_path,
    workspace_path,
)
from work_manager.interfaces.productivity import (
    ClonePreviewDocument,
    OccurrenceCatchUp,
    SavedViewAggregation,
    SettleOccurrence,
    SkipOccurrence,
)
from work_manager.interfaces.requests import OffsetPage, PatchInput

_TEMPLATE = TypeAdapter(schema.WorkTemplate)
_TEMPLATES = TypeAdapter(OffsetPage[schema.WorkTemplate])
_CREATE_TEMPLATE = TypeAdapter(CreateWorkTemplate)
_PLAN = TypeAdapter(schema.TemplatePlan)
_INSTANCE = TypeAdapter(schema.TemplateInstantiation)
_INSTANCE_QUERY = TypeAdapter(TemplateInstantiationInput)
_CLONE = TypeAdapter(CloneInput)
_DUPLICATE = TypeAdapter(DuplicationInput)
_CLONE_PREVIEW = TypeAdapter(ClonePreviewDocument)
_EXTRACTION = TypeAdapter(CreateTemplateFromWork)
_RECURRENCE = TypeAdapter(schema.RecurrenceDefinition)
_RECURRENCES = TypeAdapter(OffsetPage[schema.RecurrenceDefinition])
_CREATE_RECURRENCE = TypeAdapter(CreateRecurrence)
_OCCURRENCE = TypeAdapter(schema.RecurrenceOccurrence)
_OCCURRENCES = TypeAdapter(schema.RecurrenceOccurrencePage)
_DUE = TypeAdapter(schema.DueRecurrences)
_WINDOW = TypeAdapter(RecurrenceWindow)
_SETTLE = TypeAdapter(SettleOccurrence)
_SKIP = TypeAdapter(SkipOccurrence)
_CATCH_UP = TypeAdapter(OccurrenceCatchUp)
_CATCH_UP_RESULT = TypeAdapter(schema.RecurrenceBatchResult)
_VIEW = TypeAdapter(schema.SavedView)
_VIEWS = TypeAdapter(OffsetPage[schema.SavedView])
_CREATE_VIEW = TypeAdapter(CreateSavedView)
_VIEW_QUERY = TypeAdapter(QueryExecutionInput)
_VIEW_AGGREGATE = TypeAdapter(SavedViewAggregation)
_QUERY_PAGE = TypeAdapter(schema.QueryPage)
_AGGREGATION = TypeAdapter(schema.QueryAggregation)


class Templates:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def create(
        self,
        workspace_id: UUID,
        command: CreateWorkTemplate,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkTemplate:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/templates",
            _TEMPLATE,
            document=request_document(_CREATE_TEMPLATE, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def list(
        self,
        workspace_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
        include_inactive: bool = False,
    ) -> OffsetPage[schema.WorkTemplate]:
        params: dict[str, str | int | bool] = {
            "offset": offset,
            "include_inactive": include_inactive,
        }
        if limit is not None:
            params["limit"] = limit
        return self._transport.send(
            "GET",
            workspace_path(workspace_id) + "/templates",
            _TEMPLATES,
            params=params,
        )

    def get(
        self, workspace_id: UUID, template_id: UUID, *, include_inactive: bool = False
    ) -> schema.WorkTemplate:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "templates", template_id),
            _TEMPLATE,
            params={"include_inactive": include_inactive},
        )

    def update(
        self,
        workspace_id: UUID,
        template_id: UUID,
        patch: WorkTemplatePatch,
        expected_version: int,
        *,
        idempotency_key: str | None = None,
    ) -> schema.WorkTemplate:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "templates", template_id),
            _TEMPLATE,
            document=PatchInput[WorkTemplatePatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            idempotency_key=idempotency_key,
        )

    def change_state(
        self,
        workspace_id: UUID,
        template_id: UUID,
        action: Literal["deactivate", "reactivate"],
        expected_version: int,
        *,
        idempotency_key: str | None = None,
    ) -> schema.WorkTemplate:
        if action not in ("deactivate", "reactivate"):
            raise ValueError("Unknown template action")
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "templates", template_id)
            + f"/actions/{action}",
            _TEMPLATE,
            expected_version=expected_version,
            idempotency_key=idempotency_key,
        )

    def preview(
        self,
        workspace_id: UUID,
        template_id: UUID,
        command: TemplateInstantiationInput | None = None,
    ) -> schema.TemplatePlan:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "templates", template_id)
            + "/instantiations/preview",
            _PLAN,
            document=request_document(
                _INSTANCE_QUERY, {} if command is None else command
            ),
        )

    def instantiate(
        self,
        workspace_id: UUID,
        template_id: UUID,
        command: TemplateInstantiationInput | None = None,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.TemplateInstantiation:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "templates", template_id) + "/instantiations",
            _INSTANCE,
            document=request_document(
                _INSTANCE_QUERY, {} if command is None else command
            ),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def preview_clone(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: CloneInput | None = None,
    ) -> ClonePreviewDocument:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id) + "/clone/preview",
            _CLONE_PREVIEW,
            document=request_document(_CLONE, {} if command is None else command),
        )

    def clone(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        command: CloneInput | None = None,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.TemplateInstantiation:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id) + "/clone",
            _INSTANCE,
            document=request_document(_CLONE, {} if command is None else command),
            expected_version=expected_version,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def duplicate(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        command: DuplicationInput | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> schema.TemplateInstantiation:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id) + "/duplicate",
            _INSTANCE,
            document=request_document(_DUPLICATE, {} if command is None else command),
            expected_version=expected_version,
            idempotency_key=idempotency_key,
        )

    def create_from_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        command: CreateTemplateFromWork,
        *,
        idempotency_key: str | None = None,
    ) -> schema.WorkTemplate:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id) + "/template",
            _TEMPLATE,
            document=request_document(_EXTRACTION, command),
            expected_version=expected_version,
            idempotency_key=idempotency_key,
        )


class Recurrences:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def create(
        self,
        workspace_id: UUID,
        command: CreateRecurrence,
        *,
        idempotency_key: str | None = None,
    ) -> schema.RecurrenceDefinition:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/recurrences",
            _RECURRENCE,
            document=request_document(_CREATE_RECURRENCE, command),
            idempotency_key=idempotency_key,
        )

    def get(
        self, workspace_id: UUID, recurrence_id: UUID
    ) -> schema.RecurrenceDefinition:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "recurrences", recurrence_id),
            _RECURRENCE,
        )

    def list(
        self,
        workspace_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
        state: RecurrenceState | None = None,
        include_inactive: bool = False,
    ) -> OffsetPage[schema.RecurrenceDefinition]:
        params: dict[str, str | int | bool] = {
            "offset": offset,
            "include_inactive": include_inactive,
        }
        if limit is not None:
            params["limit"] = limit
        if state is not None:
            params["state"] = state
        return self._transport.send(
            "GET",
            workspace_path(workspace_id) + "/recurrences",
            _RECURRENCES,
            params=params,
        )

    def update(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        patch: RecurrencePatch,
        expected_version: int,
    ) -> schema.RecurrenceDefinition:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "recurrences", recurrence_id),
            _RECURRENCE,
            document=PatchInput[RecurrencePatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
        )

    def change_state(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        action: Literal["pause", "resume", "retire"],
        expected_version: int,
    ) -> schema.RecurrenceDefinition:
        if action not in ("pause", "resume", "retire"):
            raise ValueError("Unknown recurrence action")
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "recurrences", recurrence_id)
            + f"/actions/{action}",
            _RECURRENCE,
            expected_version=expected_version,
        )

    def preview(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        window: RecurrenceWindow | None = None,
    ) -> schema.DueRecurrences:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "recurrences", recurrence_id)
            + "/occurrences/preview",
            _DUE,
            document=request_document(_WINDOW, {} if window is None else window),
        )

    def materialize(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        command: SettleOccurrence,
        *,
        correlation_id: str | None = None,
    ) -> schema.RecurrenceOccurrence:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "recurrences", recurrence_id)
            + "/occurrences/materialize",
            _OCCURRENCE,
            document=request_document(_SETTLE, command),
            correlation_id=correlation_id,
        )

    def skip(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        command: SkipOccurrence,
    ) -> schema.RecurrenceOccurrence:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "recurrences", recurrence_id)
            + "/occurrences/skip",
            _OCCURRENCE,
            document=request_document(_SKIP, command),
        )

    def materialize_due(
        self,
        workspace_id: UUID,
        command: OccurrenceCatchUp | None = None,
    ) -> schema.RecurrenceBatchResult:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/recurrences/due/materialize",
            _CATCH_UP_RESULT,
            document=request_document(_CATCH_UP, {} if command is None else command),
        )

    def list_occurrences(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> schema.RecurrenceOccurrencePage:
        params = {"offset": offset}
        if limit is not None:
            params["limit"] = limit
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "recurrences", recurrence_id) + "/occurrences",
            _OCCURRENCES,
            params=params,
        )


class SavedViews:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def create(self, workspace_id: UUID, command: CreateSavedView) -> schema.SavedView:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/saved-views",
            _VIEW,
            document=request_document(_CREATE_VIEW, command),
        )

    def get(
        self, workspace_id: UUID, view_id: UUID, *, include_archived: bool = False
    ) -> schema.SavedView:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "saved-views", view_id),
            _VIEW,
            params={"include_archived": include_archived},
        )

    def list(
        self,
        workspace_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
        include_archived: bool = False,
    ) -> OffsetPage[schema.SavedView]:
        params: dict[str, str | int | bool] = {
            "offset": offset,
            "include_archived": include_archived,
        }
        if limit is not None:
            params["limit"] = limit
        return self._transport.send(
            "GET", workspace_path(workspace_id) + "/saved-views", _VIEWS, params=params
        )

    def update(
        self,
        workspace_id: UUID,
        view_id: UUID,
        patch: SavedViewPatch,
        expected_version: int,
    ) -> schema.SavedView:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "saved-views", view_id),
            _VIEW,
            document=PatchInput[SavedViewPatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
        )

    def execute(
        self,
        workspace_id: UUID,
        view_id: UUID,
        command: QueryExecutionInput | None = None,
    ) -> schema.QueryPage:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "saved-views", view_id) + "/query",
            _QUERY_PAGE,
            document=request_document(_VIEW_QUERY, {} if command is None else command),
        )

    def aggregate(
        self,
        workspace_id: UUID,
        view_id: UUID,
        command: SavedViewAggregation | None = None,
    ) -> schema.QueryAggregation:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "saved-views", view_id) + "/aggregate",
            _AGGREGATION,
            document=request_document(
                _VIEW_AGGREGATE, {} if command is None else command
            ),
        )
