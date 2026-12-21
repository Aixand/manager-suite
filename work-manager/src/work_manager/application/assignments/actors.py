from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.validation import (
    ActorPatch,
    ActorQueryInput,
    CreateActor,
    ExternalIdentityInput,
)
from work_manager.application.common import (
    canonical,
    check_version,
    creation_fingerprint,
    creation_key,
    invalid_reference,
    previous_creation,
    record_activity,
    require_defaults,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    resolve_creation_workspace,
    write_conflict,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.ports import (
    ActorStore,
    CreationResult,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import (
    ActorQuery,
    Page,
    PageQuery,
    SortDirection,
    SortField,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Pagination,
    Version,
    validate,
)
from work_manager.core.accountability import ExternalIdentity
from work_manager.core.documents import (
    actor_document,
    external_identity_document,
    workspace_document,
)
from work_manager.core.shared import (
    ActivityType,
    Actor,
    ActorKind,
    JsonObject,
    JsonValue,
    ResourceKind,
    ResourceRef,
    Title,
    WorkspaceDefaults,
    new_id,
    utc_now,
)

_ID = TypeAdapter(Identifier)
_VERSION = TypeAdapter(Version)
_CREATE = TypeAdapter(CreateActor)
_PATCH = TypeAdapter(ActorPatch)
_QUERY = TypeAdapter(ActorQueryInput)
_IDENTITY = TypeAdapter(ExternalIdentityInput)
_PAGE = TypeAdapter(Pagination)
_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "key",
        "kind",
        "created_at",
        "updated_at",
        "version",
        "active",
        "external_ref",
        "external_identities",
    }
)


def require_participant(
    repo: WorkRepository,
    scope: UUID,
    actor_id: UUID,
    *,
    active: bool = False,
    visible: bool = False,
) -> Actor:
    actor = repo.get_actor(actor_id)
    if (
        actor is None
        or actor.workspace_id != scope
        or (visible and not repo.allows_history and not actor.active)
    ):
        raise WorkManagerError(
            ErrorCode.ACTOR_NOT_FOUND,
            "Actor was not found in this workspace",
            {"actor_id": str(actor_id)},
        )
    if active and not actor.active:
        raise WorkManagerError(
            ErrorCode.ACTOR_INACTIVE, "Actor is inactive", {"actor_id": str(actor_id)}
        )
    return actor


def _save_actor(
    repo: WorkRepository,
    current: Actor,
    proposed: Actor,
    operator: UUID,
    event: ActivityType,
    ctx: CallerContext,
    *,
    extra: JsonObject | None = None,
) -> Actor:
    before = actor_document(current)
    if not extra and canonical(before) == canonical(actor_document(proposed)):
        return current
    value = replace(proposed, version=current.version + 1, updated_at=utc_now())
    if not repo.save_actor(value, current.version):
        raise write_conflict(current.version)
    record_activity(
        repo,
        value.workspace_id,
        operator,
        ResourceRef(ResourceKind.ACTOR, value.id),
        event,
        before,
        actor_document(value),
        ctx,
        extra_changes=extra,
        occurred_at=value.updated_at,
    )
    return value


def _reserve_identity(repo: ActorStore, value: ExternalIdentity) -> bool:
    current = repo.external_identity(
        value.workspace_id, value.namespace, value.external_id
    )
    if current is None:
        repo.add_external_identity(value)
        return True
    if current.actor_id == value.actor_id:
        return False
    raise WorkManagerError(
        ErrorCode.EXTERNAL_IDENTITY_CONFLICT,
        "External identity maps to another actor in this workspace",
        external_identity_document(value),
    )


@dataclass(slots=True)
class ActorOperations:
    _storage: Storage

    def create_actor(
        self,
        command: CreateActor,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> Actor:
        data, ctx = validate(_CREATE, command), caller_context(context)
        pairs = sorted(
            (ref["namespace"], ref["external_id"])
            for ref in data.get("external_identities", [])
        )
        if len(set(pairs)) != len(pairs):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "External identities must be distinct"
            )
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            workspace = require_workspace(repo, scope)
            operator = resolve_caller(repo, scope, ctx)
            history: list[JsonValue] = [
                {"namespace": name, "external_id": identifier}
                for name, identifier in pairs
            ]
            key = creation_key(
                "actor.create", str(scope), str(operator), idempotency_key
            )
            fingerprint = creation_fingerprint(
                {
                    "key": data["key"],
                    "name": data["name"],
                    "kind": data["kind"],
                    "description": data.get("description", ""),
                    "metadata": data.get("metadata", {}),
                    "external_identities": history,
                }
            )
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_participant(repo, scope, previous)
            require_writable_workspace(workspace)
            if repo.actor_by_key(scope, data["key"]) is not None:
                raise WorkManagerError(
                    ErrorCode.ACTOR_KEY_CONFLICT,
                    "Actor key already exists in this workspace",
                    {"key": data["key"]},
                )
            now = utc_now()
            actor = Actor(
                id=new_id(),
                workspace_id=scope,
                key=data["key"],
                name=Title(data["name"]),
                kind=ActorKind(data["kind"]),
                description=data.get("description", ""),
                created_at=now,
                updated_at=now,
                metadata=data.get("metadata", {}),
            )
            repo.add_actor(actor)
            for name, external_id in pairs:
                _reserve_identity(
                    repo, ExternalIdentity(scope, actor.id, name, external_id)
                )
            document = actor_document(actor)
            if history:
                document["external_identities"] = history
            record_activity(
                repo,
                scope,
                operator,
                ResourceRef(ResourceKind.ACTOR, actor.id),
                ActivityType.ACTOR_CREATED,
                {},
                document,
                ctx,
                occurred_at=now,
            )
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, actor.id))
            return actor

    def get_actor(self, workspace_id: UUID, actor_id: UUID) -> Actor:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_participant(repo, scope, identifier, visible=True)

    def list_actors(
        self, workspace_id: UUID, query: ActorQueryInput | None = None
    ) -> Page[Actor]:
        scope = validate(_ID, workspace_id)
        data = validate(_QUERY, {} if query is None else query)
        page = ActorQuery(
            kind=ActorKind(data["kind"]) if "kind" in data else None,
            key=data.get("key"),
            active=data.get("active"),
            sort=SortField(data.get("sort", "created_at")),
            direction=SortDirection(data.get("direction", "desc")),
            limit=data.get("limit", 50),
            offset=data.get("offset", 0),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_actors(scope, page)

    def update_actor(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        patch: ActorPatch,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Actor:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        data, version = (
            validate(_PATCH, patch, immutable=_IMMUTABLE),
            validate(_VERSION, expected_version),
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            current = require_participant(repo, scope, identifier)
            check_version(version, current.version)
            result = replace(
                current,
                name=Title(data["name"]) if "name" in data else current.name,
                description=data.get("description", current.description),
                metadata=data.get("metadata", current.metadata),
            )
            return _save_actor(
                repo, current, result, operator, ActivityType.ACTOR_UPDATED, ctx
            )

    def deactivate_actor(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Actor:
        return self._set_actor_active(
            workspace_id, actor_id, expected_version, context, reason, active=False
        )

    def reactivate_actor(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Actor:
        return self._set_actor_active(
            workspace_id, actor_id, expected_version, context, reason, active=True
        )

    def _set_actor_active(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        *,
        active: bool,
    ) -> Actor:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        version, ctx = (
            validate(_VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            current = require_participant(repo, scope, identifier)
            check_version(version, current.version)
            if (
                not active
                and require_defaults(repo, scope).system_actor_id == identifier
            ):
                raise WorkManagerError(
                    ErrorCode.ACTOR_REQUIRED_BY_DEFAULT,
                    "Replace the workspace default system actor before retiring it",
                    {"actor_id": str(identifier)},
                )
            event = (
                ActivityType.ACTOR_REACTIVATED
                if active
                else ActivityType.ACTOR_DEACTIVATED
            )
            return _save_actor(
                repo, current, replace(current, active=active), operator, event, ctx
            )

    def set_workspace_system_actor(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkspaceDefaults:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        version, ctx = (
            validate(_VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            require_writable_workspace(workspace)
            operator = resolve_caller(repo, scope, ctx)
            check_version(version, workspace.version)
            actor = require_participant(repo, scope, identifier, active=True)
            if actor.kind is not ActorKind.SYSTEM:
                raise invalid_reference("system_actor_id")
            defaults = require_defaults(repo, scope)
            if defaults.system_actor_id == identifier:
                return defaults
            changed = replace(
                workspace, version=workspace.version + 1, updated_at=utc_now()
            )
            if not repo.save_workspace(changed, workspace.version):
                raise write_conflict(workspace.version)
            repo.save_system_actor(scope, identifier)
            record_activity(
                repo,
                scope,
                operator,
                ResourceRef(ResourceKind.WORKSPACE, scope),
                ActivityType.WORKSPACE_SYSTEM_ACTOR_CHANGED,
                {
                    **workspace_document(workspace),
                    "system_actor_id": str(defaults.system_actor_id),
                },
                {**workspace_document(changed), "system_actor_id": str(identifier)},
                ctx,
                occurred_at=changed.updated_at,
            )
            return replace(defaults, system_actor_id=identifier)

    def add_actor_external_identity(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        identity: ExternalIdentityInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Actor:
        return self._change_identity(
            workspace_id,
            actor_id,
            identity,
            expected_version,
            context,
            reason,
            adding=True,
        )

    def remove_actor_external_identity(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        identity: ExternalIdentityInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Actor:
        return self._change_identity(
            workspace_id,
            actor_id,
            identity,
            expected_version,
            context,
            reason,
            adding=False,
        )

    def _change_identity(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        identity: ExternalIdentityInput,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        *,
        adding: bool,
    ) -> Actor:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        values, version = (
            validate(_IDENTITY, identity),
            validate(_VERSION, expected_version),
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            current = require_participant(repo, scope, identifier)
            check_version(version, current.version)
            identity_value = ExternalIdentity(
                scope, identifier, values["namespace"], values["external_id"]
            )
            if adding:
                if not _reserve_identity(repo, identity_value):
                    return current
                event = ActivityType.ACTOR_EXTERNAL_IDENTITY_ADDED
            else:
                stored = repo.external_identity(
                    scope, identity_value.namespace, identity_value.external_id
                )
                if stored != identity_value:
                    raise WorkManagerError(
                        ErrorCode.EXTERNAL_IDENTITY_NOT_FOUND,
                        "External identity was not found for this actor",
                    )
                repo.remove_external_identity(identity_value)
                event = ActivityType.ACTOR_EXTERNAL_IDENTITY_REMOVED
            document = external_identity_document(identity_value)
            return _save_actor(
                repo,
                current,
                current,
                operator,
                event,
                ctx,
                extra={
                    "external_identity": {
                        "before": None if adding else document,
                        "after": document if adding else None,
                    }
                },
            )

    def resolve_actor_by_external_identity(
        self, workspace_id: UUID, namespace: str, external_id: str
    ) -> Actor:
        scope = validate(_ID, workspace_id)
        values = validate(
            _IDENTITY, {"namespace": namespace, "external_id": external_id}
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            value = repo.external_identity(
                scope, values["namespace"], values["external_id"]
            )
            if value is None:
                raise WorkManagerError(
                    ErrorCode.EXTERNAL_IDENTITY_NOT_FOUND,
                    "External identity was not found in this workspace",
                )
            return require_participant(repo, scope, value.actor_id)

    def list_actor_external_identities(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: Pagination | None = None,
    ) -> Page[ExternalIdentity]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, actor_id)
        data = validate(_PAGE, {} if query is None else query)
        page = PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0))
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_participant(repo, scope, identifier)
            return repo.list_external_identities(scope, identifier, page)
