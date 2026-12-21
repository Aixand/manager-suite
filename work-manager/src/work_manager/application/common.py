import hashlib
import json
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import (
    ActivityStore,
    ActorStore,
    CallerStore,
    CreationKey,
    CreationResult,
    CreationStore,
    WorkItemStore,
    WorkspaceLookup,
    WorkspaceStore,
)
from work_manager.application.validation import CallerContext, IdempotencyKey, validate
from work_manager.core.history import diff_documents
from work_manager.core.history_documents import definition_fields
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    Actor,
    ActorKind,
    JsonObject,
    JsonValue,
    ResourceRef,
    Workspace,
    WorkspaceDefaults,
    new_id,
    utc_now,
)
from work_manager.core.work import WorkItem

_KEY = TypeAdapter(IdempotencyKey)


def canonical(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def creation_fingerprint(value: JsonObject) -> str:
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


def creation_key(
    operation: str, scope: str, caller: str, key: str | None
) -> CreationKey | None:
    if key is None:
        return None
    return CreationKey(operation, scope, caller, validate(_KEY, key))


def previous_creation_record(
    repo: CreationStore, key: CreationKey | None, fingerprint: str
) -> CreationResult | None:
    previous = repo.get_creation(key) if key else None
    if previous is None:
        return None
    if previous.fingerprint != fingerprint:
        raise WorkManagerError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Idempotency key was used with different input",
        )
    return previous


def previous_creation(
    repo: CreationStore, key: CreationKey | None, fingerprint: str
) -> UUID | None:
    previous = previous_creation_record(repo, key, fingerprint)
    return previous.resource_id if previous is not None else None


def require_workspace(repo: WorkspaceLookup, workspace_id: UUID) -> Workspace:
    workspace = repo.get_workspace(workspace_id)
    if workspace is None:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_NOT_FOUND,
            "Workspace was not found",
            {"workspace_id": str(workspace_id)},
        )
    return workspace


def require_work_item(
    repo: WorkItemStore, workspace_id: UUID, item_id: UUID
) -> WorkItem:
    item = repo.get_work_item(workspace_id, item_id)
    if item is None:
        raise item_not_found(item_id)
    return item


def item_not_found(item_id: UUID) -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.RESOURCE_NOT_FOUND,
        "Work item was not found in this workspace",
        {"work_item_id": str(item_id)},
    )


def require_writable_workspace(workspace: Workspace) -> None:
    if workspace.archived_at is not None:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_ARCHIVED,
            "Workspace is archived",
            {"workspace_id": str(workspace.id)},
        )


def require_defaults(repo: WorkspaceStore, workspace_id: UUID) -> WorkspaceDefaults:
    defaults = repo.get_defaults(workspace_id)
    if defaults is None:
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_ERROR, "Workspace defaults are unavailable"
        )
    return defaults


def _installation_workspace(repo: WorkspaceStore) -> UUID:
    workspace_id = repo.default_workspace_id()
    if workspace_id is None:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_NOT_FOUND,
            "Default workspace is unavailable. Initialize storage first",
        )
    return workspace_id


def invalid_reference(field: str) -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.INVALID_REFERENCE,
        "Referenced resource is unavailable in this workspace",
        {"field": field},
    )


def require_actor(
    repo: ActorStore, actor_id: UUID, workspace_id: UUID | None = None
) -> Actor:
    actor = repo.get_actor(actor_id)
    if (
        actor is None
        or not actor.active
        or (workspace_id is not None and actor.workspace_id != workspace_id)
    ):
        raise invalid_reference("actor_id")
    return actor


def _scope(workspace_id: UUID, context: CallerContext) -> None:
    if "workspace_id" in context and context["workspace_id"] != workspace_id:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_MISMATCH, "Caller context refers to another workspace"
        )


def resolve_caller(
    repo: CallerStore, workspace_id: UUID, context: CallerContext
) -> UUID:
    _scope(workspace_id, context)
    if "actor_id" in context:
        return require_actor(repo, context["actor_id"], workspace_id).id
    default_id = require_defaults(repo, workspace_id).system_actor_id
    actor = repo.get_actor(default_id)
    if (
        actor is None
        or actor.workspace_id != workspace_id
        or not actor.active
        or actor.kind is not ActorKind.SYSTEM
    ):
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_ERROR, "Workspace default system actor is unavailable"
        )
    return actor.id


def check_version(expected: int, actual: int) -> None:
    if expected != actual:
        raise WorkManagerError(
            ErrorCode.VERSION_CONFLICT,
            "Resource version has changed",
            {"expected": expected, "actual": actual},
        )


def write_conflict(expected: int) -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.VERSION_CONFLICT,
        "Resource version has changed",
        {"expected": expected},
    )


def record_activity(
    repo: ActivityStore,
    workspace_id: UUID,
    actor_id: UUID,
    target: ResourceRef,
    event_type: ActivityType,
    before: JsonObject,
    after: JsonObject,
    context: CallerContext,
    *,
    include_unchanged: tuple[str, ...] = (),
    extra_changes: JsonObject | None = None,
    occurred_at: datetime | None = None,
    restored_from_revision_id: UUID | None = None,
    correction: bool = False,
) -> None:
    changes: JsonObject = {
        name: {"before": before.get(name), "after": after.get(name)}
        for name in sorted(before.keys() | after.keys())
        if name in include_unchanged
        or canonical(before.get(name)) != canonical(after.get(name))
    }
    if extra_changes is not None:
        changes.update(extra_changes)
    detail_before, detail_after = dict(before), dict(after)
    for field, delta in (extra_changes or {}).items():
        if isinstance(delta, dict):
            if "before" in delta:
                detail_before[field] = delta["before"]
            if "after" in delta:
                detail_after[field] = delta["after"]
    provenance = after.get("provenance")
    source_actor = after.get("source_actor_id") or (
        provenance.get("source_actor_id") if isinstance(provenance, dict) else None
    )
    repo.add_activity(
        ActivityEvent(
            id=new_id(),
            workspace_id=workspace_id,
            target=target,
            actor_id=actor_id,
            event_type=event_type,
            occurred_at=occurred_at or utc_now(),
            changes=changes,
            reason=context.get("reason"),
            correlation_id=context.get("correlation_id"),
            field_changes=diff_documents(
                detail_before,
                detail_after,
                definition_fields=definition_fields(target.kind),
            ),
            restored_from_revision_id=restored_from_revision_id,
            correction=correction,
            source_actor_id=UUID(source_actor)
            if isinstance(source_actor, str)
            else None,
        )
    )


def resolve_creation_workspace(
    repo: CallerStore, workspace_id: UUID | None, ctx: CallerContext
) -> UUID:
    requested = workspace_id or ctx.get("workspace_id")
    if requested is not None:
        return requested
    if "actor_id" in ctx:
        return require_actor(repo, ctx["actor_id"]).workspace_id
    return _installation_workspace(repo)
