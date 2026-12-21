from typing import Literal, NotRequired

from pydantic import ConfigDict, with_config
from typing_extensions import TypedDict

from work_manager.application.history.impact import ChangeCategory, PreviewPatch
from work_manager.application.history.validation import (
    HistoricalAnchorInput,
    HistoryQueryInput,
    HistoryTarget,
    HistoryTraversalInput,
    RevisionKindInput,
)
from work_manager.application.validation import Pagination, Timestamp, Version

_STRICT = ConfigDict(extra="forbid", strict=True)


@with_config(_STRICT)
class HistoryReference(TypedDict):
    target: HistoryTarget


@with_config(_STRICT)
class RecordedVersion(HistoryReference):
    kind: Literal["revision"]
    revision_number: Version
    revision_kind: NotRequired[RevisionKindInput]


@with_config(_STRICT)
class RecordedAt(HistoryReference):
    kind: Literal["as_of"]
    as_of: Timestamp


@with_config(_STRICT)
class HistoricalContextRequest(HistoryReference):
    anchor: NotRequired[HistoricalAnchorInput]


@with_config(_STRICT)
class RevisionNeighbor(HistoryReference):
    revision_kind: NotRequired[RevisionKindInput]
    before_revision: NotRequired[Version]


@with_config(_STRICT)
class SemanticChanges(TypedDict):
    kind: Literal["work_definition", "knowledge_content"]
    query: NotRequired[HistoryQueryInput]


@with_config(_STRICT)
class HistoryTraceRequest(HistoryReference):
    options: NotRequired[HistoryTraversalInput]


@with_config(_STRICT)
class TimelineRequest(HistoryTraceRequest):
    query: NotRequired[HistoryQueryInput]


@with_config(_STRICT)
class ScopedTimelineRequest(TypedDict, total=False):
    query: HistoryQueryInput
    options: HistoryTraversalInput


@with_config(_STRICT)
class HistoryImpactRequest(HistoryReference):
    category: ChangeCategory
    query: NotRequired[Pagination]


@with_config(_STRICT)
class HistoryChangePreview(HistoryReference):
    patch: PreviewPatch
    query: NotRequired[Pagination]
