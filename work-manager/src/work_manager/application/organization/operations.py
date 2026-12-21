from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import (
    canonical,
    check_version,
    creation_fingerprint,
    creation_key,
    previous_creation,
    record_activity,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    resolve_creation_workspace,
    write_conflict,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.organization.navigation import (
    hierarchy_page,
    historical_view,
)
from work_manager.application.organization.rules import (
    reordered_position,
    require_active,
    require_collection,
    require_membership,
    validate_parent,
    visible_collection,
)
from work_manager.application.organization.validation import (
    CollectionPatch,
    CollectionQueryInput,
    CreateCollection,
    OrganizationPageInput,
)
from work_manager.application.ports import (
    ActivityStore,
    CreationResult,
    HierarchyStore,
    OrganizationMutationStore,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import (
    CollectionQuery,
    HierarchyPage,
    Page,
    SortDirection,
    SortField,
    Visibility,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Metadata,
    Version,
    validate,
)
from work_manager.core.documents import (
    collection_document,
    membership_document,
    timestamp,
)
from work_manager.core.organization import (
    Collection,
    CollectionKind,
    MemberEntry,
    Membership,
    position_between,
)
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
    Title,
    new_id,
    utc_now,
)
from work_manager.core.work import WorkItem

_ID = TypeAdapter(Identifier)
_OPTIONAL_ID = TypeAdapter(Identifier | None)
_CONTEXT = TypeAdapter(CallerContext)
_VERSION = TypeAdapter(Version)
_CREATE_COLLECTION = TypeAdapter(CreateCollection)
_COLLECTION_PATCH = TypeAdapter(CollectionPatch)
_COLLECTION_QUERY = TypeAdapter(CollectionQueryInput)
_METADATA = TypeAdapter(Metadata)
_COLLECTION_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "parent_collection_id",
        "created_at",
        "created_by",
        "updated_at",
        "version",
        "archived_at",
        "deleted_at",
    }
)


def _validate_window(start: datetime | None, end: datetime | None) -> None:
    if start is not None and end is not None and start > end:
        raise WorkManagerError(
            ErrorCode.INVALID_TIME_WINDOW, "Collection end precedes its start"
        )


def _save_collection(
    repo: OrganizationMutationStore,
    current: Collection,
    proposed: Collection,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
) -> Collection:
    updated = replace(proposed, version=current.version + 1, updated_at=utc_now())
    if not repo.save_collection(updated, current.version):
        raise write_conflict(current.version)
    record_activity(
        repo,
        current.workspace_id,
        actor,
        ResourceRef(ResourceKind.COLLECTION, current.id),
        event,
        collection_document(current),
        collection_document(updated),
        ctx,
    )
    return updated


def _record_membership(
    repo: ActivityStore,
    actor: UUID,
    before: Membership | None,
    after: Membership,
    event: ActivityType,
    ctx: CallerContext,
) -> None:
    record_activity(
        repo,
        after.workspace_id,
        actor,
        ResourceRef(ResourceKind.MEMBERSHIP, after.id),
        event,
        membership_document(before) if before is not None else {},
        membership_document(after),
        ctx,
        include_unchanged=("collection_id", "work_item_id", "position"),
    )


def _save_membership(
    repo: OrganizationMutationStore,
    current: Membership,
    proposed: Membership,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
) -> Membership:
    updated = replace(proposed, version=current.version + 1, updated_at=utc_now())
    if not repo.save_membership(updated, current.version):
        raise write_conflict(current.version)
    _record_membership(repo, actor, current, updated, event, ctx)
    return updated


def _membership_endpoints(
    repo: HierarchyStore, scope: UUID, collection_id: UUID, item_id: UUID
) -> None:
    require_active(
        repo, ResourceKind.COLLECTION, require_collection(repo, scope, collection_id)
    )
    require_active(
        repo, ResourceKind.WORK_ITEM, require_work_item(repo, scope, item_id)
    )


def add_member(
    repo: WorkRepository,
    scope: UUID,
    collection: UUID,
    item: UUID,
    actor: UUID,
    ctx: CallerContext,
    properties: JsonObject,
    expected: int | None = None,
) -> Membership:
    existing = repo.membership_for(scope, collection, item)
    if existing is not None:
        if expected is not None:
            check_version(expected, existing.version)
        if existing.deleted_at is None:
            return existing
    require_writable_workspace(require_workspace(repo, scope))
    _membership_endpoints(repo, scope, collection, item)
    if existing is not None:
        return _save_membership(
            repo,
            existing,
            replace(existing, deleted_at=None),
            actor,
            ActivityType.MEMBERSHIP_RESTORED,
            ctx,
        )
    if expected is not None:
        raise WorkManagerError(
            ErrorCode.VERSION_CONFLICT,
            "No existing membership has the expected version",
        )
    now = utc_now()
    membership = Membership(
        id=new_id(),
        workspace_id=scope,
        collection_id=collection,
        work_item_id=item,
        created_by=actor,
        created_at=now,
        updated_at=now,
        metadata=properties,
        position=position_between(
            repo.last_position(ResourceKind.MEMBERSHIP, scope, collection), None
        ),
    )
    repo.add_membership(membership)
    _record_membership(
        repo, actor, None, membership, ActivityType.MEMBERSHIP_ADDED, ctx
    )
    return membership


def remove_member(
    repo: WorkRepository,
    scope: UUID,
    current: Membership,
    actor: UUID,
    ctx: CallerContext,
) -> Membership:
    if current.deleted_at is not None:
        return current
    _membership_endpoints(repo, scope, current.collection_id, current.work_item_id)
    return _save_membership(
        repo,
        current,
        replace(current, deleted_at=utc_now()),
        actor,
        ActivityType.MEMBERSHIP_REMOVED,
        ctx,
    )


@dataclass(slots=True)
class OrganizationOperations:
    _storage: Storage

    def create_collection(
        self,
        command: CreateCollection,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> Collection:
        data = validate(_CREATE_COLLECTION, command)
        ctx = validate(_CONTEXT, {} if context is None else context)
        parent_id, start, end = (
            data.get("parent_collection_id"),
            data.get("start_at"),
            data.get("end_at"),
        )
        _validate_window(start, end)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            key = creation_key(
                "collection.create", str(scope), str(actor), idempotency_key
            )
            fingerprint = creation_fingerprint(
                {
                    "name": data["name"],
                    "description": data.get("description", ""),
                    "kind": data.get("kind", "list"),
                    "metadata": data.get("metadata", {}),
                    "parent_collection_id": str(parent_id) if parent_id else None,
                    "start_at": timestamp(start) if start else None,
                    "end_at": timestamp(end) if end else None,
                }
            )
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_collection(repo, scope, previous)
            require_writable_workspace(workspace)
            validate_parent(repo, ResourceKind.COLLECTION, scope, parent_id)
            now = utc_now()
            collection = Collection(
                id=new_id(),
                workspace_id=scope,
                name=Title(data["name"]),
                description=data.get("description", ""),
                kind=CollectionKind(data.get("kind", "list")),
                parent_collection_id=parent_id,
                start_at=start,
                end_at=end,
                metadata=data.get("metadata", {}),
                created_by=actor,
                created_at=now,
                updated_at=now,
            )
            repo.add_collection(collection)
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.COLLECTION, collection.id),
                ActivityType.COLLECTION_CREATED,
                {},
                collection_document(collection),
                ctx,
            )
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, collection.id))
            return collection

    def get_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> Collection:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        page = historical_view(include_archived, include_deleted)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return visible_collection(repo, scope, identifier, page)

    def list_collections(
        self, workspace_id: UUID, query: CollectionQueryInput | None = None
    ) -> Page[Collection]:
        scope = validate(_ID, workspace_id)
        data = validate(_COLLECTION_QUERY, {} if query is None else query)
        if "archive_state" in data and "effective_archive_state" in data:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Provide only one archive filter"
            )
        if data.get("root_only") and data.get("parent_collection_id") is not None:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "A root filter cannot name a parent"
            )
        page = CollectionQuery(
            limit=data.get("limit", 50),
            offset=data.get("offset", 0),
            sort=SortField(data.get("sort", "created_at")),
            direction=SortDirection(data.get("direction", "desc")),
            archive_state=Visibility(
                data.get("effective_archive_state", data.get("archive_state", "active"))
            ),
            deletion_state=Visibility(data.get("deletion_state", "active")),
            kind=CollectionKind(data["kind"]) if "kind" in data else None,
            parent_id=data.get("parent_collection_id"),
            parent_filtered="parent_collection_id" in data,
            root_only=data.get("root_only", False),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_collections(scope, page)

    def update_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        patch: CollectionPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Collection:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        data = validate(_COLLECTION_PATCH, patch, immutable=_COLLECTION_IMMUTABLE)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_collection(repo, scope, identifier)
            check_version(expected, current.version)
            require_active(repo, ResourceKind.COLLECTION, current)
            proposed = replace(
                current,
                name=Title(data["name"]) if "name" in data else current.name,
                description=data.get("description", current.description),
                kind=CollectionKind(data["kind"]) if "kind" in data else current.kind,
                start_at=data.get("start_at", current.start_at),
                end_at=data.get("end_at", current.end_at),
                metadata=data.get("metadata", current.metadata),
            )
            _validate_window(proposed.start_at, proposed.end_at)
            if canonical(collection_document(current)) == canonical(
                collection_document(proposed)
            ):
                return current
            return _save_collection(
                repo, current, proposed, actor, ActivityType.COLLECTION_UPDATED, ctx
            )

    def move_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        new_parent_id: UUID | None,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Collection:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        parent = validate(_OPTIONAL_ID, new_parent_id)
        expected, ctx = (
            validate(_VERSION, expected_version),
            validate(_CONTEXT, {} if context is None else context),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_collection(repo, scope, identifier)
            check_version(expected, current.version)
            require_active(repo, ResourceKind.COLLECTION, current)
            if current.parent_collection_id == parent:
                return current
            validate_parent(
                repo, ResourceKind.COLLECTION, scope, parent, moving=identifier
            )
            return _save_collection(
                repo,
                current,
                replace(current, parent_collection_id=parent),
                actor,
                ActivityType.COLLECTION_MOVED,
                ctx,
            )

    def _change_collection_state(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        event: ActivityType,
    ) -> Collection:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        expected, ctx = (
            validate(_VERSION, expected_version),
            validate(_CONTEXT, {} if context is None else context),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_collection(repo, scope, identifier)
            check_version(expected, current.version)
            if event is ActivityType.COLLECTION_DELETED:
                if current.deleted_at is not None:
                    return current
                validate_parent(
                    repo, ResourceKind.COLLECTION, scope, current.parent_collection_id
                )
                if repo.has_live_descendants(
                    ResourceKind.COLLECTION, scope, identifier
                ):
                    raise WorkManagerError(
                        ErrorCode.RESOURCE_HAS_CHILDREN,
                        "Collection has non-deleted descendants",
                    )
                proposed = replace(current, deleted_at=utc_now())
            elif event is ActivityType.COLLECTION_RESTORED:
                if current.deleted_at is None:
                    return current
                validate_parent(
                    repo, ResourceKind.COLLECTION, scope, current.parent_collection_id
                )
                proposed = replace(current, deleted_at=None)
            else:
                if current.deleted_at is not None:
                    raise WorkManagerError(
                        ErrorCode.RESOURCE_DELETED, "Collection is deleted"
                    )
                archive = event is ActivityType.COLLECTION_ARCHIVED
                if (current.archived_at is not None) == archive:
                    return current
                validate_parent(
                    repo, ResourceKind.COLLECTION, scope, current.parent_collection_id
                )
                proposed = replace(current, archived_at=utc_now() if archive else None)
            return _save_collection(repo, current, proposed, actor, event, ctx)

    def archive_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Collection:
        return self._change_collection_state(
            workspace_id,
            collection_id,
            expected_version,
            context,
            ActivityType.COLLECTION_ARCHIVED,
        )

    def unarchive_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Collection:
        return self._change_collection_state(
            workspace_id,
            collection_id,
            expected_version,
            context,
            ActivityType.COLLECTION_UNARCHIVED,
        )

    def delete_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Collection:
        return self._change_collection_state(
            workspace_id,
            collection_id,
            expected_version,
            context,
            ActivityType.COLLECTION_DELETED,
        )

    def restore_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Collection:
        return self._change_collection_state(
            workspace_id,
            collection_id,
            expected_version,
            context,
            ActivityType.COLLECTION_RESTORED,
        )

    def add_collection_member(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        work_item_id: UUID,
        context: CallerContext | None = None,
        *,
        metadata: Metadata | None = None,
        expected_version: int | None = None,
    ) -> Membership:
        scope, collection, item = (
            validate(_ID, workspace_id),
            validate(_ID, collection_id),
            validate(_ID, work_item_id),
        )
        ctx = validate(_CONTEXT, {} if context is None else context)
        properties = validate(_METADATA, {} if metadata is None else metadata)
        expected = (
            validate(_VERSION, expected_version)
            if expected_version is not None
            else None
        )
        with self._storage.transaction(write=True) as repo:
            require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            return add_member(
                repo, scope, collection, item, actor, ctx, properties, expected
            )

    def remove_collection_member(
        self,
        workspace_id: UUID,
        membership_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Membership:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, membership_id)
        expected, ctx = (
            validate(_VERSION, expected_version),
            validate(_CONTEXT, {} if context is None else context),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_membership(repo, scope, identifier)
            check_version(expected, current.version)
            return remove_member(repo, scope, current, actor, ctx)

    def get_membership(
        self,
        workspace_id: UUID,
        membership_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> Membership:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, membership_id)
        page = historical_view(include_archived, include_deleted)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            entries = repo.list_members(
                scope, replace(page, limit=1), membership_id=identifier
            )
            if not entries.items:
                raise WorkManagerError(
                    ErrorCode.RESOURCE_NOT_FOUND,
                    "Membership was not found in this workspace",
                )
            return entries.items[0].membership

    def list_collection_members(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> Page[MemberEntry]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        page = hierarchy_page(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_collection(repo, scope, identifier)
            return repo.list_members(scope, page, collection_id=identifier)

    def list_work_item_memberships(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> Page[MemberEntry]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = hierarchy_page(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.list_members(scope, page, work_item_id=identifier)

    def list_work_items_in_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> Page[WorkItem]:
        page = self.list_collection_members(workspace_id, collection_id, query)
        return Page(
            [row.item for row in page.items], page.total, page.limit, page.offset
        )

    def list_collections_for_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> Page[Collection]:
        page = self.list_work_item_memberships(workspace_id, work_item_id, query)
        return Page(
            [row.collection for row in page.items], page.total, page.limit, page.offset
        )

    def reorder_collection_member(
        self,
        workspace_id: UUID,
        membership_id: UUID,
        before_id: UUID | None,
        after_id: UUID | None,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Membership:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, membership_id)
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
            current = require_membership(repo, scope, identifier)
            check_version(expected, current.version)
            if current.deleted_at is not None:
                raise WorkManagerError(
                    ErrorCode.RESOURCE_DELETED, "Membership is removed"
                )
            _membership_endpoints(
                repo, scope, current.collection_id, current.work_item_id
            )
            rank = reordered_position(
                repo.ranked(ResourceKind.MEMBERSHIP, scope, current.collection_id),
                identifier,
                before,
                after,
            )
            for reference in {before, after} - {None}:
                assert reference is not None
                if not repo.list_members(
                    scope, HierarchyPage(limit=1), membership_id=reference
                ).items:
                    raise WorkManagerError(
                        ErrorCode.INVALID_ORDER_REFERENCE, "Ordering anchor is hidden"
                    )
            if rank is None:
                return current
            return _save_membership(
                repo,
                current,
                replace(current, position=rank),
                actor,
                ActivityType.MEMBERSHIP_REORDERED,
                ctx,
            )
