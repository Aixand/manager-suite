from dataclasses import dataclass, replace
from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.operations import require_assignment
from work_manager.application.common import (
    canonical,
    check_version,
    creation_fingerprint,
    creation_key,
    previous_creation,
    record_activity,
    require_actor,
    require_defaults,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    resolve_creation_workspace,
    write_conflict,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.queries import work_query
from work_manager.application.organization.navigation import (
    hierarchy_page,
    historical_view,
)
from work_manager.application.organization.rules import (
    reordered_position,
    require_active,
    validate_parent,
    visible_work_item,
)
from work_manager.application.organization.validation import OrganizationPageInput
from work_manager.application.ports import (
    CreationResult,
    ItemMutationStore,
    Storage,
    WorkItemStore,
    WorkRepository,
)
from work_manager.application.queries import (
    LeafKind,
    Page,
    PageQuery,
    ResourceQuery,
    SortDirection,
    SortField,
    Visibility,
    WorkItemQuery,
)
from work_manager.application.validation import (
    ActivityQueryInput,
    CallerContext,
    CreateWorkItem,
    CreateWorkspace,
    Identifier,
    Name,
    Version,
    WorkItemPatch,
    WorkItemQueryInput,
    WorkspacePatch,
    WorkspaceQueryInput,
    to_provenance,
    validate,
)
from work_manager.application.work.mutations import WorkDraft, create_item, save_item
from work_manager.core.documents import (
    workspace_document,
)
from work_manager.core.lifecycle import (
    BUILTIN_STATUSES,
    LifecycleConfiguration,
    LifecycleDefaults,
    TransitionMode,
)
from work_manager.core.organization import position_between
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    Actor,
    ActorKind,
    ResourceKind,
    ResourceRef,
    Title,
    Workspace,
    WorkspaceDefaults,
    new_id,
    utc_now,
)
from work_manager.core.work import (
    StatusDefinition,
    WorkItem,
    WorkKind,
    WorkType,
)

_ID = TypeAdapter(Identifier)
_FLAG = TypeAdapter(bool)
_OPTIONAL_ID = TypeAdapter(Identifier | None)
_TYPE_KEY = TypeAdapter(Name)
_LEAF_KIND = TypeAdapter(Literal["structural", "visible"])
_VERSION = TypeAdapter(Version)
_CONTEXT = TypeAdapter(CallerContext)
_CREATE_WORKSPACE = TypeAdapter(CreateWorkspace)
_CREATE_ITEM = TypeAdapter(CreateWorkItem)
_WORKSPACE_QUERY = TypeAdapter(WorkspaceQueryInput)
_WORKSPACE_PATCH = TypeAdapter(WorkspacePatch)
_ITEM_PATCH = TypeAdapter(WorkItemPatch)
_ACTIVITY_QUERY = TypeAdapter(ActivityQueryInput)
_WORKSPACE_IMMUTABLE = frozenset(
    {
        "id",
        "created_at",
        "updated_at",
        "created_by",
        "version",
        "archived_at",
        "deleted_at",
    }
)
_ITEM_IMMUTABLE = _WORKSPACE_IMMUTABLE | {
    "workspace_id",
    "definition_revision",
    "parent_id",
    "position",
    "status_id",
    "status",
    "type_id",
    "kind",
    "started_at",
    "completed_at",
    "cancelled_at",
    "status_changed_at",
    "result",
    "maturity",
    "disposition",
    "provenance",
    "planning",
    "progress",
}


@dataclass(frozen=True, slots=True)
class InitializationResult:
    defaults: WorkspaceDefaults
    created: bool


def _provision_workspace(
    repo: WorkRepository,
    command: CreateWorkspace,
    context: CallerContext,
    caller: Actor | None = None,
) -> tuple[Workspace, WorkspaceDefaults]:
    now = utc_now()
    workspace_id = new_id()
    system = Actor(
        id=new_id(),
        workspace_id=workspace_id,
        key="system",
        name=Title("System"),
        kind=ActorKind.SYSTEM,
        created_at=now,
        updated_at=now,
    )
    creator = system
    if caller is not None:
        creator_id = new_id()
        creator = Actor(
            id=creator_id,
            key=caller.key if caller.key != system.key else f"actor-{creator_id.hex}",
            workspace_id=workspace_id,
            name=caller.name,
            kind=caller.kind,
            created_at=now,
            updated_at=now,
            external_ref=str(caller.id),
        )
    workspace = Workspace(
        id=workspace_id,
        name=Title(command["name"]),
        description=command.get("description", ""),
        metadata=command.get("metadata", {}),
        created_at=now,
        updated_at=now,
        created_by=creator.id,
    )
    repo.add_workspace(workspace)
    repo.add_actor(system)
    if creator is not system:
        repo.add_actor(creator)
    types = {
        kind: WorkType(
            id=new_id(),
            workspace_id=workspace_id,
            key=kind.value,
            name=kind.value.title(),
        )
        for kind in WorkKind
    }
    for work_type in types.values():
        repo.add_work_type(work_type)
    statuses = {
        key: StatusDefinition(
            id=new_id(),
            workspace_id=workspace_id,
            key=key,
            name=name,
            category=category,
            position=position,
            created_at=now,
            updated_at=now,
        )
        for key, name, category, position in BUILTIN_STATUSES
    }
    for status in statuses.values():
        repo.add_status(status)
    defaults = WorkspaceDefaults(
        workspace_id, system.id, types[WorkKind.TASK].id, statuses["pending"].id
    )
    repo.add_defaults(defaults)
    repo.add_lifecycle_config(
        LifecycleConfiguration(
            workspace_id,
            TransitionMode.FLEXIBLE,
            LifecycleDefaults(
                initial_status_id=statuses["pending"].id,
                start_status_id=statuses["in_progress"].id,
                pause_status_id=statuses["paused"].id,
                resume_status_id=statuses["in_progress"].id,
                completion_status_id=statuses["completed"].id,
                cancellation_status_id=statuses["cancelled"].id,
                reopen_status_id=statuses["pending"].id,
            ),
            1,
        )
    )
    record_activity(
        repo,
        workspace_id,
        creator.id,
        ResourceRef(ResourceKind.WORKSPACE, workspace_id),
        ActivityType.WORKSPACE_CREATED,
        {},
        workspace_document(workspace),
        context,
    )
    return workspace, defaults


@dataclass(slots=True)
class WorkOperations:
    _storage: Storage

    def initialize_storage(self) -> InitializationResult:
        with self._storage.initialize() as repo:
            existing = repo.default_workspace_id()
            if existing is not None:
                return InitializationResult(
                    require_defaults(repo, existing), created=False
                )
            workspace, defaults = _provision_workspace(repo, {"name": "Default"}, {})
            repo.set_default_workspace(workspace.id)
            return InitializationResult(defaults, created=True)

    def create_workspace(
        self,
        command: CreateWorkspace,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> Workspace:
        data = validate(_CREATE_WORKSPACE, command)
        caller_context = validate(_CONTEXT, {} if context is None else context)
        fingerprint = creation_fingerprint(
            {
                "name": data["name"],
                "description": data.get("description", ""),
                "metadata": data.get("metadata", {}),
            }
        )
        with self._storage.transaction(write=True) as repo:
            caller: Actor | None = None
            if "actor_id" in caller_context:
                caller = require_actor(
                    repo, caller_context["actor_id"], caller_context.get("workspace_id")
                )
            elif "workspace_id" in caller_context:
                parent_scope = caller_context["workspace_id"]
                require_workspace(repo, parent_scope)
                caller = require_actor(
                    repo,
                    require_defaults(repo, parent_scope).system_actor_id,
                    parent_scope,
                )
            key = creation_key(
                "workspace.create",
                "installation",
                str(caller.id) if caller else "installation",
                idempotency_key,
            )
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_workspace(repo, previous)
            workspace, _ = _provision_workspace(repo, data, caller_context, caller)
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, workspace.id))
            return workspace

    def get_workspace(
        self, workspace_id: UUID, *, include_archived: bool = False
    ) -> Workspace:
        workspace_id = validate(_ID, workspace_id)
        include_archived = validate(_FLAG, include_archived)
        with self._storage.transaction() as repo:
            workspace = require_workspace(repo, workspace_id)
            if workspace.archived_at is not None and not include_archived:
                raise WorkManagerError(
                    ErrorCode.WORKSPACE_NOT_FOUND,
                    "Workspace was not found",
                    {"workspace_id": str(workspace_id)},
                )
            return workspace

    def list_workspaces(
        self, query: WorkspaceQueryInput | None = None
    ) -> Page[Workspace]:
        q = validate(_WORKSPACE_QUERY, {} if query is None else query)
        page = ResourceQuery(
            limit=q.get("limit", 50),
            offset=q.get("offset", 0),
            sort=SortField(q.get("sort", "created_at")),
            direction=SortDirection(q.get("direction", "desc")),
            archive_state=Visibility(q.get("archive_state", "active")),
        )
        with self._storage.transaction() as repo:
            return repo.list_workspaces(page)

    def get_workspace_defaults(self, workspace_id: UUID) -> WorkspaceDefaults:
        workspace_id = validate(_ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace_id)
            return require_defaults(repo, workspace_id)

    def list_work_types(self, workspace_id: UUID) -> list[WorkType]:
        workspace_id = validate(_ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace_id)
            return repo.list_work_types(workspace_id)

    def update_workspace(
        self,
        workspace_id: UUID,
        patch: WorkspacePatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Workspace:
        workspace_id = validate(_ID, workspace_id)
        data = validate(_WORKSPACE_PATCH, patch, immutable=_WORKSPACE_IMMUTABLE)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            current = require_workspace(repo, workspace_id)
            actor = resolve_caller(repo, workspace_id, ctx)
            check_version(expected, current.version)
            require_writable_workspace(current)
            proposed = replace(
                current,
                name=Title(data["name"]) if "name" in data else current.name,
                description=data.get("description", current.description),
                metadata=data.get("metadata", current.metadata),
            )
            if canonical(workspace_document(current)) == canonical(
                workspace_document(proposed)
            ):
                return current
            return self._save_workspace(
                repo, current, proposed, actor, ActivityType.WORKSPACE_UPDATED, ctx
            )

    def archive_workspace(
        self,
        workspace_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Workspace:
        return self._change_workspace_archive(
            workspace_id, expected_version, context, archive=True
        )

    def unarchive_workspace(
        self,
        workspace_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Workspace:
        return self._change_workspace_archive(
            workspace_id, expected_version, context, archive=False
        )

    def _change_workspace_archive(
        self,
        workspace_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        *,
        archive: bool,
    ) -> Workspace:
        workspace_id = validate(_ID, workspace_id)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            current = require_workspace(repo, workspace_id)
            actor = resolve_caller(repo, workspace_id, ctx)
            check_version(expected, current.version)
            if (current.archived_at is not None) == archive:
                return current
            proposed = replace(current, archived_at=utc_now() if archive else None)
            event = (
                ActivityType.WORKSPACE_ARCHIVED
                if archive
                else ActivityType.WORKSPACE_UNARCHIVED
            )
            return self._save_workspace(repo, current, proposed, actor, event, ctx)

    @staticmethod
    def _save_workspace(
        repo: WorkRepository,
        current: Workspace,
        proposed: Workspace,
        actor: UUID,
        event: ActivityType,
        context: CallerContext,
    ) -> Workspace:
        updated = replace(proposed, version=current.version + 1, updated_at=utc_now())
        if not repo.save_workspace(updated, current.version):
            raise write_conflict(current.version)
        record_activity(
            repo,
            current.id,
            actor,
            ResourceRef(ResourceKind.WORKSPACE, current.id),
            event,
            workspace_document(current),
            workspace_document(updated),
            context,
        )
        return updated

    def create_work_item(
        self,
        command: CreateWorkItem,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        return self._create_work_item(command, context, idempotency_key, None, None)

    def create_child_work_item(
        self,
        workspace_id: UUID,
        parent_id: UUID,
        command: CreateWorkItem,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        return self._create_work_item(
            command,
            context,
            idempotency_key,
            validate(_ID, workspace_id),
            validate(_ID, parent_id),
        )

    def _create_work_item(
        self,
        command: CreateWorkItem,
        context: CallerContext | None,
        idempotency_key: str | None,
        scope: UUID | None,
        parent_id: UUID | None,
    ) -> WorkItem:
        data = validate(_CREATE_ITEM, command)
        ctx = validate(_CONTEXT, {} if context is None else context)
        provenance = to_provenance(data.get("provenance"))
        with self._storage.transaction(write=True) as repo:
            explicit_workspace = data.get("workspace_id")
            if (
                scope is not None
                and explicit_workspace is not None
                and scope != explicit_workspace
            ):
                raise WorkManagerError(
                    ErrorCode.WORKSPACE_MISMATCH,
                    "Child creation must use its parent's workspace",
                )
            workspace_id = resolve_creation_workspace(
                repo, scope or explicit_workspace, ctx
            )
            workspace = require_workspace(repo, workspace_id)
            actor = resolve_caller(repo, workspace_id, ctx)
            defaults = require_defaults(repo, workspace_id)
            draft = WorkDraft(
                title=data["title"],
                description=data.get("description", ""),
                type_id=data.get("type_id", defaults.work_type_id),
                metadata=data.get("metadata", {}),
                provenance=provenance,
                parent_id=parent_id,
            )
            fingerprint = creation_fingerprint(draft.document())
            key = creation_key(
                "work_item.create", str(workspace_id), str(actor), idempotency_key
            )
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_work_item(repo, workspace_id, previous)
            require_writable_workspace(workspace)
            item = create_item(
                repo,
                workspace_id,
                actor,
                draft,
                ActivityType.WORK_ITEM_CREATED,
                ctx,
                utc_now(),
            )
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, item.id))
            return item

    def get_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> WorkItem:
        workspace_id = validate(_ID, workspace_id)
        work_item_id = validate(_ID, work_item_id)
        view = historical_view(include_archived, include_deleted)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace_id)
            return visible_work_item(repo, workspace_id, work_item_id, view)

    def list_work_items(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        workspace_id = validate(_ID, workspace_id)
        page = work_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace_id)
            return repo.list_work_items(workspace_id, page)

    def update_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        patch: WorkItemPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        workspace_id = validate(_ID, workspace_id)
        work_item_id = validate(_ID, work_item_id)
        data = validate(_ITEM_PATCH, patch, immutable=_ITEM_IMMUTABLE)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, workspace_id))
            actor = resolve_caller(repo, workspace_id, ctx)
            current = require_work_item(repo, workspace_id, work_item_id)
            check_version(expected, current.version)
            require_active(repo, ResourceKind.WORK_ITEM, current)
            proposed = replace(
                current,
                title=Title(data["title"]) if "title" in data else current.title,
                description=data.get("description", current.description),
                intent=data.get("intent", current.intent),
                expected_outcome=data.get("expected_outcome", current.expected_outcome),
                metadata=data.get("metadata", current.metadata),
            )
            return self._save_work_item(
                repo, current, proposed, actor, ActivityType.WORK_ITEM_UPDATED, ctx
            )

    def archive_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        return self._change_item_state(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            ActivityType.WORK_ITEM_ARCHIVED,
        )

    def unarchive_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        return self._change_item_state(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            ActivityType.WORK_ITEM_UNARCHIVED,
        )

    def delete_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        return self._change_item_state(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            ActivityType.WORK_ITEM_DELETED,
        )

    def restore_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        return self._change_item_state(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            ActivityType.WORK_ITEM_RESTORED,
        )

    def _change_item_state(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        event: ActivityType,
    ) -> WorkItem:
        workspace_id = validate(_ID, workspace_id)
        work_item_id = validate(_ID, work_item_id)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, workspace_id))
            actor = resolve_caller(repo, workspace_id, ctx)
            current = require_work_item(repo, workspace_id, work_item_id)
            check_version(expected, current.version)
            match event:
                case ActivityType.WORK_ITEM_DELETED:
                    if current.deleted_at is not None:
                        return current
                    validate_parent(
                        repo, ResourceKind.WORK_ITEM, workspace_id, current.parent_id
                    )
                    if repo.has_live_descendants(
                        ResourceKind.WORK_ITEM, workspace_id, work_item_id
                    ):
                        raise WorkManagerError(
                            ErrorCode.RESOURCE_HAS_CHILDREN,
                            "Work item has non-deleted descendants",
                        )
                    proposed = replace(current, deleted_at=utc_now())
                case ActivityType.WORK_ITEM_RESTORED:
                    if current.deleted_at is None:
                        return current
                    validate_parent(
                        repo, ResourceKind.WORK_ITEM, workspace_id, current.parent_id
                    )
                    proposed = replace(current, deleted_at=None)
                case (
                    ActivityType.WORK_ITEM_ARCHIVED | ActivityType.WORK_ITEM_UNARCHIVED
                ):
                    if current.deleted_at is not None:
                        raise WorkManagerError(
                            ErrorCode.RESOURCE_DELETED, "Work item is deleted"
                        )
                    archive = event is ActivityType.WORK_ITEM_ARCHIVED
                    if (current.archived_at is not None) == archive:
                        return current
                    validate_parent(
                        repo, ResourceKind.WORK_ITEM, workspace_id, current.parent_id
                    )
                    proposed = replace(
                        current, archived_at=utc_now() if archive else None
                    )
                case _:
                    raise AssertionError(
                        f"Unexpected work-item state operation {event}"
                    )
            return self._save_work_item(repo, current, proposed, actor, event, ctx)

    @staticmethod
    def _save_work_item(
        repo: ItemMutationStore,
        current: WorkItem,
        proposed: WorkItem,
        actor: UUID,
        event: ActivityType,
        context: CallerContext,
    ) -> WorkItem:
        return save_item(repo, current, proposed, actor, event, context, utc_now())

    def move_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        new_parent_id: UUID | None,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        parent = validate(_OPTIONAL_ID, new_parent_id)
        expected, ctx = (
            validate(_VERSION, expected_version),
            validate(_CONTEXT, {} if context is None else context),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_work_item(repo, scope, identifier)
            check_version(expected, current.version)
            require_active(repo, ResourceKind.WORK_ITEM, current)
            if current.parent_id == parent:
                return current
            validate_parent(
                repo, ResourceKind.WORK_ITEM, scope, parent, moving=identifier
            )
            position = position_between(
                repo.last_position(ResourceKind.WORK_ITEM, scope, parent), None
            )
            return self._save_work_item(
                repo,
                current,
                replace(current, parent_id=parent, position=position),
                actor,
                ActivityType.WORK_ITEM_MOVED,
                ctx,
            )

    def reorder_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        before_id: UUID | None,
        after_id: UUID | None,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        before, after = (
            validate(_OPTIONAL_ID, before_id),
            validate(_OPTIONAL_ID, after_id),
        )
        expected, ctx = (
            validate(_VERSION, expected_version),
            validate(_CONTEXT, {} if context is None else context),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_work_item(repo, scope, identifier)
            check_version(expected, current.version)
            require_active(repo, ResourceKind.WORK_ITEM, current)
            rank = reordered_position(
                repo.ranked(ResourceKind.WORK_ITEM, scope, current.parent_id),
                identifier,
                before,
                after,
            )
            for reference in {before, after} - {None}:
                assert reference is not None
                sibling = require_work_item(repo, scope, reference)
                if sibling.deleted_at is not None or repo.effective_archive(
                    ResourceKind.WORK_ITEM, scope, reference
                ):
                    raise WorkManagerError(
                        ErrorCode.INVALID_ORDER_REFERENCE, "Ordering anchor is hidden"
                    )
            if rank is None:
                return current
            return self._save_work_item(
                repo,
                current,
                replace(current, position=rank),
                actor,
                ActivityType.WORK_ITEM_REORDERED,
                ctx,
            )

    def list_leaf_work_items(
        self,
        workspace_id: UUID,
        query: OrganizationPageInput | None = None,
        *,
        leaf_kind: Literal["structural", "visible"] = "structural",
    ) -> Page[WorkItem]:
        scope = validate(_ID, workspace_id)
        page = hierarchy_page(query)
        kind = LeafKind(validate(_LEAF_KIND, leaf_kind))
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_work_items(
                scope,
                WorkItemQuery(
                    limit=page.limit,
                    offset=page.offset,
                    archive_state=page.archive_state,
                    deletion_state=page.deletion_state,
                    leaf_kind=kind,
                ),
            )

    def get_work_type(self, workspace_id: UUID, type_id: UUID) -> WorkType:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, type_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return self._required_work_type(repo, scope, identifier)

    def resolve_work_type_by_key(self, workspace_id: UUID, key: str) -> WorkType:
        scope, name = validate(_ID, workspace_id), validate(_TYPE_KEY, key)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            found = repo.work_type_by_key(scope, name)
            if found is None:
                raise WorkManagerError(
                    ErrorCode.WORK_TYPE_NOT_FOUND,
                    "Work type was not found in this workspace",
                )
            return found

    @staticmethod
    def _required_work_type(
        repo: WorkItemStore, workspace_id: UUID, type_id: UUID
    ) -> WorkType:
        result = repo.get_work_type(workspace_id, type_id)
        if result is None:
            raise WorkManagerError(
                ErrorCode.WORK_TYPE_NOT_FOUND,
                "Work type was not found in this workspace",
            )
        return result

    def change_work_item_type(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        type_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        scope, identifier, destination = (
            validate(_ID, workspace_id),
            validate(_ID, work_item_id),
            validate(_ID, type_id),
        )
        expected, ctx = (
            validate(_VERSION, expected_version),
            validate(_CONTEXT, {} if context is None else context),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_work_item(repo, scope, identifier)
            check_version(expected, current.version)
            require_active(repo, ResourceKind.WORK_ITEM, current)
            if current.type_id == destination:
                return current
            work_type = self._required_work_type(repo, scope, destination)
            if not work_type.active:
                raise WorkManagerError(
                    ErrorCode.WORK_TYPE_INACTIVE, "Work type is inactive"
                )
            return self._save_work_item(
                repo,
                current,
                replace(
                    current,
                    type_id=destination,
                ),
                actor,
                ActivityType.WORK_ITEM_TYPE_CHANGED,
                ctx,
            )

    classify_work_item = change_work_item_type

    def list_activity(
        self, workspace_id: UUID, query: ActivityQueryInput | None = None
    ) -> Page[ActivityEvent]:
        workspace_id = validate(_ID, workspace_id)
        q = validate(_ACTIVITY_QUERY, {} if query is None else query)
        if ("target_kind" in q) != ("target_id" in q):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Activity target requires both kind and identifier",
            )
        target = (
            ResourceRef(ResourceKind(q["target_kind"]), q["target_id"])
            if "target_kind" in q and "target_id" in q
            else None
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, workspace_id)
            page = PageQuery(limit=q.get("limit", 50), offset=q.get("offset", 0))
            if target is not None and target.kind is ResourceKind.ASSIGNMENT:
                require_assignment(repo, workspace_id, target.id)
                return repo.assignment_activity(workspace_id, target.id, page)
            return repo.list_activity(workspace_id, page, target)
