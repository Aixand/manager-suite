from typing import Annotated, Generic, Literal, NotRequired, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.context import DEFAULT_MAX_BATCH_SIZE
from work_manager.application.discovery.context_models import ContextOptions
from work_manager.application.discovery.validation import (
    AggregationInput,
    QueryExecutionInput,
    QuerySpecInput,
    SearchInput,
    VisibilityInput,
)
from work_manager.application.events.queries import EventFilterInput
from work_manager.application.history.validation import (
    CompareRevisionsInput,
    HistoryQueryInput,
    HistoryTarget,
)
from work_manager.application.lifecycle.validation import ReopenDeferral
from work_manager.application.portability.export import ExportConfiguration
from work_manager.application.portability.validation import (
    ImportConfiguration,
    ImportConflict,
    ImportValidationResult,
    ResourceIdentityMapping,
)
from work_manager.application.relationships.validation import RelationshipEndpoint
from work_manager.application.validation import (
    DispositionInput,
    ExternalReferenceInput,
    Identifier,
    Metadata,
    Name,
    Text,
    Timestamp,
    Version,
)

T = TypeVar("T")
BatchCommands = Annotated[
    list[T], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
]
_TOKEN = Annotated[str, Field(min_length=1, max_length=4096)]
_PAGE = Annotated[int | None, Field(ge=1, le=100)]
_Generation = Annotated[int, Field(ge=0, le=2**63 - 1)]
_STRICT_OBJECT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


@with_config(_STRICT_OBJECT)
class OffsetPage(TypedDict, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int
    has_more: bool


@with_config(_STRICT_OBJECT)
class WorkspacePage(TypedDict):
    items: list[schema.Workspace]
    total: int
    limit: int
    offset: int
    has_more: bool


@with_config(_STRICT_OBJECT)
class BatchInput(TypedDict, Generic[T]):
    commands: BatchCommands[T]


class VersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_version: Version | None = None


class PatchInput(VersionInput, Generic[T]):
    patch: T


class SetWorkspaceSystemActor(VersionInput):
    actor_id: Identifier


class DetachLabel(VersionInput):
    target: RelationshipEndpoint


class ChangeReference(VersionInput):
    reference: ExternalReferenceInput
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class MoveInput(VersionInput):
    new_parent_id: Identifier | None


class OrderInput(VersionInput):
    before_id: Identifier | None = None
    after_id: Identifier | None = None


class TransitionInput(VersionInput):
    target_status_id: Identifier
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class ReopenInput(VersionInput):
    target_status_id: Identifier | None = None
    disposition: DispositionInput | None = None
    reason: Annotated[Text, Field(max_length=4000)] | None = None
    deferral: ReopenDeferral | None = None


class QueryRequest(QueryExecutionInput):
    query: QuerySpecInput


class SearchRequest(SearchInput, QueryExecutionInput):
    pass


@with_config(_STRICT_OBJECT)
class AggregateRequest(TypedDict):
    aggregation: AggregationInput
    as_of: NotRequired[Timestamp]


class EventQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    filters: EventFilterInput | None = None
    cursor: _TOKEN | None = None
    visibility: VisibilityInput = "available"
    limit: _PAGE = None


class SubscribeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: Name
    filters: EventFilterInput | None = None
    visibility: VisibilityInput = "available"
    start: _TOKEN = "latest"


class ChangeSubscription(VersionInput):
    name: Name | None = None
    filters: EventFilterInput | None = None
    visibility: VisibilityInput | None = None
    continuation: Literal["continue", "reset"] | None = None
    start: _TOKEN | None = None


class PollInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    limit: _PAGE = None


class AcknowledgeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    acknowledgement: _TOKEN


class ResetSubscription(VersionInput):
    start: _TOKEN
    reason: Annotated[Text, Field(min_length=1, max_length=4000)]


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: schema.ExportScopeKind = "workspace"
    identifier: Identifier | None = None
    targets: Annotated[list[HistoryTarget], Field(max_length=500)] = []
    query: QuerySpecInput | None = None
    options: ExportConfiguration = {}


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    package: schema.PortabilityPackage
    configuration: ImportConfiguration


class ImportPackageCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    package: dict[str, JsonValue]


class ImportExecution(ImportRequest):
    plan_id: Identifier
    target_generation: _Generation


class ImportPreview(BaseModel):
    plan_id: UUID
    target_workspace_id: UUID
    target_generation: int | None
    executable: bool
    validation: ImportValidationResult
    identity_mapping: tuple[ResourceIdentityMapping, ...]
    conflicts: tuple[ImportConflict, ...]


class HandoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    project_id: Identifier
    options: ContextOptions = {}


class VerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    work_item_id: Identifier
    visibility: VisibilityInput = "available"
    limit: Annotated[int, Field(ge=1, le=100)] | None = None


@with_config(_STRICT_OBJECT)
class RevisionPage(TypedDict):
    items: list[schema.Revision]
    total: int
    limit: int
    offset: int
    has_more: bool


@with_config(_STRICT_OBJECT)
class RevisionQuery(TypedDict):
    target: HistoryTarget
    query: NotRequired[HistoryQueryInput]


@with_config(_STRICT_OBJECT)
class CompareHistory(TypedDict):
    from_revision_id: Identifier
    to_revision_id: Identifier
    options: NotRequired[CompareRevisionsInput]


class RestoreRevision(VersionInput):
    target: HistoryTarget
    reason: Annotated[Text, Field(min_length=1, max_length=4000)]


class ChangeWorkType(VersionInput):
    type_id: Identifier


class ReplaceDependency(VersionInput):
    new_prerequisite_id: Identifier


class Health(TypedDict):
    status: Literal["live", "ready"]


class InterfaceVersion(TypedDict):
    api: Literal["v1"]
    package: str


@with_config(ConfigDict(extra="forbid", strict=True))
class CollectionPage(TypedDict):
    items: list[schema.Collection]
    total: int
    limit: int
    offset: int
    has_more: bool


class AddMember(VersionInput):
    work_item_id: Identifier
    metadata: Metadata | None = None
