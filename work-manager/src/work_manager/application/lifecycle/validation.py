from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager.application.validation import (
    DispositionInput,
    Identifier,
    Metadata,
    Name,
    Pagination,
    Text,
    Timestamp,
    Version,
)

STRICT = ConfigDict(extra="forbid", strict=True)
StatusCategoryInput = Literal["pending", "active", "completed", "cancelled"]
TransitionModeInput = Literal["flexible", "restricted"]
DisplayPosition = Annotated[int, Field(ge=0, le=2**63 - 1)]


@with_config(STRICT)
class CreateStatusDefinition(TypedDict):
    key: Name
    name: Name
    category: StatusCategoryInput
    description: NotRequired[Text]
    position: NotRequired[DisplayPosition]
    color: NotRequired[Text | None]
    metadata: NotRequired[Metadata]


@with_config(STRICT)
class StatusDefinitionPatch(TypedDict, total=False):
    name: Name
    description: Text
    position: DisplayPosition
    color: Text | None
    metadata: Metadata


@with_config(STRICT)
class CreateStatusTransition(TypedDict):
    from_status_id: Identifier
    to_status_id: Identifier
    name: NotRequired[Name | None]
    description: NotRequired[Text]
    active: NotRequired[bool]
    reason_required: NotRequired[bool]


@with_config(STRICT)
class StatusTransitionPatch(TypedDict, total=False):
    name: Name | None
    description: Text
    active: bool
    reason_required: bool


@with_config(STRICT)
class StatusTransitionQuery(Pagination, total=False):
    from_status_id: Identifier
    to_status_id: Identifier
    include_inactive: bool
    include_removed: bool


@with_config(STRICT)
class LifecycleDefaultsPatch(TypedDict, total=False):
    initial_status_id: Identifier
    start_status_id: Identifier
    pause_status_id: Identifier
    resume_status_id: Identifier
    completion_status_id: Identifier
    cancellation_status_id: Identifier
    reopen_status_id: Identifier


@with_config(STRICT)
class ReopenDeferral(TypedDict):
    reason: Name
    review_at: NotRequired[Timestamp | None]


@with_config(STRICT)
class _LifecycleEntryBase(TypedDict):
    work_item_id: Identifier
    expected_version: Version
    reason: NotRequired[Text]


@with_config(STRICT)
class LifecycleEntry(_LifecycleEntryBase):
    target_status_id: NotRequired[Identifier]


@with_config(STRICT)
class TransitionEntry(_LifecycleEntryBase):
    target_status_id: Identifier


@with_config(STRICT)
class ReopenEntry(LifecycleEntry):
    disposition: NotRequired[DispositionInput]
    deferral: NotRequired[ReopenDeferral]


@with_config(STRICT)
class StatusMigrationEntry(TypedDict):
    work_item_id: Identifier
    expected_version: Version


@with_config(STRICT)
class LifecycleHistoryQuery(Pagination, total=False):
    descending: bool
