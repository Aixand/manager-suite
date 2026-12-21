from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from getpass import getuser
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.access import (
    Capability,
    CredentialInfo,
    IssuedCredential,
    Principal,
    WorkspaceGrant,
    new_credential,
)
from work_manager.application.common import require_actor
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.validation import Identifier, Name, Timestamp, validate
from work_manager.config import database_url
from work_manager.core.shared import new_id, utc_now
from work_manager.persistence.access_repository import AccessRepository
from work_manager.persistence.database import SqlAlchemyStorage, create_database_engine

_ID = TypeAdapter(Identifier)
_NAME = TypeAdapter(Name)
_DATE = TypeAdapter(Timestamp | None)
_FLAG = TypeAdapter(bool)
_CAPABILITIES = TypeAdapter(tuple[Capability, ...])


def _active_principal(access: AccessRepository, identifier: UUID) -> Principal:
    principal = access.principal(identifier)
    if principal is None or not principal.active:
        raise WorkManagerError(
            ErrorCode.RESOURCE_NOT_FOUND, "Active principal is unavailable"
        )
    return principal


class AccessAdmin:
    """Manage credentials through the local installation's administrative boundary."""

    def __init__(self, storage: SqlAlchemyStorage, administrator: str) -> None:
        self._storage = storage
        self._administrator = administrator

    def create_principal(
        self, name: str, *, installation_admin: bool = False
    ) -> Principal:
        value = Principal(
            new_id(), validate(_NAME, name), True, validate(_FLAG, installation_admin)
        )
        with self._storage.transaction(write=True) as repo:
            repo.access_repository().create_principal(value, self._administrator)
        return value

    def set_principal_active(self, principal_id: UUID, active: bool) -> Principal:
        identifier, enabled = validate(_ID, principal_id), validate(_FLAG, active)
        with self._storage.transaction(write=True) as repo:
            return repo.access_repository().set_principal_active(
                identifier, enabled, self._administrator
            )

    def grant_workspace(
        self,
        principal_id: UUID,
        workspace_id: UUID,
        actor_id: UUID,
        capabilities: tuple[Capability, ...],
    ) -> WorkspaceGrant:
        principal, workspace, actor = (
            validate(_ID, value) for value in (principal_id, workspace_id, actor_id)
        )
        grants = tuple(sorted(set(validate(_CAPABILITIES, capabilities))))
        if not grants or Capability.INSTALLATION_ADMIN in grants:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Supply one or more workspace capabilities"
            )
        with self._storage.transaction(write=True) as repo:
            access = repo.access_repository()
            _active_principal(access, principal)
            require_actor(repo, actor, workspace)
            return access.save_grant(
                WorkspaceGrant(principal, workspace, actor, grants), self._administrator
            )

    def revoke_workspace(self, principal_id: UUID, workspace_id: UUID) -> bool:
        principal, workspace = validate(_ID, principal_id), validate(_ID, workspace_id)
        with self._storage.transaction(write=True) as repo:
            return repo.access_repository().delete_grant(
                principal, workspace, self._administrator
            )

    def issue_credential(
        self, principal_id: UUID, *, expires_at: datetime | None = None
    ) -> IssuedCredential:
        identifier, expiry = validate(_ID, principal_id), validate(_DATE, expires_at)
        with self._storage.transaction(write=True) as repo:
            access = repo.access_repository()
            _active_principal(access, identifier)
            issued, verifier = new_credential(identifier, expiry)
            access.issue(issued.credential, verifier, self._administrator)
        return issued

    def revoke_credential(self, credential_id: UUID) -> CredentialInfo:
        identifier = validate(_ID, credential_id)
        with self._storage.transaction(write=True) as repo:
            return repo.access_repository().revoke(
                identifier, utc_now(), self._administrator
            )

    def rotate_credential(
        self, credential_id: UUID, *, expires_at: datetime | None = None
    ) -> IssuedCredential:
        identifier, expiry = validate(_ID, credential_id), validate(_DATE, expires_at)
        with self._storage.transaction(write=True) as repo:
            access = repo.access_repository()
            previous = access.revoke(identifier, utc_now(), self._administrator)
            _active_principal(access, previous.principal_id)
            issued, verifier = new_credential(previous.principal_id, expiry)
            access.issue(issued.credential, verifier, self._administrator)
        return issued


@contextmanager
def open_access_admin(database: Path) -> Generator[AccessAdmin, None, None]:
    """Open an initialized local SQLite installation using filesystem authority."""
    if not database.is_file():
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_NOT_READY, "Initialize the local database first"
        )
    engine = create_database_engine(database_url(database))
    try:
        yield AccessAdmin(SqlAlchemyStorage(engine), f"local:{getuser()}")
    finally:
        engine.dispose()
