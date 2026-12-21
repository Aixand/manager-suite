from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from work_manager.application.common import require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.queries import HistoryQuery
from work_manager.application.history.validation import (
    COMPARE,
    ID,
    TIME,
    VERSION,
    CompareRevisionsInput,
    HistoryQueryInput,
    HistoryTarget,
    RevisionKindInput,
    history_query,
    history_target,
    revision_kind,
)
from work_manager.application.ports import HistoryStore, Storage
from work_manager.application.queries import Page
from work_manager.application.validation import validate
from work_manager.core.history import (
    HistoricalResourceState,
    HistoryCoverage,
    Revision,
    RevisionComparison,
    RevisionKind,
    diff_documents,
)
from work_manager.core.history_documents import definition_fields
from work_manager.core.shared import (
    ActivityEvent,
    JsonObject,
    ResourceKind,
    ResourceRef,
)

Target = ResourceRef | HistoryTarget
Kind = RevisionKind | RevisionKindInput


def require_history_target(
    repo: HistoryStore, scope: UUID, target: ResourceRef
) -> None:
    if not repo.history_target_exists(scope, target):
        raise WorkManagerError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Historical resource was not found in this workspace",
            {"resource_kind": target.kind.value, "resource_id": str(target.id)},
        )


def require_revision(repo: HistoryStore, scope: UUID, identifier: UUID) -> Revision:
    record = repo.history_revision(scope, identifier)
    if record is None:
        raise WorkManagerError(
            ErrorCode.REVISION_NOT_FOUND, "Revision was not found in this workspace"
        )
    return record


def numbered_revision(
    repo: HistoryStore,
    scope: UUID,
    target: ResourceRef,
    kind: RevisionKind,
    number: int | None,
    *,
    before: int | None = None,
) -> Revision:
    record = repo.history_revision_number(scope, target, kind, number, before=before)
    if record is None:
        raise WorkManagerError(
            ErrorCode.REVISION_NOT_FOUND,
            "The requested revision is unavailable",
            {"revision_kind": kind.value, "revision_number": number},
        )
    return record


def coverage_for(
    repo: HistoryStore, scope: UUID, target: ResourceRef
) -> HistoryCoverage:
    snapshot = repo.history_current(scope, target)
    state = RevisionKind.RESOURCE_STATE
    first = repo.history_revision_number(scope, target, state, None, first=True)
    latest = repo.history_revision_number(scope, target, state, None)
    origin = (
        snapshot.document.get("created_at", snapshot.document.get("recorded_at"))
        if snapshot is not None
        else None
    )
    count = (
        repo.history_revisions(
            scope, target, HistoryQuery(revision_kind=state, limit=1)
        ).total
        if first is not None and not first.backfilled
        else 0
    )
    return HistoryCoverage(
        target,
        datetime.fromisoformat(origin) if isinstance(origin, str) else None,
        first.resource_version if first else None,
        latest.resource_version if latest else None,
        first.recorded_at if first else None,
        latest.recorded_at if latest else None,
        bool(
            first
            and latest
            and snapshot
            and first.resource_version == 1
            and not first.backfilled
            and latest.resource_version == snapshot.version
            and count == snapshot.version
        ),
    )


def as_of_revision(
    repo: HistoryStore,
    scope: UUID,
    target: ResourceRef,
    at: datetime,
) -> Revision:
    state = repo.history_revision_number(
        scope, target, RevisionKind.RESOURCE_STATE, None, as_of=at
    )
    if state is not None:
        return state
    coverage = coverage_for(repo, scope, target)
    reason = (
        "resource_not_yet_created"
        if coverage.created_at is not None and at < coverage.created_at
        else "history_unavailable"
    )
    raise WorkManagerError(
        ErrorCode.HISTORICAL_STATE_UNAVAILABLE,
        "No recorded resource state at that time",
        {
            "reason": reason,
            "as_of": at.isoformat(),
            "earliest_available_version": coverage.earliest_available_version,
        },
    )


def _comparable(value: Revision) -> JsonObject:
    if value.revision_kind is RevisionKind.WORK_DEFINITION:
        return {
            "definition": value.snapshot.get("definition"),
            "criteria": value.snapshot.get("criteria"),
        }
    return value.snapshot


def compare(
    left: Revision, right: Revision, options: CompareRevisionsInput | None = None
) -> RevisionComparison:
    if left.workspace_id != right.workspace_id or left.target != right.target:
        raise WorkManagerError(
            ErrorCode.REVISION_TARGET_MISMATCH, "Revisions refer to different resources"
        )
    if left.revision_kind is not right.revision_kind:
        raise WorkManagerError(
            ErrorCode.REVISION_KIND_MISMATCH, "Revision kinds must match"
        )
    data = validate(COMPARE, {} if options is None else options)
    fields = (
        frozenset({"definition", "criteria"})
        if left.revision_kind is RevisionKind.WORK_DEFINITION
        else definition_fields(left.target.kind)
    )
    changes = diff_documents(
        _comparable(left),
        _comparable(right),
        definition_fields=fields,
        include=tuple(data.get("include_paths", [])),
        exclude=tuple(data.get("exclude_paths", [])),
        include_system=data.get("include_system", False),
    )
    return RevisionComparison(
        left.target,
        left,
        right,
        changes,
        left.definition_revision != right.definition_revision,
        left.content_revision != right.content_revision,
    )


@dataclass(slots=True)
class HistoryRevisions:
    _storage: Storage

    def get_revision(self, workspace_id: UUID, revision_id: UUID) -> Revision:
        scope, identifier = validate(ID, workspace_id), validate(ID, revision_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_revision(repo, scope, identifier)

    def list_resource_revisions(
        self, workspace_id: UUID, target: Target, query: HistoryQueryInput | None = None
    ) -> Page[Revision]:
        scope, ref = validate(ID, workspace_id), history_target(target)
        terms = history_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            return repo.history_revisions(scope, ref, terms)

    def get_resource_revision(
        self,
        workspace_id: UUID,
        target: Target,
        revision_number: int,
        kind: Kind = RevisionKind.RESOURCE_STATE,
    ) -> Revision:
        scope, ref = validate(ID, workspace_id), history_target(target)
        number, selected = validate(VERSION, revision_number), revision_kind(kind)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            return numbered_revision(repo, scope, ref, selected, number)

    def get_latest_resource_revision(
        self,
        workspace_id: UUID,
        target: Target,
        kind: Kind = RevisionKind.RESOURCE_STATE,
    ) -> Revision:
        scope, ref, selected = (
            validate(ID, workspace_id),
            history_target(target),
            revision_kind(kind),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            return numbered_revision(repo, scope, ref, selected, None)

    def get_previous_resource_revision(
        self,
        workspace_id: UUID,
        target: Target,
        before_revision: int,
        kind: Kind = RevisionKind.RESOURCE_STATE,
    ) -> Revision:
        scope, ref = validate(ID, workspace_id), history_target(target)
        before, selected = validate(VERSION, before_revision), revision_kind(kind)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            return numbered_revision(repo, scope, ref, selected, None, before=before)

    def list_work_definition_revisions(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[Revision]:
        return self.list_resource_revisions(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, work_item_id),
            {**(query or {}), "revision_kind": "work_definition"},
        )

    def list_knowledge_content_revisions(
        self,
        workspace_id: UUID,
        knowledge_record_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[Revision]:
        return self.list_resource_revisions(
            workspace_id,
            ResourceRef(ResourceKind.KNOWLEDGE_RECORD, knowledge_record_id),
            {**(query or {}), "revision_kind": "knowledge_content"},
        )

    def get_resource_at_version(
        self, workspace_id: UUID, target: Target, resource_version: int
    ) -> HistoricalResourceState:
        return self.get_resource_at_revision(workspace_id, target, resource_version)

    def get_resource_at_revision(
        self,
        workspace_id: UUID,
        target: Target,
        revision_number: int,
        kind: Kind = RevisionKind.RESOURCE_STATE,
    ) -> HistoricalResourceState:
        scope, ref = validate(ID, workspace_id), history_target(target)
        number, selected = validate(VERSION, revision_number), revision_kind(kind)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            revision = numbered_revision(repo, scope, ref, selected, number)
            return HistoricalResourceState(revision, coverage_for(repo, scope, ref))

    def get_resource_as_of(
        self,
        workspace_id: UUID,
        target: Target,
        as_of: datetime,
    ) -> HistoricalResourceState:
        scope, ref, at = (
            validate(ID, workspace_id),
            history_target(target),
            validate(TIME, as_of),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            state = as_of_revision(repo, scope, ref, at)
            return HistoricalResourceState(state, coverage_for(repo, scope, ref))

    def get_history_coverage(
        self, workspace_id: UUID, target: Target
    ) -> HistoryCoverage:
        scope, ref = validate(ID, workspace_id), history_target(target)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            return coverage_for(repo, scope, ref)

    def compare_resource_revisions(
        self,
        workspace_id: UUID,
        from_revision_id: UUID,
        to_revision_id: UUID,
        options: CompareRevisionsInput | None = None,
    ) -> RevisionComparison:
        scope = validate(ID, workspace_id)
        left, right = validate(ID, from_revision_id), validate(ID, to_revision_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return compare(
                require_revision(repo, scope, left),
                require_revision(repo, scope, right),
                options,
            )

    def compare_work_definition_revisions(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        from_revision: int,
        to_revision: int,
        options: CompareRevisionsInput | None = None,
    ) -> RevisionComparison:
        return self._compare_semantic(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, work_item_id),
            RevisionKind.WORK_DEFINITION,
            from_revision,
            to_revision,
            options,
        )

    def compare_knowledge_content_revisions(
        self,
        workspace_id: UUID,
        knowledge_record_id: UUID,
        from_revision: int,
        to_revision: int,
        options: CompareRevisionsInput | None = None,
    ) -> RevisionComparison:
        return self._compare_semantic(
            workspace_id,
            ResourceRef(ResourceKind.KNOWLEDGE_RECORD, knowledge_record_id),
            RevisionKind.KNOWLEDGE_CONTENT,
            from_revision,
            to_revision,
            options,
        )

    def _compare_semantic(
        self,
        workspace_id: UUID,
        target: ResourceRef,
        kind: RevisionKind,
        from_number: int,
        to_number: int,
        options: CompareRevisionsInput | None,
    ) -> RevisionComparison:
        scope, ref = validate(ID, workspace_id), history_target(target)
        left, right = validate(VERSION, from_number), validate(VERSION, to_number)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            return compare(
                numbered_revision(repo, scope, ref, kind, left),
                numbered_revision(repo, scope, ref, kind, right),
                options,
            )

    def compare_revision_with_current(
        self,
        workspace_id: UUID,
        revision_id: UUID,
        options: CompareRevisionsInput | None = None,
    ) -> RevisionComparison:
        scope, identifier = validate(ID, workspace_id), validate(ID, revision_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            source = require_revision(repo, scope, identifier)
            actual = repo.history_current(scope, source.target)
            number: int | None = None
            if actual is not None:
                number = {
                    RevisionKind.RESOURCE_STATE: actual.version,
                    RevisionKind.WORK_DEFINITION: actual.definition_revision,
                    RevisionKind.KNOWLEDGE_CONTENT: actual.content_revision,
                }.get(source.revision_kind)
            current = numbered_revision(
                repo, scope, source.target, source.revision_kind, number
            )
            if (
                source.revision_kind is RevisionKind.RESOURCE_STATE
                and actual is not None
                and current.snapshot != actual.document
            ):
                raise WorkManagerError(
                    ErrorCode.HISTORY_INTEGRITY_ERROR,
                    "The canonical resource differs from its recorded revision",
                )
            return compare(source, current, options)

    def list_workspace_activity(
        self,
        workspace_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[ActivityEvent]:
        return self._history_events(workspace_id, history_query(query))

    def list_resource_activity(
        self, workspace_id: UUID, target: Target, query: HistoryQueryInput | None = None
    ) -> Page[ActivityEvent]:
        return self._history_events(
            workspace_id, history_query(query), history_target(target)
        )

    def list_actor_activity(
        self, workspace_id: UUID, actor_id: UUID, query: HistoryQueryInput | None = None
    ) -> Page[ActivityEvent]:
        actor = validate(ID, actor_id)
        return self._history_events(
            workspace_id, replace(history_query(query), actor_id=actor)
        )

    def list_recent_changes(
        self,
        workspace_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[ActivityEvent]:
        return self.list_workspace_activity(workspace_id, query)

    def list_definition_changes(
        self,
        workspace_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[Revision]:
        return self._history_semantic(
            workspace_id,
            replace(history_query(query), revision_kind=RevisionKind.WORK_DEFINITION),
        )

    def list_knowledge_changes(
        self,
        workspace_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[Revision]:
        return self._history_semantic(
            workspace_id,
            replace(history_query(query), revision_kind=RevisionKind.KNOWLEDGE_CONTENT),
        )

    def list_revision_restorations(
        self,
        workspace_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[ActivityEvent]:
        return self._history_events(
            workspace_id, replace(history_query(query), restorations=True)
        )

    def list_historical_corrections(
        self,
        workspace_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[ActivityEvent]:
        return self._history_events(
            workspace_id, replace(history_query(query), correction=True)
        )

    def get_correlated_activity(
        self,
        workspace_id: UUID,
        correlation_id: str,
        query: HistoryQueryInput | None = None,
    ) -> Page[ActivityEvent]:
        terms = history_query({**(query or {}), "correlation_id": correlation_id})
        return self._history_events(workspace_id, terms)

    def list_operation_events(
        self,
        workspace_id: UUID,
        operation_id: UUID,
        query: HistoryQueryInput | None = None,
    ) -> Page[ActivityEvent]:
        terms = history_query(
            {"direction": "asc", **(query or {}), "operation_id": operation_id}
        )
        return self._history_events(workspace_id, terms)

    def _history_semantic(
        self, workspace_id: UUID, query: HistoryQuery
    ) -> Page[Revision]:
        scope = validate(ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.history_revisions(scope, None, query)

    def _history_events(
        self,
        workspace_id: UUID,
        query: HistoryQuery,
        target: ResourceRef | None = None,
    ) -> Page[ActivityEvent]:
        scope = validate(ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if target is not None:
                require_history_target(repo, scope, target)
            return repo.history_activity(
                scope, query, (target,) if target is not None else None
            )
