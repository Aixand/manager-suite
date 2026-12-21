from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import (
    check_version,
    record_activity,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    write_conflict,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.organization.rules import require_active
from work_manager.application.ports import (
    ActivityStore,
    HierarchyLifecycleStore,
    RelationshipMutationStore,
    RelationshipStore,
    Storage,
)
from work_manager.application.queries import Page, Visibility, WorkBlockerQuery
from work_manager.application.relationships.validation import (
    CreateWorkBlocker,
    WorkBlockerPatch,
    WorkBlockerQueryInput,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Version,
    to_references,
    validate,
)
from work_manager.application.work.mutations import category
from work_manager.core.documents import work_blocker_document
from work_manager.core.relationships import WorkBlocker
from work_manager.core.shared import (
    ActivityType,
    ResourceKind,
    ResourceRef,
    Title,
    new_id,
    utc_now,
)

_ID = TypeAdapter(Identifier)
_VERSION = TypeAdapter(Version)
_CREATE = TypeAdapter(CreateWorkBlocker)
_PATCH = TypeAdapter(WorkBlockerPatch)
_QUERY = TypeAdapter(WorkBlockerQueryInput)
_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "work_item_id",
        "version",
        "created_by",
        "created_at",
        "updated_at",
        "resolved_at",
        "resolved_by",
        "resolution_reason",
    }
)


def _require_blocker(
    repo: RelationshipStore, scope: UUID, identifier: UUID
) -> WorkBlocker:
    value = repo.get_work_blocker(scope, identifier)
    if value is None:
        raise WorkManagerError(
            ErrorCode.BLOCKER_NOT_FOUND,
            "Work blocker was not found in this workspace",
            {"blocker_id": str(identifier)},
        )
    return value


def _check_blockable(repo: HierarchyLifecycleStore, scope: UUID, item_id: UUID) -> None:
    item = require_work_item(repo, scope, item_id)
    require_active(repo, ResourceKind.WORK_ITEM, item)
    if category(repo, item).terminal:
        raise WorkManagerError(
            ErrorCode.TERMINAL_WORK_ITEM, "Terminal work cannot receive active blockers"
        )


def _record_blocker(
    repo: ActivityStore,
    value: WorkBlocker,
    previous: WorkBlocker | None,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
) -> None:
    record_activity(
        repo,
        value.workspace_id,
        actor,
        ResourceRef(ResourceKind.WORK_BLOCKER, value.id),
        event,
        work_blocker_document(previous) if previous else {},
        work_blocker_document(value),
        ctx,
        include_unchanged=("work_item_id",),
        occurred_at=value.updated_at,
    )


def _save_blocker(
    repo: RelationshipMutationStore,
    current: WorkBlocker,
    proposed: WorkBlocker,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
) -> WorkBlocker:
    if proposed == current:
        return current
    value = replace(proposed, updated_at=utc_now(), version=current.version + 1)
    if not repo.save_work_blocker(value, current.version):
        raise write_conflict(current.version)
    _record_blocker(repo, value, current, actor, event, ctx)
    return value


@dataclass(slots=True)
class WorkBlockerOperations:
    _storage: Storage

    def create_work_blocker(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: CreateWorkBlocker,
        context: CallerContext | None = None,
    ) -> WorkBlocker:
        scope, item_id = validate(_ID, workspace_id), validate(_ID, work_item_id)
        ctx, data = caller_context(context), validate(_CREATE, command)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            _check_blockable(repo, scope, item_id)
            now = utc_now()
            value = WorkBlocker(
                id=new_id(),
                workspace_id=scope,
                work_item_id=item_id,
                title=Title(data["title"]),
                description=data.get("description", ""),
                references=to_references(data.get("references", [])),
                created_by=actor,
                created_at=now,
                updated_at=now,
            )
            repo.add_work_blocker(value)
            _record_blocker(
                repo, value, None, actor, ActivityType.WORK_BLOCKER_CREATED, ctx
            )
            return value

    def get_work_blocker(self, workspace_id: UUID, blocker_id: UUID) -> WorkBlocker:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, blocker_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return _require_blocker(repo, scope, identifier)

    def list_work_blockers(
        self,
        workspace_id: UUID,
        query: WorkBlockerQueryInput | None = None,
    ) -> Page[WorkBlocker]:
        scope = validate(_ID, workspace_id)
        data = validate(_QUERY, {} if query is None else query)
        page = WorkBlockerQuery(
            work_item_id=data.get("work_item_id"),
            resolution_state=Visibility(data.get("resolution_state", "active")),
            limit=data.get("limit", 50),
            offset=data.get("offset", 0),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if page.work_item_id is not None:
                require_work_item(repo, scope, page.work_item_id)
            return repo.list_work_blockers(scope, page)

    def update_work_blocker(
        self,
        workspace_id: UUID,
        blocker_id: UUID,
        patch: WorkBlockerPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkBlocker:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, blocker_id)
        expected = validate(_VERSION, expected_version)
        ctx, data = (
            caller_context(context),
            validate(_PATCH, patch, immutable=_IMMUTABLE),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = _require_blocker(repo, scope, identifier)
            check_version(expected, current.version)
            proposed = replace(
                current,
                title=Title(data["title"]) if "title" in data else current.title,
                description=data.get("description", current.description),
                references=to_references(data["references"])
                if "references" in data
                else current.references,
            )
            return _save_blocker(
                repo, current, proposed, actor, ActivityType.WORK_BLOCKER_UPDATED, ctx
            )

    def resolve_work_blocker(
        self,
        workspace_id: UUID,
        blocker_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkBlocker:
        return self._change_resolution(
            workspace_id, blocker_id, expected_version, context, reason, resolving=True
        )

    def reopen_work_blocker(
        self,
        workspace_id: UUID,
        blocker_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkBlocker:
        return self._change_resolution(
            workspace_id, blocker_id, expected_version, context, reason, resolving=False
        )

    def _change_resolution(
        self,
        workspace_id: UUID,
        blocker_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        *,
        resolving: bool,
    ) -> WorkBlocker:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, blocker_id)
        expected = validate(_VERSION, expected_version)
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = _require_blocker(repo, scope, identifier)
            check_version(expected, current.version)
            if resolving == (current.resolved_at is not None):
                return current
            if resolving:
                proposed = replace(
                    current,
                    resolved_at=utc_now(),
                    resolved_by=actor,
                    resolution_reason=ctx.get("reason"),
                )
                event = ActivityType.WORK_BLOCKER_RESOLVED
            else:
                _check_blockable(repo, scope, current.work_item_id)
                proposed = replace(
                    current, resolved_at=None, resolved_by=None, resolution_reason=None
                )
                event = ActivityType.WORK_BLOCKER_REOPENED
            return _save_blocker(repo, current, proposed, actor, event, ctx)
