from base64 import urlsafe_b64encode
from dataclasses import dataclass, field
from typing import Annotated, Literal
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.events import EventStreamState

_Sequence = Annotated[int, Field(ge=0, le=2**63 - 1)]
CursorPurpose = Literal["checkpoint", "page", "subscription", "acknowledgement"]


@with_config(ConfigDict(extra="forbid", strict=True))
class _CursorDocument(TypedDict):
    version: Literal[1]
    purpose: CursorPurpose
    workspace: UUID
    actor: UUID
    generation: UUID
    binding: str
    start: _Sequence
    end: _Sequence
    delivery_digest: str


_CURSOR = TypeAdapter(_CursorDocument)


@dataclass(frozen=True, slots=True)
class EventCursors:
    workspace: UUID
    actor: UUID
    stream: EventStreamState = field(repr=False)

    def issue(
        self,
        purpose: CursorPurpose,
        start: int,
        *,
        end: int | None = None,
        binding: str = "",
        delivery_digest: str = "",
    ) -> str:
        document: _CursorDocument = {
            "version": 1,
            "purpose": purpose,
            "workspace": self.workspace,
            "actor": self.actor,
            "generation": self.stream.generation,
            "binding": binding,
            "start": start,
            "end": start if end is None else end,
            "delivery_digest": delivery_digest,
        }
        return (
            Fernet(urlsafe_b64encode(self.stream.cursor_key))
            .encrypt(_CURSOR.dump_json(document))
            .decode("ascii")
        )

    def decode(self, token: str, *, acknowledgement: bool = False) -> _CursorDocument:
        error = (
            ErrorCode.INVALID_EVENT_ACKNOWLEDGEMENT
            if acknowledgement
            else ErrorCode.INVALID_EVENT_CURSOR
        )
        try:
            if len(token) > 4096 or not token.isascii():
                raise ValueError("Invalid cursor format")
            payload = Fernet(urlsafe_b64encode(self.stream.cursor_key)).decrypt(token)
            value = _CURSOR.validate_json(payload)
        except (InvalidToken, TypeError, ValueError) as exc:
            raise WorkManagerError(error, "Event cursor is invalid") from exc
        if value["workspace"] != self.workspace or value["actor"] != self.actor:
            raise WorkManagerError(
                error, "Event cursor belongs to another caller scope"
            )
        if value["generation"] != self.stream.generation:
            raise WorkManagerError(
                ErrorCode.EVENT_STREAM_GENERATION_MISMATCH,
                "Event cursor belongs to an incompatible stream generation",
            )
        self.require_retained(value["start"])
        if value["end"] < value["start"] or value["end"] > self.stream.latest_sequence:
            raise WorkManagerError(error, "Event cursor boundary is invalid")
        return value

    def require_retained(self, sequence: int) -> None:
        if sequence < self.stream.earliest_sequence:
            raise WorkManagerError(
                ErrorCode.EVENT_CURSOR_EXPIRED, "Event position is no longer retained"
            )
        if sequence > self.stream.latest_sequence:
            raise WorkManagerError(
                ErrorCode.INVALID_EVENT_CURSOR, "Event position is unavailable"
            )

    def checkpoint(self, start: str, *, subscription_binding: str | None = None) -> int:
        if start == "earliest":
            return self.stream.earliest_sequence
        if start == "latest":
            return self.stream.latest_sequence
        decoded = self.decode(start)
        if decoded["purpose"] == "checkpoint" or (
            decoded["purpose"] == "subscription"
            and decoded["binding"] == subscription_binding
        ):
            return decoded["start"]
        raise WorkManagerError(
            ErrorCode.INVALID_EVENT_CURSOR, "Event cursor cannot set this position"
        )
