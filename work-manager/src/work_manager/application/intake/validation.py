from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager.application.validation import (
    DispositionInput,
    ExternalReferenceInput,
    Identifier,
    MaturityInput,
    Metadata,
    Name,
    Text,
    Version,
)

_STRICT = ConfigDict(extra="forbid", strict=True)
ResumeDisposition = Literal["inbox", "backlog", "selected"]
UnselectDisposition = Literal["inbox", "backlog", "deferred"]


@with_config(_STRICT)
class _CaptureOptions(TypedDict, total=False):
    title: Name
    workspace_id: Identifier
    parent_id: Identifier | None
    metadata: Metadata
    references: list[ExternalReferenceInput]


@with_config(_STRICT)
class QuickCapture(_CaptureOptions):
    content: Text


@with_config(_STRICT)
class DiscoveredWork(_CaptureOptions):
    source_work_item_id: Identifier
    content: NotRequired[Text]
    description: NotRequired[Text]
    type_id: NotRequired[Identifier]
    type_key: NotRequired[Name]
    source_actor_id: NotRequired[Identifier]
    reason: NotRequired[Text]


@with_config(_STRICT)
class FollowUpWork(DiscoveredWork):
    pass


@with_config(_STRICT)
class RefinementPatch(TypedDict, total=False):
    title: Name
    description: Text
    intent: Text | None
    expected_outcome: Text | None
    metadata: Metadata
    references: list[ExternalReferenceInput]


@with_config(_STRICT)
class TriageCommand(RefinementPatch, total=False):
    type_id: Identifier
    type_key: Name
    parent_id: Identifier | None
    maturity: MaturityInput
    disposition: DispositionInput
    add_collections: list[Identifier]
    remove_collections: list[Identifier]
    reason: Text


@with_config(_STRICT)
class ChildDefinition(TypedDict):
    title: Name
    description: NotRequired[Text]
    type_id: NotRequired[Identifier]
    type_key: NotRequired[Name]
    metadata: NotRequired[Metadata]
    references: NotRequired[list[ExternalReferenceInput]]
    reason: NotRequired[Text]


@with_config(_STRICT)
class BulkTriageEntry(TypedDict):
    work_item_id: Identifier
    expected_version: Version
    command: TriageCommand


@with_config(_STRICT)
class BulkDispositionEntry(TypedDict):
    work_item_id: Identifier
    expected_version: Version
    disposition: DispositionInput
    reason: NotRequired[Text]


@with_config(_STRICT)
class BulkQuickCapture(TypedDict):
    kind: Literal["quick_capture"]
    command: QuickCapture


@with_config(_STRICT)
class BulkDiscoveredWork(TypedDict):
    kind: Literal["discovered"]
    command: DiscoveredWork


@with_config(_STRICT)
class BulkFollowUpWork(TypedDict):
    kind: Literal["follow_up"]
    command: FollowUpWork


TaggedCapture = Annotated[
    BulkQuickCapture | BulkDiscoveredWork | BulkFollowUpWork,
    Field(discriminator="kind"),
]
BulkCaptureEntry = QuickCapture | TaggedCapture
