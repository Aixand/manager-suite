from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.discovery.labels import CreateLabel, LabelPatch
from work_manager.application.relationships.validation import RelationshipEndpoint
from work_manager.interfaces.client_transport import (
    Transport,
    query_params,
    request_document,
    resource_path,
    workspace_path,
)
from work_manager.interfaces.requests import DetachLabel, OffsetPage, PatchInput

_LABEL = TypeAdapter(schema.Label)
_LABEL_LINK = TypeAdapter(schema.LabelLink)
_LABELS = TypeAdapter(OffsetPage[schema.Label])
_TARGETS = TypeAdapter(OffsetPage[schema.ResourceRef])
_CREATE = TypeAdapter(CreateLabel)
_TARGET = TypeAdapter(RelationshipEndpoint)
_AVAILABILITY = TypeAdapter(Literal["archive", "restore"])


class Labels:
    """Labels and versioned links to work and knowledge."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def list(
        self,
        workspace_id: UUID,
        *,
        include_archived: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> OffsetPage[schema.Label]:
        return self._transport.send(
            "GET",
            workspace_path(workspace_id) + "/labels",
            _LABELS,
            params=query_params(
                {"include_archived": include_archived, "limit": limit, "offset": offset}
            ),
        )

    def get(
        self, workspace_id: UUID, label_id: UUID, *, include_archived: bool = False
    ) -> schema.Label:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "labels", label_id),
            _LABEL,
            params={"include_archived": include_archived},
        )

    def create(
        self,
        workspace_id: UUID,
        command: CreateLabel,
        *,
        correlation_id: str | None = None,
    ) -> schema.Label:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/labels",
            _LABEL,
            document=request_document(_CREATE, command),
            correlation_id=correlation_id,
        )

    def update(
        self,
        workspace_id: UUID,
        label_id: UUID,
        patch: LabelPatch,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.Label:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "labels", label_id),
            _LABEL,
            document=PatchInput[LabelPatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def change_availability(
        self,
        workspace_id: UUID,
        label_id: UUID,
        action: Literal["archive", "restore"],
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.Label:
        selected = _AVAILABILITY.validate_python(action)
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "labels", label_id) + f"/actions/{selected}",
            _LABEL,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def attach(
        self,
        workspace_id: UUID,
        label_id: UUID,
        target: RelationshipEndpoint,
        *,
        correlation_id: str | None = None,
    ) -> schema.LabelLink:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "labels", label_id) + "/actions/attach",
            _LABEL_LINK,
            document=request_document(_TARGET, target),
            correlation_id=correlation_id,
        )

    def detach(
        self,
        workspace_id: UUID,
        label_id: UUID,
        target: RelationshipEndpoint,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.LabelLink:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "labels", label_id) + "/actions/detach",
            _LABEL_LINK,
            document=DetachLabel(target=target).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def targets(
        self,
        workspace_id: UUID,
        label_id: UUID,
        *,
        historical: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> OffsetPage[schema.ResourceRef]:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "labels", label_id) + "/targets",
            _TARGETS,
            params=query_params(
                {"historical": historical, "limit": limit, "offset": offset}
            ),
        )

    def for_resource(
        self,
        workspace_id: UUID,
        target: RelationshipEndpoint,
        *,
        historical: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> OffsetPage[schema.Label]:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/resource-labels/query",
            _LABELS,
            document=request_document(_TARGET, target),
            params=query_params(
                {"historical": historical, "limit": limit, "offset": offset}
            ),
        )
