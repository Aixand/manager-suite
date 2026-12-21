from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from work_manager.application.context import DEFAULT_MAX_BATCH_SIZE
from work_manager.application.intake.validation import (
    BulkDispositionEntry,
    BulkTriageEntry,
    ChildDefinition,
    ResumeDisposition,
    TriageCommand,
    UnselectDisposition,
)
from work_manager.application.validation import (
    DispositionInput,
    Identifier,
    MaturityInput,
    Timestamp,
    WorkItemQueryInput,
)
from work_manager.interfaces.requests import VersionInput


class ChangeTriage(VersionInput):
    command: TriageCommand


class ChangeDisposition(VersionInput):
    disposition: DispositionInput


class ChangeMaturity(VersionInput):
    maturity: MaturityInput


class DeferWork(VersionInput):
    review_at: Timestamp | None = None


class ResumeDeferredWork(VersionInput):
    destination: ResumeDisposition = "backlog"


class UnselectWork(VersionInput):
    destination: UnselectDisposition = "backlog"


class DeferredReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query: WorkItemQueryInput = Field(default_factory=lambda: WorkItemQueryInput())
    as_of: Timestamp | None = None


class BulkTriage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["triage"]
    commands: Annotated[
        list[BulkTriageEntry], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


class BulkDisposition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["set_disposition"]
    commands: Annotated[
        list[BulkDispositionEntry],
        Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE),
    ]


IntakeBatch = BulkTriage | BulkDisposition


class LinkWork(VersionInput):
    target_work_item_id: Identifier


class DecomposeWork(VersionInput):
    children: Annotated[
        list[ChildDefinition], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]
