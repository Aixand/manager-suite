from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from typing import TypeVar
from uuid import UUID

from work_manager.application.common import (
    canonical,
    check_version,
    record_activity,
    require_workspace,
    write_conflict,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import (
    ProductivityContextStore,
    ProductivityMutationStore,
    WorkRepository,
)
from work_manager.application.queries import Page
from work_manager.application.validation import CallerContext
from work_manager.core.productivity import ProductivityRecord
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)

T = TypeVar("T")


class BoundStorage:
    """Reuse the domain services within the enclosing operation transaction."""

    def __init__(self, repo: WorkRepository, *, writable: bool = False) -> None:
        self.repo = repo
        self.writable = writable

    @contextmanager
    def transaction(
        self, *, write: bool = False
    ) -> Generator[WorkRepository, None, None]:
        if write and not self.writable:
            raise RuntimeError("The enclosing transaction is read-only")
        yield self.repo

    def initialize(self) -> AbstractContextManager[WorkRepository]:
        raise RuntimeError("Storage initialization requires a standalone transaction")


def find_productivity(
    repo: ProductivityContextStore,
    scope: UUID,
    kind: ResourceKind,
    identifier: UUID,
    code: ErrorCode,
    *,
    states: frozenset[str] | None = None,
) -> ProductivityRecord:
    require_workspace(repo, scope)
    value = repo.productivity_get(scope, ResourceRef(kind, identifier))
    if value is None or (states is not None and value.state not in states):
        raise WorkManagerError(code, "The resource is unavailable in this workspace")
    return value


def new_productivity(
    scope: UUID,
    kind: ResourceKind,
    name: str,
    state: str,
    actor: UUID,
    payload: JsonObject,
    *,
    key: str | None = None,
    versioned_content: bool = False,
    parent: ResourceRef | None = None,
    parent_revision: int | None = None,
) -> ProductivityRecord:
    at = utc_now()
    return ProductivityRecord(
        target=ResourceRef(kind, new_id()),
        workspace_id=scope,
        name=name,
        state=state,
        created_by=actor,
        payload=payload,
        created_at=at,
        updated_at=at,
        key=key,
        content_revision=1 if versioned_content else None,
        parent=parent,
        parent_revision=parent_revision,
    )


def record_productivity(
    repo: ProductivityMutationStore,
    value: ProductivityRecord,
    actor: UUID,
    context: CallerContext,
    event: ActivityType,
) -> ProductivityRecord:
    repo.productivity_add(value)
    record_activity(
        repo,
        value.workspace_id,
        actor,
        value.target,
        event,
        {},
        value.snapshot().document,
        context,
        occurred_at=value.created_at,
    )
    return value


def amend_productivity(
    repo: ProductivityMutationStore,
    current: ProductivityRecord,
    proposed: ProductivityRecord,
    expected: int,
    actor: UUID,
    context: CallerContext,
    event: ActivityType,
    *,
    material: bool = False,
) -> ProductivityRecord:
    check_version(expected, current.version)
    if (
        current.name == proposed.name
        and current.state == proposed.state
        and current.parent == proposed.parent
        and current.parent_revision == proposed.parent_revision
        and canonical(current.payload) == canonical(proposed.payload)
    ):
        return current
    revision = current.content_revision
    changed = replace(
        proposed,
        version=current.version + 1,
        updated_at=utc_now(),
        content_revision=revision + 1
        if material and revision is not None
        else revision,
    )
    if not repo.productivity_save(changed, expected):
        raise write_conflict(expected)
    record_activity(
        repo,
        changed.workspace_id,
        actor,
        changed.target,
        event,
        current.snapshot().document,
        changed.snapshot().document,
        context,
        occurred_at=changed.updated_at,
    )
    return changed


def map_page(page: Page[ProductivityRecord], items: list[T]) -> Page[T]:
    return Page(items, page.total, page.limit, page.offset)
