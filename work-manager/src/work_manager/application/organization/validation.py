from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager.application.validation import (
    Identifier,
    Metadata,
    Name,
    Pagination,
    Text,
    Timestamp,
    VisibilityInput,
)

_STRICT = ConfigDict(extra="forbid", strict=True)
CollectionKindInput = Literal["list", "portfolio", "iteration", "release", "category"]
Depth = Annotated[int, Field(ge=0, le=2**31 - 1)]


@with_config(_STRICT)
class CreateCollection(TypedDict):
    name: Name
    description: NotRequired[Text]
    workspace_id: NotRequired[Identifier]
    kind: NotRequired[CollectionKindInput]
    parent_collection_id: NotRequired[Identifier | None]
    start_at: NotRequired[Timestamp | None]
    end_at: NotRequired[Timestamp | None]
    metadata: NotRequired[Metadata]


@with_config(_STRICT)
class CollectionPatch(TypedDict, total=False):
    name: Name
    description: Text
    kind: CollectionKindInput
    start_at: Timestamp | None
    end_at: Timestamp | None
    metadata: Metadata


@with_config(_STRICT)
class OrganizationPageInput(Pagination, total=False):
    archive_state: VisibilityInput
    deletion_state: VisibilityInput


@with_config(_STRICT)
class TraversalInput(OrganizationPageInput, total=False):
    max_depth: Depth


@with_config(_STRICT)
class CollectionQueryInput(OrganizationPageInput, total=False):
    kind: CollectionKindInput
    parent_collection_id: Identifier | None
    root_only: bool
    effective_archive_state: VisibilityInput
    sort: Literal["created_at", "updated_at", "name"]
    direction: Literal["asc", "desc"]
