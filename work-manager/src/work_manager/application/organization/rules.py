from collections.abc import Callable
from typing import TypeVar
from uuid import UUID

from work_manager.application.common import item_not_found, require_work_item
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import (
    HierarchyStore,
    OrganizationStore,
)
from work_manager.application.queries import HierarchyPage, HierarchyRow, Visibility
from work_manager.core.organization import (
    Collection,
    Membership,
    RankedResource,
    position_between,
)
from work_manager.core.shared import ResourceKind
from work_manager.core.work import WorkItem


def require_collection(
    repo: OrganizationStore, workspace_id: UUID, collection_id: UUID
) -> Collection:
    result = repo.get_collection(workspace_id, collection_id)
    if result is None:
        raise WorkManagerError(
            ErrorCode.RESOURCE_NOT_FOUND, "Collection was not found in this workspace"
        )
    return result


def require_membership(
    repo: OrganizationStore, workspace_id: UUID, membership_id: UUID
) -> Membership:
    result = repo.get_membership(workspace_id, membership_id)
    if result is None:
        raise WorkManagerError(
            ErrorCode.RESOURCE_NOT_FOUND, "Membership was not found in this workspace"
        )
    return result


def visible_work_item(
    repo: HierarchyStore, workspace_id: UUID, item_id: UUID, query: HierarchyPage
) -> WorkItem:
    item = require_work_item(repo, workspace_id, item_id)
    if (query.deletion_state is Visibility.ACTIVE and item.deleted_at is not None) or (
        query.archive_state is Visibility.ACTIVE
        and repo.effective_archive(ResourceKind.WORK_ITEM, workspace_id, item_id)
    ):
        raise item_not_found(item_id)
    return item


def visible_collection(
    repo: OrganizationStore,
    workspace_id: UUID,
    collection_id: UUID,
    query: HierarchyPage,
) -> Collection:
    collection = require_collection(repo, workspace_id, collection_id)
    if (
        query.deletion_state is Visibility.ACTIVE and collection.deleted_at is not None
    ) or (
        query.archive_state is Visibility.ACTIVE
        and repo.effective_archive(ResourceKind.COLLECTION, workspace_id, collection_id)
    ):
        raise WorkManagerError(
            ErrorCode.RESOURCE_NOT_FOUND, "Collection was not found in this workspace"
        )
    return collection


def require_active(
    repo: OrganizationStore, kind: ResourceKind, value: WorkItem | Collection
) -> None:
    if value.deleted_at is not None:
        raise WorkManagerError(ErrorCode.RESOURCE_DELETED, "Resource is deleted")
    if repo.effective_archive(kind, value.workspace_id, value.id):
        raise WorkManagerError(
            ErrorCode.RESOURCE_ARCHIVED, "Resource is effectively archived"
        )


def validate_parent(
    repo: HierarchyStore,
    kind: ResourceKind,
    workspace_id: UUID,
    parent_id: UUID | None,
    *,
    moving: UUID | None = None,
) -> None:
    if parent_id is None:
        return
    if parent_id == moving:
        raise WorkManagerError(
            ErrorCode.HIERARCHY_CYCLE, "A resource cannot be its own parent"
        )
    parent: WorkItem | Collection | None
    if kind is ResourceKind.WORK_ITEM:
        parent = repo.get_work_item(workspace_id, parent_id)
    else:
        parent = repo.get_collection(workspace_id, parent_id)
    if parent is None:
        raise WorkManagerError(
            ErrorCode.INVALID_PARENT, "Parent was not found in this workspace"
        )
    if parent.deleted_at is not None:
        raise WorkManagerError(ErrorCode.PARENT_DELETED, "Parent is deleted")
    if repo.effective_archive(kind, workspace_id, parent_id):
        raise WorkManagerError(
            ErrorCode.PARENT_ARCHIVED, "Parent is effectively archived"
        )
    if moving is not None and repo.is_ancestor(kind, workspace_id, moving, parent_id):
        raise WorkManagerError(
            ErrorCode.HIERARCHY_CYCLE, "The destination is a descendant of the resource"
        )


def reordered_position(
    siblings: list[RankedResource],
    subject: UUID,
    before: UUID | None,
    after: UUID | None,
) -> str | None:
    current = next(
        (index for index, row in enumerate(siblings) if row.id == subject), None
    )
    if current is None:
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_ERROR, "Resource position is unavailable"
        )
    remaining = siblings[:current] + siblings[current + 1 :]
    indexes = {row.id: index for index, row in enumerate(remaining)}
    if (
        (before is not None and before not in indexes)
        or (after is not None and after not in indexes)
        or (
            before is not None
            and after is not None
            and indexes[after] >= indexes[before]
        )
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_ORDER_REFERENCE,
            "Ordering anchors must be distinct, ordered members of the same group",
        )
    target = (
        indexes[before]
        if before is not None
        else indexes[after] + 1
        if after is not None
        else len(remaining)
    )
    if target == current:
        return None
    left = remaining[target - 1].position if target else None
    right = remaining[target].position if target < len(remaining) else None
    return position_between(left, right)


T = TypeVar("T", bound=WorkItem | Collection)
N = TypeVar("N")


def build_tree(
    rows: list[HierarchyRow[T]],
    limit: int,
    parent_of: Callable[[T], UUID | None],
    make_node: Callable[[T, list[N], bool], N],
) -> tuple[list[N], bool]:
    pending: dict[UUID, list[N]] = {}
    roots: list[N] = []
    truncated = len(rows) > limit
    # Build from the depth-first prefix without recursing in Python.
    for row in reversed(rows[:limit]):
        children = pending.pop(row.resource.id, [])
        children.reverse()
        has_more = len(children) < row.child_count
        truncated |= has_more
        node = make_node(row.resource, children, has_more)
        parent_id = parent_of(row.resource)
        if row.depth == 0 or parent_id is None:
            roots.append(node)
        else:
            pending.setdefault(parent_id, []).append(node)
    roots.reverse()
    return roots, truncated
