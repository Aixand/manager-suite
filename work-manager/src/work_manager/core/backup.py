from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class BackupManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    format: Literal["work-manager-installation-backup"] = (
        "work-manager-installation-backup"
    )
    format_version: Literal[1] = 1
    backup_id: UUID
    created_at: AwareDatetime
    producer_version: str
    database_kind: Literal["sqlite"] = "sqlite"
    database_file: Literal["installation.sqlite3"] = "installation.sqlite3"
    sqlite_version: str
    migration_revision: str
    size_bytes: Annotated[int, Field(gt=0)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    stream_generation: UUID


@dataclass(frozen=True, slots=True)
class RecoveryValidationResult:
    manifest: BackupManifest
    workspaces_checked: int
    event_count: int
    restored_stream_generation: UUID | None = None
