from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.lifecycle.validation import (
    CreateStatusDefinition,
    CreateStatusTransition,
    LifecycleDefaultsPatch,
    StatusDefinitionPatch,
    StatusTransitionPatch,
    StatusTransitionQuery,
    TransitionModeInput,
)
from work_manager.application.validation import WorkItemQueryInput
from work_manager.interfaces.client_transport import (
    Transport,
    query_params,
    request_document,
    resource_path,
    workspace_path,
)
from work_manager.interfaces.lifecycle import (
    LifecycleAction,
    LifecycleBatch,
    LifecycleReason,
    StatusAvailabilityAction,
    StatusMigration,
    TransitionModeChange,
    WorkLifecycleAction,
)
from work_manager.interfaces.requests import OffsetPage, PatchInput

_CONFIG = TypeAdapter(schema.LifecycleConfiguration)
_STATUS = TypeAdapter(schema.StatusDefinition)
_STATUSES = TypeAdapter(OffsetPage[schema.StatusDefinition])
_CREATE_STATUS = TypeAdapter(CreateStatusDefinition)
_RULE = TypeAdapter(schema.StatusTransition)
_RULES = TypeAdapter(OffsetPage[schema.StatusTransition])
_CREATE_RULE = TypeAdapter(CreateStatusTransition)
_RULE_QUERY = TypeAdapter(StatusTransitionQuery)
_STATUS_ACTION = TypeAdapter(StatusAvailabilityAction)
_ACTION = TypeAdapter(WorkLifecycleAction)
_WORK = TypeAdapter(schema.WorkItem)
_ALLOWED = TypeAdapter(OffsetPage[schema.AllowedTransition])
_HISTORY = TypeAdapter(schema.LifecycleHistoryPage)
_CONTEXT = TypeAdapter(schema.LifecycleContext)
_SUMMARY = TypeAdapter(schema.LifecycleSummary)
_SUMMARY_QUERY = TypeAdapter(WorkItemQueryInput)
_BULK = TypeAdapter(schema.BulkResult)
_BATCH = TypeAdapter(LifecycleBatch)


class Lifecycle:
    """Status administration and versioned lifecycle operations."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def configuration(self, workspace_id: UUID) -> schema.LifecycleConfiguration:
        return self._transport.send(
            "GET", workspace_path(workspace_id) + "/lifecycle", _CONFIG
        )

    def set_mode(
        self,
        workspace_id: UUID,
        mode: TransitionModeInput,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.LifecycleConfiguration:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/lifecycle/actions/set-mode",
            _CONFIG,
            document=TransitionModeChange(mode=mode).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def set_defaults(
        self,
        workspace_id: UUID,
        patch: LifecycleDefaultsPatch,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.LifecycleConfiguration:
        return self._transport.send(
            "PATCH",
            workspace_path(workspace_id) + "/lifecycle/defaults",
            _CONFIG,
            document=PatchInput[LifecycleDefaultsPatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def list_statuses(
        self,
        workspace_id: UUID,
        *,
        include_inactive: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> OffsetPage[schema.StatusDefinition]:
        return self._transport.send(
            "GET",
            workspace_path(workspace_id) + "/lifecycle/statuses",
            _STATUSES,
            params=query_params(
                {"include_inactive": include_inactive, "limit": limit, "offset": offset}
            ),
        )

    def get_status(
        self, workspace_id: UUID, status_id: UUID
    ) -> schema.StatusDefinition:
        return self._transport.send(
            "GET", resource_path(workspace_id, "lifecycle/statuses", status_id), _STATUS
        )

    def create_status(
        self,
        workspace_id: UUID,
        command: CreateStatusDefinition,
        *,
        correlation_id: str | None = None,
    ) -> schema.StatusDefinition:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/lifecycle/statuses",
            _STATUS,
            document=request_document(_CREATE_STATUS, command),
            correlation_id=correlation_id,
        )

    def update_status(
        self,
        workspace_id: UUID,
        status_id: UUID,
        patch: StatusDefinitionPatch,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.StatusDefinition:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "lifecycle/statuses", status_id),
            _STATUS,
            document=PatchInput[StatusDefinitionPatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def change_status_availability(
        self,
        workspace_id: UUID,
        status_id: UUID,
        action: StatusAvailabilityAction,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.StatusDefinition:
        selected = _STATUS_ACTION.validate_python(action)
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "lifecycle/statuses", status_id)
            + f"/actions/{selected}",
            _STATUS,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def list_transitions(
        self,
        workspace_id: UUID,
        query: StatusTransitionQuery | None = None,
    ) -> OffsetPage[schema.StatusTransition]:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/lifecycle/transitions/query",
            _RULES,
            document=request_document(_RULE_QUERY, query or {}),
        )

    def get_transition(
        self, workspace_id: UUID, transition_id: UUID
    ) -> schema.StatusTransition:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "lifecycle/transitions", transition_id),
            _RULE,
        )

    def create_transition(
        self,
        workspace_id: UUID,
        command: CreateStatusTransition,
        *,
        correlation_id: str | None = None,
    ) -> schema.StatusTransition:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/lifecycle/transitions",
            _RULE,
            document=request_document(_CREATE_RULE, command),
            correlation_id=correlation_id,
        )

    def update_transition(
        self,
        workspace_id: UUID,
        transition_id: UUID,
        patch: StatusTransitionPatch,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.StatusTransition:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "lifecycle/transitions", transition_id),
            _RULE,
            document=PatchInput[StatusTransitionPatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def remove_transition(
        self,
        workspace_id: UUID,
        transition_id: UUID,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.StatusTransition:
        return self._transport.send(
            "DELETE",
            resource_path(workspace_id, "lifecycle/transitions", transition_id),
            _RULE,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def change_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        action: WorkLifecycleAction,
        expected_version: int,
        *,
        target_status_id: UUID | None = None,
        reason: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        selected = _ACTION.validate_python(action)
        command = LifecycleAction(target_status_id=target_status_id, reason=reason)
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + f"/actions/{selected}",
            _WORK,
            document=command.model_dump(mode="json", exclude_unset=True),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def pause_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        *,
        reason: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id) + "/actions/pause",
            _WORK,
            document=LifecycleReason(reason=reason).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def allowed_transitions(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> OffsetPage[schema.AllowedTransition]:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/lifecycle/transitions",
            _ALLOWED,
            params=query_params({"limit": limit, "offset": offset}),
        )

    def history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> schema.LifecycleHistoryPage:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/lifecycle/history",
            _HISTORY,
            params=query_params({"limit": limit, "offset": offset}),
        )

    def context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> schema.LifecycleContext:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/lifecycle/context",
            _CONTEXT,
            params=query_params(
                {
                    "include_archived": include_archived,
                    "include_deleted": include_deleted,
                    "limit": limit,
                    "offset": offset,
                }
            ),
        )

    def summary(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> schema.LifecycleSummary:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/lifecycle/summary",
            _SUMMARY,
            document=request_document(_SUMMARY_QUERY, query or {}),
        )

    def execute_batch(
        self,
        workspace_id: UUID,
        command: LifecycleBatch,
        *,
        correlation_id: str | None = None,
    ) -> schema.BulkResult:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/lifecycle/batch",
            _BULK,
            document=request_document(_BATCH, command),
            correlation_id=correlation_id,
        )

    def migrate_statuses(
        self,
        workspace_id: UUID,
        command: StatusMigration,
        *,
        correlation_id: str | None = None,
    ) -> schema.BulkResult:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/lifecycle/status-migrations",
            _BULK,
            document=command.model_dump(mode="json", exclude_unset=True),
            correlation_id=correlation_id,
        )
