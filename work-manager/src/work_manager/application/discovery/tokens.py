import base64
import binascii
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import UUID

from work_manager.application.common import canonical
from work_manager.application.discovery.validation import TIME
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.discovery import QueryReadCut
from work_manager.core.documents import timestamp
from work_manager.core.shared import JsonObject, utc_now

_TOKEN = re.compile(r"^[A-Za-z0-9_-]+[.][A-Za-z0-9_-]+$")


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    decoded = base64.b64decode(
        value + "=" * (-len(value) % 4), altchars=b"-_", validate=True
    )
    if _encode(decoded) != value:
        raise ValueError("Invalid base64 encoding")
    return decoded


def fingerprint(value: JsonObject) -> str:
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class ReadSession:
    scope: UUID
    actor: UUID
    generation: int
    key: bytes
    query_hash: str
    evaluated_at: datetime
    after: str | None = None

    def _sign(self, value: bytes) -> bytes:
        return hmac.digest(self.key, value, "sha256")

    @property
    def generation_token(self) -> str:
        return _encode(
            self._sign(f"generation:{self.scope}:{self.generation}".encode())
        )

    @property
    def read_cut(self) -> QueryReadCut:
        data = (
            f"cut:{self.generation_token}:{self.actor}:{self.query_hash}:"
            f"{timestamp(self.evaluated_at)}"
        )
        return QueryReadCut(_encode(self._sign(data.encode())), self.evaluated_at)

    def cursor(self, anchor: str) -> str:
        document: JsonObject = {
            "version": 1,
            "workspace": str(self.scope),
            "actor": str(self.actor),
            "generation": self.generation_token,
            "query": self.query_hash,
            "at": timestamp(self.evaluated_at),
            "after": anchor,
        }
        payload = _encode(canonical(document).encode("ascii"))
        return payload + "." + _encode(self._sign(payload.encode("ascii")))


def read_session(
    scope: UUID,
    actor: UUID,
    generation: int,
    key: bytes,
    query_hash: str,
    as_of: datetime | None = None,
    cursor: str | None = None,
) -> ReadSession:
    initial = ReadSession(scope, actor, generation, key, query_hash, as_of or utc_now())
    if cursor is None:
        return initial
    try:
        if len(cursor) > 4096 or _TOKEN.fullmatch(cursor) is None:
            raise ValueError("Invalid cursor format")
        payload, signature = cursor.split(".", 1)
        if not hmac.compare_digest(
            hmac.digest(key, payload.encode("ascii"), "sha256"), _decode(signature)
        ):
            raise ValueError("Invalid cursor signature")
        raw: object = json.loads(_decode(payload))
        if not isinstance(raw, dict):
            raise ValueError("Invalid cursor fields")
        data = cast(dict[str, object], raw)
        anchor = data.get("after")
        if data.get("version") != 1 or not isinstance(anchor, str):
            raise ValueError("Invalid cursor fields")
        at = TIME.validate_python(data["at"])
    except (TypeError, ValueError, KeyError, binascii.Error) as exc:
        raise WorkManagerError(ErrorCode.INVALID_CURSOR, "Cursor is invalid") from exc
    if data.get("workspace") != str(scope) or data.get("actor") != str(actor):
        raise WorkManagerError(
            ErrorCode.CURSOR_SCOPE_MISMATCH,
            "Cursor belongs to a different caller scope",
        )
    if data.get("query") != query_hash or (as_of is not None and as_of != at):
        raise WorkManagerError(
            ErrorCode.CURSOR_QUERY_MISMATCH, "Cursor does not match the effective query"
        )
    if data.get("generation") != initial.generation_token:
        raise WorkManagerError(
            ErrorCode.STALE_CURSOR, "Workspace changed after this cursor was issued"
        )
    return ReadSession(scope, actor, generation, key, query_hash, at, anchor)
