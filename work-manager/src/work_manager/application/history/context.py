from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.revisions import (
    HistoryRevisions,
    Target,
    as_of_revision,
    coverage_for,
    numbered_revision,
    require_history_target,
)
from work_manager.application.history.validation import (
    ID,
    HistoricalAnchorInput,
    HistoryQueryInput,
    HistoryTraversalInput,
    historical_anchor,
    history_query,
    history_target,
)
from work_manager.application.knowledge.decisions import DecisionOperations
from work_manager.application.ports import HistoryStore, Storage
from work_manager.application.queries import Page
from work_manager.application.validation import validate
from work_manager.core.history import HistoricalResourceState, Revision, RevisionKind
from work_manager.core.history_links import (
    HistoryLink,
    HistoryRelation,
    RecordedDocument,
    document_links,
    ref_for,
)
from work_manager.core.shared import (
    ActivityEvent,
    JsonObject,
    ResourceKind,
    ResourceRef,
)

_TRAVERSAL = TypeAdapter(HistoryTraversalInput)


@dataclass(frozen=True, slots=True)
class TimelineEntry:
    event: ActivityEvent
    relation: HistoryRelation


@dataclass(frozen=True, slots=True)
class HistoryTimeline:
    target: ResourceRef
    entries: Page[TimelineEntry]
    scope_as_of: datetime | None
    resource_count: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class CorrelationContext:
    correlation_id: str
    events: Page[ActivityEvent]
    operation_ids: tuple[UUID, ...]
    ungrouped_events: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class WorkDefinitionRevisionRef:
    revision_id: UUID
    work_item_id: UUID
    definition_revision: int


@dataclass(frozen=True, slots=True)
class ProvenanceTrace:
    target: ResourceRef
    provenance: JsonObject | None
    references: tuple[HistoryLink, ...]
    baseline: WorkDefinitionRevisionRef | None
    recorded_at: datetime | None
    coverage_missing: bool


@dataclass(frozen=True, slots=True)
class TraceEntry:
    source: ResourceRef
    link: HistoryLink
    depth: int
    provenance: ProvenanceTrace


@dataclass(frozen=True, slots=True)
class HistoryTrace:
    root: ProvenanceTrace
    related: tuple[TraceEntry, ...]
    activity: Page[ActivityEvent]
    as_of: datetime | None
    truncated: bool


@dataclass(frozen=True, slots=True)
class HistoricalRelation:
    link: HistoryLink
    record: RecordedDocument | None
    baseline: WorkDefinitionRevisionRef | None


@dataclass(frozen=True, slots=True)
class HistoricalContext:
    state: HistoricalResourceState | None
    immutable_record: RecordedDocument | None
    as_of: datetime
    definition_baseline: Revision | None
    baseline_criteria_total: int
    known_related: tuple[HistoricalRelation, ...]
    later_related: tuple[HistoricalRelation, ...]
    activity: Page[ActivityEvent]
    coverage_missing: bool
    truncated: bool


def baseline_for(
    repo: HistoryStore, scope: UUID, document: RecordedDocument | None
) -> Revision | None:
    if document is None:
        return None
    data, target = document.snapshot, document.target
    revision = data.get("definition_revision")
    if not isinstance(revision, int):
        return None
    work = (
        target
        if target.kind is ResourceKind.WORK_ITEM
        else ref_for(ResourceKind.WORK_ITEM, data.get("work_item_id"))
    )
    return (
        repo.history_revision_number(
            scope, work, RevisionKind.WORK_DEFINITION, revision
        )
        if work is not None
        else None
    )


def _baseline_ref(
    repo: HistoryStore,
    scope: UUID,
    document: RecordedDocument | None,
) -> WorkDefinitionRevisionRef | None:
    baseline = baseline_for(repo, scope, document)
    if baseline is None:
        return None
    return WorkDefinitionRevisionRef(
        baseline.id, baseline.target.id, baseline.revision_number
    )


def _baseline_window(
    baseline: Revision | None,
    limit: int,
    offset: int,
) -> tuple[Revision | None, int, bool]:
    if baseline is None:
        return None, 0, False
    criteria = baseline.snapshot.get("criteria")
    total = len(criteria) if isinstance(criteria, list) else 0
    truncated = (
        (offset > 0 and total > 0) or total > limit or len(baseline.changes) > limit
    )
    if not truncated:
        return baseline, total, False
    snapshot = dict(baseline.snapshot)
    if isinstance(criteria, list):
        snapshot["criteria"] = criteria[offset : offset + limit]
    return (
        replace(baseline, snapshot=snapshot, changes=baseline.changes[:limit]),
        total,
        True,
    )


def _provenance(
    repo: HistoryStore,
    scope: UUID,
    target: ResourceRef,
    at: datetime | None,
) -> ProvenanceTrace:
    document = repo.history_document(scope, target, at)
    if document is None:
        return ProvenanceTrace(target, None, (), None, None, True)
    raw = document.snapshot.get("provenance")
    return ProvenanceTrace(
        target,
        raw if isinstance(raw, dict) else None,
        document_links(target, document.snapshot),
        _baseline_ref(repo, scope, document),
        document.recorded_at,
        False,
    )


def timeline_scope(
    repo: HistoryStore,
    scope: UUID,
    root: ResourceRef,
    terms: HistoryTraversalInput,
    *,
    project: bool,
    collection: bool,
) -> tuple[dict[ResourceRef, HistoryRelation], bool]:
    at = terms.get("as_of")
    limit, depth = terms.get("max_resources", 100), terms.get("max_depth", 8)
    related = terms.get("include_related", project or collection)
    targets = {root: HistoryRelation.DIRECT}
    queue = deque([(root, 0)])
    truncated = False

    def add(link: HistoryLink) -> bool:
        nonlocal truncated
        if link.target in targets:
            return False
        if len(targets) >= limit:
            truncated = True
            return False
        if not terms.get("include_archived", True) or not terms.get(
            "include_deleted", True
        ):
            document = repo.history_document(scope, link.target, at)
            if document is not None:
                if (
                    not terms.get("include_archived", True)
                    and document.snapshot.get("archived_at") is not None
                ):
                    return False
                if (
                    not terms.get("include_deleted", True)
                    and document.snapshot.get("deleted_at") is not None
                ):
                    return False
        targets[link.target] = link.relation
        return True

    while queue:
        current, level = queue.popleft()
        if project or collection:
            children = repo.history_neighbors(
                scope, current, at, limit + 1, structural_only=True
            )
            if level >= depth:
                truncated |= bool(children)
            else:
                for child in children:
                    if add(child):
                        queue.append((child.target, level + 1))
        if related:
            neighbors = repo.history_neighbors(scope, current, at, limit + 1)
            truncated |= len(neighbors) > limit
            for link in neighbors:
                if link.relation in {
                    HistoryRelation.STRUCTURAL_CHILD,
                    HistoryRelation.STRUCTURAL_PARENT,
                    HistoryRelation.ASSOCIATED_WORK,
                    HistoryRelation.ACTOR,
                }:
                    continue
                if not add(link):
                    continue
                if link.relation in {
                    HistoryRelation.RELATIONSHIP,
                    HistoryRelation.COLLECTION_MEMBER,
                }:
                    record = repo.history_document(scope, link.target, at)
                    if record is None:
                        continue
                    for endpoint in document_links(link.target, record.snapshot):
                        if endpoint.target.kind is ResourceKind.KNOWLEDGE_RECORD:
                            add(
                                HistoryLink(
                                    endpoint.target, HistoryRelation.RELATED_KNOWLEDGE
                                )
                            )
                        if (
                            collection
                            and endpoint.target.kind is ResourceKind.WORK_ITEM
                        ):
                            if add(
                                HistoryLink(
                                    endpoint.target, HistoryRelation.COLLECTION_MEMBER
                                )
                            ):
                                queue.append((endpoint.target, depth))
    return targets, truncated


def _event_relation(
    event: ActivityEvent, root: ResourceRef, targets: dict[ResourceRef, HistoryRelation]
) -> HistoryRelation:
    if event.target == root:
        return HistoryRelation.DIRECT
    if event.target in targets:
        return targets[event.target]
    if root.kind is ResourceKind.ACTOR and event.actor_id == root.id:
        return HistoryRelation.ACTOR
    return HistoryRelation.AFFECTED_RESOURCE


@dataclass(slots=True)
class HistoryContextOperations:
    _storage: Storage
    _revisions: HistoryRevisions
    _decisions: DecisionOperations

    def get_resource_timeline(
        self,
        workspace_id: UUID,
        target: Target,
        query: HistoryQueryInput | None = None,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTimeline:
        return self._timeline(workspace_id, history_target(target), query, options)

    def get_work_item_timeline(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: HistoryQueryInput | None = None,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTimeline:
        return self.get_resource_timeline(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, work_item_id),
            query,
            options,
        )

    def get_project_timeline(
        self,
        workspace_id: UUID,
        project_id: UUID,
        query: HistoryQueryInput | None = None,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTimeline:
        return self._timeline(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, validate(ID, project_id)),
            query,
            options,
            project=True,
        )

    def get_collection_timeline(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: HistoryQueryInput | None = None,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTimeline:
        return self._timeline(
            workspace_id,
            ResourceRef(ResourceKind.COLLECTION, validate(ID, collection_id)),
            query,
            options,
            collection=True,
        )

    def get_actor_timeline(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: HistoryQueryInput | None = None,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTimeline:
        return self._timeline(
            workspace_id,
            ResourceRef(ResourceKind.ACTOR, validate(ID, actor_id)),
            query,
            options,
        )

    def _timeline(
        self,
        workspace_id: UUID,
        root: ResourceRef,
        query: HistoryQueryInput | None,
        options: HistoryTraversalInput | None,
        *,
        project: bool = False,
        collection: bool = False,
    ) -> HistoryTimeline:
        scope = validate(ID, workspace_id)
        terms = validate(_TRAVERSAL, options or {})
        events = history_query(query)
        at = terms.get("as_of")
        if at is not None:
            events = replace(events, recorded_to=min(at, events.recorded_to or at))
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, root)
            targets, incomplete = timeline_scope(
                repo, scope, root, terms, project=project, collection=collection
            )
            result = repo.history_activity(
                scope,
                events,
                tuple(targets),
                touched=True,
                occurred_order=True,
                participant=root.id if root.kind is ResourceKind.ACTOR else None,
            )
            return HistoryTimeline(
                root,
                Page(
                    [
                        TimelineEntry(event, _event_relation(event, root, targets))
                        for event in result.items
                    ],
                    result.total,
                    result.limit,
                    result.offset,
                ),
                at,
                len(targets),
                incomplete or result.has_more or result.offset > 0,
            )

    def get_change_correlation_context(
        self,
        workspace_id: UUID,
        correlation_id: str,
        query: HistoryQueryInput | None = None,
    ) -> CorrelationContext:
        result = self._revisions.get_correlated_activity(
            workspace_id, correlation_id, query
        )
        operations = tuple(
            dict.fromkeys(
                event.operation_id
                for event in result.items
                if event.operation_id is not None
            )
        )
        return CorrelationContext(
            correlation_id,
            result,
            operations,
            sum(event.operation_id is None for event in result.items),
            result.has_more or result.offset > 0,
        )

    def get_resource_provenance(
        self,
        workspace_id: UUID,
        target: Target,
        options: HistoryTraversalInput | None = None,
    ) -> ProvenanceTrace:
        scope, ref = validate(ID, workspace_id), history_target(target)
        terms = validate(_TRAVERSAL, options or {})
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            return _provenance(repo, scope, ref, terms.get("as_of"))

    def get_work_trace(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTrace:
        return self.get_related_historical_records(
            workspace_id, ResourceRef(ResourceKind.WORK_ITEM, work_item_id), options
        )

    def get_knowledge_trace(
        self,
        workspace_id: UUID,
        record_id: UUID,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTrace:
        return self.get_related_historical_records(
            workspace_id, ResourceRef(ResourceKind.KNOWLEDGE_RECORD, record_id), options
        )

    def get_outcome_trace(
        self,
        workspace_id: UUID,
        target: UUID | Target,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTrace:
        ref = (
            ResourceRef(ResourceKind.WORK_ITEM, target)
            if isinstance(target, UUID)
            else target
        )
        return self.get_related_historical_records(workspace_id, ref, options)

    def get_related_historical_records(
        self,
        workspace_id: UUID,
        target: Target,
        options: HistoryTraversalInput | None = None,
    ) -> HistoryTrace:
        scope, ref = validate(ID, workspace_id), history_target(target)
        terms = validate(_TRAVERSAL, options or {})
        at, max_depth = terms.get("as_of"), terms.get("max_depth", 3)
        bound = terms.get("max_resources", 50)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            queue = deque([(ref, 0)])
            visited = {ref}
            entries: list[TraceEntry] = []
            truncated = False
            while queue:
                current, depth = queue.popleft()
                links = repo.history_neighbors(scope, current, at, bound + 1)
                truncated |= len(links) > bound
                if not terms.get("include_related", True):
                    links = tuple(
                        link
                        for link in links
                        if link.relation is HistoryRelation.PROVENANCE
                    )
                for link in links:
                    if link.target in visited:
                        continue
                    if depth >= max_depth or len(visited) >= bound:
                        truncated = True
                        continue
                    visited.add(link.target)
                    info = _provenance(repo, scope, link.target, at)
                    entries.append(TraceEntry(current, link, depth + 1, info))
                    if not info.coverage_missing:
                        queue.append((link.target, depth + 1))
            activity = repo.history_activity(
                scope,
                replace(history_query(None), limit=bound, recorded_to=at),
                tuple(sorted(visited, key=lambda value: (value.kind, value.id))),
            )
            return HistoryTrace(
                _provenance(repo, scope, ref, at),
                tuple(entries),
                activity,
                at,
                truncated or activity.has_more,
            )

    def get_historical_resource_context(
        self,
        workspace_id: UUID,
        target: Target,
        anchor: HistoricalAnchorInput | None = None,
    ) -> HistoricalContext:
        scope, ref = validate(ID, workspace_id), history_target(target)
        query = historical_anchor(anchor)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            state: HistoricalResourceState | None = None
            document: RecordedDocument | None
            semantic: Revision | None = None
            if (
                query.definition_revision is not None
                or query.content_revision is not None
            ):
                kind = (
                    RevisionKind.WORK_DEFINITION
                    if query.definition_revision is not None
                    else RevisionKind.KNOWLEDGE_CONTENT
                )
                semantic = numbered_revision(
                    repo,
                    scope,
                    ref,
                    kind,
                    query.definition_revision or query.content_revision,
                )
                selected = semantic
                if semantic.resource_version is not None:
                    selected = numbered_revision(
                        repo,
                        scope,
                        ref,
                        RevisionKind.RESOURCE_STATE,
                        semantic.resource_version,
                    )
                at = semantic.recorded_at
                state = HistoricalResourceState(
                    selected, coverage_for(repo, scope, ref)
                )
                document = None
            elif repo.history_current(scope, ref) is not None:
                selected = (
                    as_of_revision(repo, scope, ref, query.as_of)
                    if query.as_of is not None
                    else numbered_revision(
                        repo,
                        scope,
                        ref,
                        RevisionKind.RESOURCE_STATE,
                        query.resource_version,
                    )
                )
                at = query.as_of or selected.recorded_at
                state = HistoricalResourceState(
                    selected, coverage_for(repo, scope, ref)
                )
                document = None
            else:
                document = repo.history_document(scope, ref, query.as_of)
                if query.resource_version is not None or document is None:
                    raise WorkManagerError(
                        ErrorCode.HISTORICAL_STATE_UNAVAILABLE,
                        "No historical resource state for this anchor",
                    )
                at = query.as_of or document.recorded_at
            baseline = (
                semantic
                if semantic is not None
                and semantic.revision_kind is RevisionKind.WORK_DEFINITION
                else baseline_for(
                    repo,
                    scope,
                    document
                    or (
                        RecordedDocument(ref, at, state.revision.snapshot)
                        if state
                        else None
                    ),
                )
            )
            cap = min(200, query.limit + query.offset)
            known_links = repo.history_neighbors(scope, ref, at, cap + 1)
            current_links = repo.history_neighbors(scope, ref, None, cap + 1)
            known: list[HistoricalRelation] = []
            later: list[HistoricalRelation] = []
            missing = bool(state and not state.coverage.complete)
            for link in known_links[:cap]:
                resolved = repo.history_document(scope, link.target, at)
                known.append(
                    HistoricalRelation(
                        link, resolved, _baseline_ref(repo, scope, resolved)
                    )
                )
                missing |= resolved is None or (
                    link.target.kind is ResourceKind.EVIDENCE
                    and "version" not in resolved.snapshot
                )
            for link in current_links[:cap]:
                resolved = repo.history_document(scope, link.target)
                if resolved is not None and resolved.recorded_at > at:
                    later.append(
                        HistoricalRelation(
                            link, resolved, _baseline_ref(repo, scope, resolved)
                        )
                    )
            activity = repo.history_activity(
                scope,
                replace(
                    history_query(None),
                    recorded_to=at,
                    limit=query.limit,
                    offset=query.offset,
                ),
                (ref, *tuple(dict.fromkeys(link.target for link in known_links[:cap]))),
                touched=True,
            )
            bounded_baseline, baseline_total, baseline_truncated = _baseline_window(
                baseline, query.limit, query.offset
            )
            if (
                state is not None
                and baseline is not None
                and state.revision.id == baseline.id
            ):
                if bounded_baseline is not None:
                    state = replace(state, revision=bounded_baseline)
            return HistoricalContext(
                state,
                document,
                at,
                bounded_baseline,
                baseline_total,
                tuple(known[query.offset : query.offset + query.limit]),
                tuple(later[query.offset : query.offset + query.limit]),
                activity,
                missing,
                baseline_truncated
                or query.offset > 0
                or activity.has_more
                or len(known_links) > cap
                or len(current_links) > cap,
            )

    def get_historical_work_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        anchor: HistoricalAnchorInput | None = None,
    ) -> HistoricalContext:
        return self.get_historical_resource_context(
            workspace_id, ResourceRef(ResourceKind.WORK_ITEM, work_item_id), anchor
        )

    def get_historical_decision_context(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        anchor: HistoricalAnchorInput | None = None,
    ) -> HistoricalContext:
        self._decisions.get_decision(
            workspace_id, decision_id, include_archived=True, include_deleted=True
        )
        return self.get_historical_resource_context(
            workspace_id,
            ResourceRef(ResourceKind.KNOWLEDGE_RECORD, decision_id),
            anchor,
        )

    def get_historical_outcome_context(
        self,
        workspace_id: UUID,
        target: UUID | Target,
        anchor: HistoricalAnchorInput | None = None,
    ) -> HistoricalContext:
        ref = (
            ResourceRef(ResourceKind.WORK_ITEM, target)
            if isinstance(target, UUID)
            else target
        )
        return self.get_historical_resource_context(workspace_id, ref, anchor)
