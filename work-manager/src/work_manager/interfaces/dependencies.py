from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.discovery.navigation import RelationshipTraversalInput
from work_manager.application.discovery.outputs import export_relationship_traversal
from work_manager.application.history.validation import HistoryTarget
from work_manager.application.relationships.validation import (
    ActionableProfile,
    DependencyChange,
    DependencyGraphQueryInput,
    DependencyPathQueryInput,
)
from work_manager.application.validation import Identifier, Text, WorkItemQueryInput
from work_manager.interfaces.discovery import HISTORICAL_FAMILIES, HISTORY, READ
from work_manager.interfaces.execution import AuthorizedApplication
from work_manager.interfaces.requests import VersionInput


class BlockerResolution(VersionInput):
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class DependencyPathsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source_id: Identifier
    target_id: Identifier
    query: DependencyPathQueryInput = {}


class DependencyOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    work_item_ids: Annotated[list[Identifier], Field(min_length=1, max_length=1000)]
    include_external_prerequisites: bool = False
    priority_tiebreak: bool = False


class DependencyChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    change: DependencyChange
    query: DependencyGraphQueryInput = {}


class TraversalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    root: HistoryTarget
    query: RelationshipTraversalInput = {}


def traversal_access(command: TraversalRequest) -> frozenset[Capability]:
    if (
        command.query.get("visibility", "available") != "available"
        or command.root["kind"] in HISTORICAL_FAMILIES
    ):
        return HISTORY
    return READ


def read_traversal(
    operation: AuthorizedApplication, workspace_id: UUID, command: TraversalRequest
) -> schema.RelationshipTraversalResult:
    return export_relationship_traversal(
        operation.manager.traverse_relationships(
            workspace_id, command.root, command.query, context=operation.context
        )
    )


class WorkReadinessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query: WorkItemQueryInput = {}


class ActionableRequest(WorkReadinessRequest):
    profile: ActionableProfile = "default"
