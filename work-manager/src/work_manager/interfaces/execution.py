from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import UUID

from work_manager.application.access import (
    Capability,
    RequestContext,
    VerifiedCaller,
    WorkspaceGrant,
    authorize_grant,
)
from work_manager.application.common import creation_key
from work_manager.application.context import DEFAULT_MAX_BATCH_SIZE
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import WorkRepository
from work_manager.application.productivity import BoundStorage
from work_manager.application.queries import Page
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext, CreateWorkspace
from work_manager.config import database_url
from work_manager.core.shared import Workspace
from work_manager.persistence.database import SqlAlchemyStorage, create_database_engine
from work_manager.persistence.repository import SqlAlchemyWorkRepository


@dataclass(frozen=True, slots=True)
class AuthorizedApplication:
    manager: WorkManager
    context: CallerContext
    caller: VerifiedCaller
    grant: WorkspaceGrant

    def idempotency_key(self, key: str | None) -> str | None:
        return public_idempotency_key(self.caller, key)

    def require(self, *capabilities: Capability) -> None:
        authorize_grant(self.grant, frozenset(capabilities))


def public_idempotency_key(caller: VerifiedCaller, key: str | None) -> str | None:
    if key is None:
        return None
    return f"remote:{caller.principal.id}:{sha256(key.encode('utf-8')).hexdigest()}"


def ensure_command_scope(workspace: UUID, command_scope: UUID | None) -> None:
    if command_scope is not None and workspace != command_scope:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_MISMATCH,
            "Command workspace must match the requested workspace",
        )


@dataclass(frozen=True, slots=True)
class VerifiedOAuthIdentity:
    """Principal resolved by the configured OAuth verifier."""

    principal_id: UUID


class PublicOperationStorage(BoundStorage):
    def __init__(self, repo: SqlAlchemyWorkRepository, *, writable: bool) -> None:
        super().__init__(repo, writable=writable)
        self._transaction_repo = repo

    @contextmanager
    def transaction(
        self, *, write: bool = False
    ) -> Generator[WorkRepository, None, None]:
        if write and self.writable:
            with self._transaction_repo.public_write() as repo:
                yield repo
        else:
            with super().transaction(write=write) as repo:
                yield repo


class PublicApplication:
    """Authorize and execute an operation under the same database transaction."""

    def __init__(
        self,
        storage: SqlAlchemyStorage,
        *,
        maximum_bulk_commands: int = DEFAULT_MAX_BATCH_SIZE,
    ) -> None:
        self._storage = storage
        self._maximum_bulk_commands = maximum_bulk_commands

    def ready(self) -> bool:
        return self._storage.ready()

    @contextmanager
    def _transaction(
        self, *, write: bool = False, deadline: float | None = None
    ) -> Generator[SqlAlchemyWorkRepository, None, None]:
        _check_deadline(deadline)
        with self._storage.transaction(write=write) as repo:
            _check_deadline(deadline)
            if deadline is not None:
                repo.bind_deadline_check(lambda: _check_deadline(deadline))
            yield repo
            _check_deadline(deadline)

    def list_workspaces(
        self,
        token: str | None,
        limit: int,
        offset: int,
        *,
        deadline: float | None = None,
    ) -> Page[Workspace]:
        with self._transaction(deadline=deadline) as repo:
            access = repo.access_repository()
            caller = access.authenticate_bearer(token)
            return access.visible_workspaces(caller.principal.id, limit, offset)

    def create_workspace(
        self,
        token: str | None,
        command: CreateWorkspace,
        request: RequestContext,
        *,
        idempotency_key: str | None = None,
        deadline: float | None = None,
    ) -> Workspace:
        with self._transaction(write=True, deadline=deadline) as repo:
            access = repo.access_repository()
            caller = access.authenticate_bearer(token)
            if not caller.principal.installation_admin:
                raise WorkManagerError(
                    ErrorCode.CAPABILITY_REQUIRED,
                    "Installation administration is required",
                )
            translated = public_idempotency_key(caller, idempotency_key)
            key = creation_key(
                "workspace.create", "installation", "installation", translated
            )
            previous = repo.get_creation(key) if key is not None else None
            if previous is not None:
                authorize_grant(
                    access.grant(caller.principal.id, previous.resource_id),
                    frozenset({Capability.WRITE}),
                )
            repo.bind_public_caller(caller, request, allow_history=True)
            manager = WorkManager(
                BoundStorage(repo, writable=True),
                max_batch_size=self._maximum_bulk_commands,
            )
            context: CallerContext = {}
            if request.correlation_id is not None:
                context["correlation_id"] = request.correlation_id
            if request.reason is not None:
                context["reason"] = request.reason
            result = manager.create_workspace(
                command, context, idempotency_key=translated
            )
            if previous is None:
                defaults = manager.get_workspace_defaults(result.id)
                capabilities = tuple(
                    value
                    for value in Capability
                    if value is not Capability.INSTALLATION_ADMIN
                )
                access.save_grant(
                    WorkspaceGrant(
                        caller.principal.id,
                        result.id,
                        defaults.system_actor_id,
                        capabilities,
                    ),
                    f"principal:{caller.principal.id}",
                )
            return result

    @contextmanager
    def workspace(
        self,
        token: str | VerifiedOAuthIdentity | None,
        workspace_id: UUID,
        required: frozenset[Capability],
        request: RequestContext,
        *,
        write: bool = False,
        deadline: float | None = None,
    ) -> Generator[AuthorizedApplication, None, None]:
        with self._transaction(write=write, deadline=deadline) as repo:
            access = repo.access_repository()
            if isinstance(token, VerifiedOAuthIdentity):
                principal = access.principal(token.principal_id)
                if principal is None or not principal.active:
                    raise WorkManagerError(
                        ErrorCode.INVALID_CREDENTIAL, "OAuth principal is unavailable"
                    )
                caller = VerifiedCaller(principal)
            else:
                caller = access.authenticate_bearer(token)
            grant = authorize_grant(
                access.grant(caller.principal.id, workspace_id), required
            )
            actor = repo.get_actor(grant.actor_id)
            if actor is None or actor.workspace_id != workspace_id or not actor.active:
                raise WorkManagerError(
                    ErrorCode.ACTOR_MAPPING_REQUIRED,
                    "The caller has no active actor mapping for this workspace",
                )
            repo.bind_public_caller(
                caller,
                request,
                allow_history=Capability.HISTORY_READ in grant.capabilities,
            )
            yield AuthorizedApplication(
                WorkManager(
                    PublicOperationStorage(repo, writable=write),
                    max_batch_size=self._maximum_bulk_commands,
                ),
                request.canonical(grant),
                caller,
                grant,
            )


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and monotonic() >= deadline:
        raise WorkManagerError(
            ErrorCode.SERVICE_UNAVAILABLE, "The request deadline elapsed"
        )


@contextmanager
def open_public_application(
    database: Path,
    *,
    maximum_bulk_commands: int = DEFAULT_MAX_BATCH_SIZE,
) -> Generator[PublicApplication, None, None]:
    if not database.is_file():
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_NOT_READY, "Initialize the local database first"
        )
    engine = create_database_engine(database_url(database))
    try:
        yield PublicApplication(
            SqlAlchemyStorage(engine), maximum_bulk_commands=maximum_bulk_commands
        )
    finally:
        engine.dispose()
