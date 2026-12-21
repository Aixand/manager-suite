from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from work_manager.application.context import DEFAULT_MAX_BATCH_SIZE
from work_manager.application.lifecycle.validation import (
    LifecycleEntry,
    ReopenEntry,
    StatusMigrationEntry,
    TransitionEntry,
    TransitionModeInput,
)
from work_manager.application.validation import Identifier, Text
from work_manager.interfaces.requests import VersionInput

WorkLifecycleAction = Literal["start", "resume", "complete", "cancel"]
StatusAvailabilityAction = Literal["deactivate", "reactivate"]


class TransitionModeChange(VersionInput):
    mode: TransitionModeInput


class LifecycleReason(VersionInput):
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class LifecycleAction(LifecycleReason):
    target_status_id: Identifier | None = None


class TransitionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["transition"]
    commands: Annotated[
        list[TransitionEntry], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


class ResolutionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["complete", "cancel"]
    commands: Annotated[
        list[LifecycleEntry], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


class ReopenBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["reopen"]
    commands: Annotated[
        list[ReopenEntry], Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE)
    ]


class StatusMigration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    from_status_id: Identifier
    to_status_id: Identifier
    commands: Annotated[
        list[StatusMigrationEntry],
        Field(min_length=1, max_length=DEFAULT_MAX_BATCH_SIZE),
    ]
    reason: Annotated[Text, Field(max_length=4000)] | None = None


LifecycleBatch = TransitionBatch | ReopenBatch | ResolutionBatch
