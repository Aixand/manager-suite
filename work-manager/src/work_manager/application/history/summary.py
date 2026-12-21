from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.queries import page_query
from work_manager.application.common import require_workspace
from work_manager.application.history.context import timeline_scope
from work_manager.application.history.queries import HistoryQuery
from work_manager.application.history.revisions import (
    coverage_for,
    require_history_target,
)
from work_manager.application.history.validation import (
    ID,
    HistoryQueryInput,
    HistoryTraversalInput,
    history_query,
)
from work_manager.application.ports import HistoryStore, Storage
from work_manager.application.validation import Pagination, validate
from work_manager.core.history import HistoryIntegrity, HistorySummary, RevisionKind
from work_manager.core.shared import ResourceKind, ResourceRef

_TRAVERSE = TypeAdapter(HistoryTraversalInput)


@dataclass(frozen=True, slots=True)
class HistoryStorageSummary:
    history: HistorySummary
    inline_snapshot_bytes: int
    stored_change_set_bytes: int


def _summarize(
    repo: HistoryStore,
    scope: UUID,
    query: HistoryQuery,
    targets: tuple[ResourceRef, ...] | None = None,
    *,
    truncated: bool = False,
) -> HistorySummary:
    terms = replace(query, limit=100, offset=0)
    counts: Counter[RevisionKind] = Counter()
    distinct: set[ResourceRef] = set()
    earliest: datetime | None = None
    latest: datetime | None = None
    while True:
        batch = repo.history_revisions(scope, None, terms, targets=targets)
        for revision in batch.items:
            counts[revision.revision_kind] += 1
            distinct.add(revision.target)
            earliest = min(earliest or revision.recorded_at, revision.recorded_at)
            latest = max(latest or revision.recorded_at, revision.recorded_at)
        if not batch.has_more:
            break
        terms = replace(terms, offset=terms.offset + len(batch.items))
    events = replace(query, limit=100, offset=0)
    event_count = corrections = restorations = 0
    while True:
        batch_events = repo.history_activity(
            scope, events, targets, touched=targets is not None
        )
        for event in batch_events.items:
            at = event.recorded_at or event.occurred_at
            earliest = min(earliest or at, at)
            latest = max(latest or at, at)
            distinct.add(event.target)
            event_count += 1
            corrections += event.correction
            restorations += event.restored_from_revision_id is not None
        if not batch_events.has_more:
            break
        events = replace(events, offset=events.offset + len(batch_events.items))
    return HistorySummary(
        len(distinct),
        sum(counts.values()),
        counts[RevisionKind.RESOURCE_STATE],
        event_count,
        counts[RevisionKind.WORK_DEFINITION],
        counts[RevisionKind.KNOWLEDGE_CONTENT],
        restorations,
        corrections,
        earliest,
        latest,
        sum(
            not coverage_for(repo, scope, target).complete
            for target in distinct
            if repo.history_current(scope, target) is not None
        ),
        truncated,
    )


@dataclass(slots=True)
class HistoryOperations:
    _storage: Storage

    def check_history_integrity(
        self, workspace_id: UUID, query: Pagination | None = None
    ) -> HistoryIntegrity:
        scope, terms = validate(ID, workspace_id), page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.audit_history(scope, terms.limit)

    def get_history_storage_summary(self, workspace_id: UUID) -> HistoryStorageSummary:
        scope = validate(ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            snapshots, changes = repo.history_storage_bytes(scope)
            return HistoryStorageSummary(
                _summarize(repo, scope, HistoryQuery()), snapshots, changes
            )

    def get_workspace_history_summary(
        self, workspace_id: UUID, query: HistoryQueryInput | None = None
    ) -> HistorySummary:
        scope = validate(ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return _summarize(repo, scope, history_query(query))

    def get_project_history_summary(
        self,
        workspace_id: UUID,
        project_id: UUID,
        query: HistoryQueryInput | None = None,
        options: HistoryTraversalInput | None = None,
    ) -> HistorySummary:
        scope, root = (
            validate(ID, workspace_id),
            ResourceRef(ResourceKind.WORK_ITEM, validate(ID, project_id)),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, root)
            traversal = validate(_TRAVERSE, options or {})
            targets, capped = timeline_scope(
                repo, scope, root, traversal, project=True, collection=False
            )
            terms = history_query(query)
            if "as_of" in traversal:
                at = traversal["as_of"]
                terms = replace(terms, recorded_to=min(at, terms.recorded_to or at))
            return _summarize(repo, scope, terms, tuple(targets), truncated=capped)
