from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter, ValidationError, with_config
from typing_extensions import TypedDict

from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.queries import work_query
from work_manager.application.lifecycle.admin import (
    require_lifecycle_config,
    require_status,
)
from work_manager.application.lifecycle.operations import (
    lifecycle_blocked,
)
from work_manager.application.lifecycle.validation import (
    STRICT,
    LifecycleHistoryQuery,
    StatusCategoryInput,
)
from work_manager.application.organization.navigation import historical_view
from work_manager.application.organization.rules import (
    require_collection,
    visible_work_item,
)
from work_manager.application.ports import LifecycleStore, Storage, WorkRepository
from work_manager.application.queries import (
    LifecycleContext,
    Page,
    PageQuery,
    WorkItemQuery,
)
from work_manager.application.validation import (
    Identifier,
    Text,
    Version,
    WorkItemQueryInput,
    validate,
)
from work_manager.core.lifecycle import (
    AllowedTransition,
    LifecycleHistoryEntry,
    LifecycleSummary,
    StatusSnapshot,
    TransitionMode,
)
from work_manager.core.shared import ActivityEvent, ResourceKind
from work_manager.core.work import StatusCategory, StatusDefinition, WorkItem

_ID = TypeAdapter(Identifier)
_FLAG = TypeAdapter(bool)
_HISTORY_QUERY = TypeAdapter(LifecycleHistoryQuery)


@with_config(STRICT)
class _Snapshot(TypedDict):
    id: Identifier
    key: Text
    name: Text
    category: StatusCategoryInput


@with_config(STRICT)
class _RecordedTransition(TypedDict):
    from_status: _Snapshot
    to_status: _Snapshot
    version: Version
    definition_revision: Version


_RECORDED_TRANSITION = TypeAdapter(_RecordedTransition)


def _snapshot(value: _Snapshot) -> StatusSnapshot:
    return StatusSnapshot(
        value["id"],
        value["key"],
        value["name"],
        StatusCategory(value["category"]),
    )


def _history_entry(event: ActivityEvent) -> LifecycleHistoryEntry:
    try:
        data = _RECORDED_TRANSITION.validate_python(
            event.changes.get("lifecycle"), strict=True
        )
    except ValidationError as exc:
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_ERROR,
            "Recorded lifecycle event is invalid",
            {"activity_id": str(event.id)},
        ) from exc
    return LifecycleHistoryEntry(
        work_item_id=event.target.id,
        previous=_snapshot(data["from_status"]),
        destination=_snapshot(data["to_status"]),
        actor_id=event.actor_id,
        occurred_at=event.occurred_at,
        event_type=event.event_type,
        reason=event.reason,
        version=data["version"],
        definition_revision=data["definition_revision"],
        changes=event.changes,
    )


def _history(
    repo: LifecycleStore,
    item: WorkItem,
    page: PageQuery,
    *,
    descending: bool,
) -> Page[LifecycleHistoryEntry]:
    events = repo.lifecycle_events(
        item.workspace_id, item.id, page, descending=descending
    )
    return Page(
        [_history_entry(value) for value in events.items],
        events.total,
        events.limit,
        events.offset,
    )


def _allowed(
    repo: WorkRepository,
    item: WorkItem,
    source: StatusDefinition,
) -> tuple[AllowedTransition, ...]:
    scope = item.workspace_id
    if item.deleted_at is not None or repo.effective_archive(
        ResourceKind.WORK_ITEM, scope, item.id
    ):
        return ()
    mode = require_lifecycle_config(repo, scope).mode
    rules = {
        rule.to_status_id: rule for rule in repo.active_transitions(scope, source.id)
    }
    blocked = lifecycle_blocked(repo, item)
    result: list[AllowedTransition] = []
    for status in repo.list_statuses(scope):
        rule = rules.get(status.id)
        if (
            status.id == source.id
            or not status.active
            or (mode is TransitionMode.RESTRICTED and rule is None)
            or (source.category.terminal and status.category.terminal)
            or (blocked and status.category is not StatusCategory.CANCELLED)
        ):
            continue
        result.append(
            AllowedTransition(
                destination=status,
                rule_id=rule.id if rule else None,
                reason_required=source.category.terminal
                or (rule is not None and rule.reason_required),
                reopening_required=source.category.terminal,
            )
        )
    return tuple(result)


def _conflicting_filter() -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.VALIDATION_ERROR, "Query filter conflicts with the lifecycle context"
    )


def _hierarchy_filter(
    page: WorkItemQuery, parent_id: UUID, *, direct: bool
) -> WorkItemQuery:
    if direct:
        if page.root_only or (page.parent_filtered and page.parent_id != parent_id):
            raise _conflicting_filter()
        return replace(page, parent_id=parent_id, parent_filtered=True)
    if page.ancestor_id is not None and page.ancestor_id != parent_id:
        raise _conflicting_filter()
    return replace(page, ancestor_id=parent_id)


@dataclass(slots=True)
class LifecycleQueries:
    _storage: Storage

    def list_allowed_transitions(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
    ) -> tuple[AllowedTransition, ...]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            status = require_status(repo, scope, item.status_id)
            return _allowed(repo, item, status)

    def list_lifecycle_history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: LifecycleHistoryQuery | None = None,
    ) -> Page[LifecycleHistoryEntry]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        data = validate(_HISTORY_QUERY, {} if query is None else query)
        page = PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0))
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            return _history(repo, item, page, descending=data.get("descending", False))

    def get_last_lifecycle_transition(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
    ) -> LifecycleHistoryEntry | None:
        page = self.list_lifecycle_history(
            workspace_id, work_item_id, {"limit": 1, "descending": True}
        )
        return page.items[0] if page.items else None

    def get_child_lifecycle_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> LifecycleSummary:
        return self.get_completion_summary(
            workspace_id, work_item_id, query, direct_only=True
        )

    def get_descendant_lifecycle_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> LifecycleSummary:
        return self.get_completion_summary(workspace_id, work_item_id, query)

    def get_completion_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        direct_only: bool = False,
    ) -> LifecycleSummary:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = _hierarchy_filter(
            work_query(query), identifier, direct=validate(_FLAG, direct_only)
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.lifecycle_summary(scope, page)

    def get_workspace_lifecycle_summary(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> LifecycleSummary:
        scope = validate(_ID, workspace_id)
        page = work_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.lifecycle_summary(scope, page)

    def get_collection_lifecycle_summary(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> LifecycleSummary:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, collection_id)
        page = work_query(query)
        if page.collection_id not in {None, identifier}:
            raise _conflicting_filter()
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_collection(repo, scope, identifier)
            return repo.lifecycle_summary(
                scope, replace(page, collection_id=identifier)
            )

    def get_lifecycle_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
        history: LifecycleHistoryQuery | None = None,
    ) -> LifecycleContext:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        view = historical_view(include_archived, include_deleted)
        data = validate(_HISTORY_QUERY, {} if history is None else history)
        page = PageQuery(limit=data.get("limit", 10), offset=data.get("offset", 0))
        filters = WorkItemQuery(
            archive_state=view.archive_state, deletion_state=view.deletion_state
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, identifier, view)
            status = require_status(repo, scope, item.status_id)
            return LifecycleContext(
                item=item,
                status=status,
                category=status.category,
                allowed_transitions=_allowed(repo, item, status),
                history=_history(
                    repo, item, page, descending=data.get("descending", True)
                ),
                children=repo.lifecycle_summary(
                    scope, _hierarchy_filter(filters, identifier, direct=True)
                ),
                descendants=repo.lifecycle_summary(
                    scope, _hierarchy_filter(filters, identifier, direct=False)
                ),
            )

    def list_pending_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_category(workspace_id, query, StatusCategory.PENDING)

    def list_active_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_category(workspace_id, query, StatusCategory.ACTIVE)

    def list_completed_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_category(workspace_id, query, StatusCategory.COMPLETED)

    def list_cancelled_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_category(workspace_id, query, StatusCategory.CANCELLED)

    def _list_category(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None,
        category: StatusCategory,
    ) -> Page[WorkItem]:
        scope = validate(_ID, workspace_id)
        page = work_query(query)
        if page.lifecycle_category not in {None, category}:
            raise _conflicting_filter()
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_work_items(
                scope, replace(page, lifecycle_category=category)
            )

    def list_paused_work(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        scope = validate(_ID, workspace_id)
        page = work_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            status_id = require_lifecycle_config(repo, scope).defaults.pause_status_id
            if page.status_id not in {
                None,
                status_id,
            } or page.lifecycle_category not in {None, StatusCategory.ACTIVE}:
                raise _conflicting_filter()
            return repo.list_work_items(scope, replace(page, status_id=status_id))
