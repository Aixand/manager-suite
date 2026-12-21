from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Annotated, TypeVar
from uuid import UUID

from pydantic import Field, TypeAdapter, with_config

from work_manager.application.discovery.fields import MAX_CANDIDATES
from work_manager.application.discovery.queries import (
    DiscoveryQueries,
    Spec,
    bound_session,
    execution,
    matching,
    page_items,
    sort_matches,
)
from work_manager.application.discovery.reader import PinnedReader, pinned_reader
from work_manager.application.discovery.redaction import (
    redact_context,
    redact_history_changes,
)
from work_manager.application.discovery.validation import (
    ID,
    STRICT,
    TIME,
    VisibilityInput,
    parse_query,
    query_document,
)
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.context import (
    HistoricalContext,
    HistoricalRelation,
)
from work_manager.application.history.queries import HistoryQuery
from work_manager.application.history.validation import (
    HistoricalAnchorInput,
    HistoryTarget,
    history_target,
)
from work_manager.application.intake.creation import caller_context
from work_manager.application.knowledge.context import applicability_query
from work_manager.application.knowledge.results import (
    ApplicabilityReason,
    ApplicabilityReasonKind,
    ApplicableKnowledge,
)
from work_manager.application.knowledge.validation import (
    ApplicabilityQueryInput,
    KnowledgeKindInput,
)
from work_manager.application.organization.rules import visible_work_item
from work_manager.application.ports import RequestScope, Storage, WorkRepository
from work_manager.application.queries import Page
from work_manager.application.relationships.validation import CoordinationQueryInput
from work_manager.application.validation import CallerContext, validate
from work_manager.core.coordination import BlockerInfo, DependencyInfo
from work_manager.core.discovery import (
    DiscoveryRecord,
    DiscoveryVisibility,
    QueryAll,
    QueryOperator,
    QueryPage,
    QueryPredicate,
    QuerySpec,
    ResourceFamily,
)
from work_manager.core.documents import timestamp
from work_manager.core.history import Revision
from work_manager.core.knowledge import DecisionDetails, DecisionStatus, KnowledgeKind
from work_manager.core.shared import ResourceKind, ResourceRef


@with_config(STRICT)
class KnowledgeDiscoveryInput(ApplicabilityQueryInput, total=False):
    kinds: Annotated[list[KnowledgeKindInput], Field(min_length=1, max_length=6)]
    reason_kinds: Annotated[list[str], Field(min_length=1, max_length=12)]
    produced_only: bool
    maximum_ancestor_distance: Annotated[int, Field(ge=0, le=20)]
    maximum_descendant_distance: Annotated[int, Field(ge=0, le=20)]


_KNOWLEDGE = TypeAdapter(KnowledgeDiscoveryInput)
_VISIBILITY = TypeAdapter(VisibilityInput)
_SCAN_PAGE_SIZE = 256
T = TypeVar("T")


def _scan_pages(repo: RequestScope, load: Callable[[int, int], Page[T]]) -> Iterator[T]:
    offset = 0
    while True:
        repo.check_request_deadline()
        page = load(_SCAN_PAGE_SIZE, offset)
        for value in page.items:
            repo.check_request_deadline()
            yield value
        if not page.has_more:
            return
        offset += len(page.items)


@dataclass(frozen=True, slots=True)
class DependencyDiscoveryContext:
    target: ResourceRef
    resource_version: int
    ready: bool
    prerequisites: tuple[DependencyInfo, ...]
    dependents: tuple[DependencyInfo, ...]
    blockers: tuple[BlockerInfo, ...]
    incomplete: bool
    prerequisites_have_more: bool
    dependents_have_more: bool


def visible_blocker(view: DiscoveryView, value: BlockerInfo) -> bool:
    return all(
        identifier is None or view.visible(ResourceRef(kind, identifier))
        for kind, identifier in (
            (ResourceKind.WORK_ITEM, value.prerequisite_id),
            (ResourceKind.RELATIONSHIP, value.relationship_id),
            (ResourceKind.WORK_BLOCKER, value.explicit_blocker_id),
        )
    )


def _visible_reason(
    view: DiscoveryView, relation_view: DiscoveryView, reason: ApplicabilityReason
) -> bool:
    if reason.relationship_id is not None and not relation_view.visible(
        ResourceRef(ResourceKind.RELATIONSHIP, reason.relationship_id)
    ):
        return False
    if reason.resource_id is None:
        return True
    kind = (
        ResourceKind.WORKSPACE
        if reason.kind is ApplicabilityReasonKind.WORKSPACE_SCOPE
        else ResourceKind.COLLECTION
        if reason.kind is ApplicabilityReasonKind.COLLECTION_SCOPE
        else ResourceKind.WORK_ITEM
    )
    return view.visible(ResourceRef(kind, reason.resource_id))


def applicable_in_view(
    repo: WorkRepository,
    scope: UUID,
    root: UUID,
    query: KnowledgeDiscoveryInput | None,
    *,
    kind: KnowledgeKind | None = None,
    project: bool = False,
    accepted_only: bool = False,
) -> Page[ApplicableKnowledge]:
    data = validate(_KNOWLEDGE, query or {})
    filtered = {
        key: value
        for key, value in data.items()
        if key
        not in {
            "kinds",
            "reason_kinds",
            "produced_only",
            "maximum_ancestor_distance",
            "maximum_descendant_distance",
        }
    }
    page, options, visibility = applicability_query(
        TypeAdapter(ApplicabilityQueryInput).validate_python(filtered),
        kind=kind,
        accepted_only=accepted_only,
    )
    try:
        reasons = {
            ApplicabilityReasonKind(value) for value in data.get("reason_kinds", [])
        }
    except ValueError as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_QUERY_VALUE, "Unknown knowledge applicability reason"
        ) from exc
    if data.get("produced_only"):
        produced = {
            ApplicabilityReasonKind.PROVENANCE,
            ApplicabilityReasonKind.ORIGIN_RELATIONSHIP,
        }
        reasons = reasons & produced if reasons else produced
        if not reasons:
            return Page([], 0, page.limit, page.offset)
    selected_kinds = {KnowledgeKind(value) for value in data.get("kinds", [])}
    root_mode = (
        DiscoveryVisibility.HISTORICAL
        if data.get("include_deleted_work", False)
        else DiscoveryVisibility.INCLUDE_ARCHIVED
        if data.get("include_archived_work", False)
        else DiscoveryVisibility.AVAILABLE
    )
    view = DiscoveryView(repo, scope, root_mode)
    target = ResourceRef(ResourceKind.WORK_ITEM, root)
    view.require(target)
    work = visible_work_item(repo, scope, root, visibility)
    options = replace(
        options,
        include_descendants=project,
        maximum_ancestor_depth=data.get("maximum_ancestor_distance"),
        maximum_descendant_depth=data.get("maximum_descendant_distance"),
    )
    records_view = DiscoveryView(
        repo,
        scope,
        DiscoveryVisibility.HISTORICAL
        if data.get("deletion_state") in {"any", "only"}
        else DiscoveryVisibility.INCLUDE_ARCHIVED
        if data.get("archive_state") in {"any", "only"}
        or data.get("include_historical")
        else root_mode,
    )
    governing_view = DiscoveryView(repo, scope, DiscoveryVisibility.INCLUDE_ARCHIVED)
    approved: list[ApplicableKnowledge] = []
    for value in _scan_pages(
        repo,
        lambda size, offset: repo.applicable_knowledge(
            scope, work, replace(page, limit=size, offset=offset), options
        ),
    ):
        if selected_kinds and value.record.kind not in selected_kinds:
            continue
        ref = ResourceRef(ResourceKind.KNOWLEDGE_RECORD, value.record.id)
        detail = value.record.details
        governing = (
            isinstance(detail, DecisionDetails)
            and detail.status is DecisionStatus.ACCEPTED
        )
        current_view = (
            governing_view
            if governing and value.record.archived_at is not None
            else records_view
        )
        if not current_view.visible(ref):
            continue
        relevant = tuple(
            reason
            for reason in value.applicability_reasons
            if (not reasons or reason.kind in reasons)
            and _visible_reason(view, current_view, reason)
        )
        if relevant:
            if len(approved) == MAX_CANDIDATES:
                raise WorkManagerError(
                    ErrorCode.QUERY_EVALUATION_LIMIT,
                    "Knowledge applicability exceeds the exact limit",
                )
            approved.append(replace(value, applicability_reasons=relevant))
    return Page(
        approved[page.offset : page.offset + page.limit],
        len(approved),
        page.limit,
        page.offset,
    )


def dependency_in_view(
    reader: PinnedReader,
    view: DiscoveryView,
    item_id: UUID,
    query: CoordinationQueryInput | None = None,
) -> DependencyDiscoveryContext:
    root = ResourceRef(ResourceKind.WORK_ITEM, item_id)
    view.require(root)
    terms: CoordinationQueryInput = {
        **(query or {}),
        "include_archived": view.visibility is not DiscoveryVisibility.AVAILABLE,
        "include_deleted": view.visibility is DiscoveryVisibility.HISTORICAL,
    }
    result = reader.get_coordination_context(view.scope, item_id, terms)
    prerequisites = tuple(
        value
        for value in result.prerequisites.items
        if view.visible(ResourceRef(ResourceKind.RELATIONSHIP, value.relationship.id))
    )
    dependents = tuple(
        value
        for value in result.dependents.items
        if view.visible(ResourceRef(ResourceKind.RELATIONSHIP, value.relationship.id))
    )
    blockers = tuple(
        value for value in result.blockers.items if visible_blocker(view, value)
    )
    return DependencyDiscoveryContext(
        root,
        result.work_item.version,
        result.readiness.ready,
        prerequisites,
        dependents,
        blockers,
        result.truncated
        or len(prerequisites) < len(result.prerequisites.items)
        or len(dependents) < len(result.dependents.items)
        or len(blockers) < len(result.blockers.items),
        result.prerequisites.has_more,
        result.dependents.has_more,
    )


def historical_in_view(
    reader: PinnedReader,
    view: DiscoveryView,
    ref: ResourceRef,
    anchor: HistoricalAnchorInput,
    include_later: bool,
) -> HistoricalContext:
    view.require(ref)
    original = reader.get_historical_resource_context(view.scope, ref, anchor)

    def redact_relation(value: HistoricalRelation) -> HistoricalRelation:
        record = value.record
        return replace(
            value,
            record=replace(record, snapshot=redact_context(view, record.snapshot))
            if record is not None
            else None,
        )

    def redact_revision(value: Revision) -> Revision:
        return replace(
            value,
            snapshot=redact_context(view, value.snapshot),
            changes=redact_history_changes(view, value.changes),
        )

    known = tuple(
        redact_relation(value)
        for value in original.known_related
        if view.visible(value.link.target)
    )
    later = (
        tuple(
            redact_relation(value)
            for value in original.later_related
            if view.visible(value.link.target)
        )
        if include_later
        else ()
    )
    events = [
        replace(
            value,
            changes=redact_context(view, value.changes),
            field_changes=redact_history_changes(view, value.field_changes),
            revisions=tuple(
                entry for entry in value.revisions if view.visible(entry.target)
            ),
        )
        for value in original.activity.items
        if view.visible(value.target)
    ]
    event_page = Page(
        events, len(events), original.activity.limit, original.activity.offset
    )
    return replace(
        original,
        known_related=known,
        later_related=later,
        activity=event_page,
        state=replace(original.state, revision=redact_revision(original.state.revision))
        if original.state
        else None,
        immutable_record=replace(
            original.immutable_record,
            snapshot=redact_context(view, original.immutable_record.snapshot),
        )
        if original.immutable_record
        else None,
        definition_baseline=redact_revision(original.definition_baseline)
        if original.definition_baseline
        else None,
    )


@dataclass(slots=True)
class DiscoveryAdapters:
    _storage: Storage
    _queries: DiscoveryQueries

    def get_dependency_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: CoordinationQueryInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> DependencyDiscoveryContext:
        scope, item_id = validate(ID, workspace_id), validate(ID, work_item_id)
        request = query or {}
        mode = (
            DiscoveryVisibility.HISTORICAL
            if request.get("include_deleted")
            else DiscoveryVisibility.INCLUDE_ARCHIVED
            if request.get("include_archived")
            else DiscoveryVisibility.AVAILABLE
        )
        with self._storage.transaction() as repo:
            bound_session(
                repo,
                scope,
                caller_context(context),
                {"dependencies": str(item_id)},
                None,
                None,
            )
            return dependency_in_view(
                pinned_reader(repo), DiscoveryView(repo, scope, mode), item_id, request
            )

    def query_applicable_knowledge(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: KnowledgeDiscoveryInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> Page[ApplicableKnowledge]:
        return self._knowledge(workspace_id, work_item_id, query, context)

    def query_applicable_decisions(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: KnowledgeDiscoveryInput | None = None,
        *,
        accepted_only: bool = False,
        context: CallerContext | None = None,
    ) -> Page[ApplicableKnowledge]:
        return self._knowledge(
            workspace_id,
            work_item_id,
            query,
            context,
            kind=KnowledgeKind.DECISION,
            accepted_only=accepted_only,
        )

    def query_work_findings(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: KnowledgeDiscoveryInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> Page[ApplicableKnowledge]:
        return self._knowledge(
            workspace_id, work_item_id, query, context, kind=KnowledgeKind.FINDING
        )

    def query_project_knowledge(
        self,
        workspace_id: UUID,
        project_id: UUID,
        query: KnowledgeDiscoveryInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> Page[ApplicableKnowledge]:
        return self._knowledge(workspace_id, project_id, query, context, project=True)

    def get_knowledge_applicability_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: KnowledgeDiscoveryInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> Page[ApplicableKnowledge]:
        return self.query_applicable_knowledge(
            workspace_id, work_item_id, query, context=context
        )

    def _knowledge(
        self,
        workspace_id: UUID,
        root: UUID,
        query: KnowledgeDiscoveryInput | None,
        context: CallerContext | None,
        *,
        kind: KnowledgeKind | None = None,
        accepted_only: bool = False,
        project: bool = False,
    ) -> Page[ApplicableKnowledge]:
        scope, identifier = validate(ID, workspace_id), validate(ID, root)
        with self._storage.transaction() as repo:
            bound_session(
                repo,
                scope,
                caller_context(context),
                {"knowledge": str(identifier)},
                None,
                None,
            )
            return applicable_in_view(
                repo,
                scope,
                identifier,
                query,
                kind=kind,
                project=project,
                accepted_only=accepted_only,
            )

    def query_activity(
        self,
        workspace_id: UUID,
        query: Spec | None = None,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        spec = (
            parse_query(query)
            if query is not None
            else QuerySpec(
                1,
                ResourceFamily.ACTIVITY_EVENT,
                QueryAll(()),
                (),
                DiscoveryVisibility.AVAILABLE,
            )
        )
        if spec.family is not ResourceFamily.ACTIVITY_EVENT:
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_QUERY_FAMILY,
                "Query family must be activity_event",
            )
        return self._queries.query_resources(
            workspace_id, spec, page_size=page_size, cursor=cursor, context=context
        )

    def query_revisions(
        self,
        workspace_id: UUID,
        query: Spec | None = None,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        spec = (
            parse_query(query)
            if query is not None
            else QuerySpec(
                1,
                ResourceFamily.REVISION,
                QueryAll(()),
                (),
                DiscoveryVisibility.AVAILABLE,
            )
        )
        if spec.family is not ResourceFamily.REVISION:
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_QUERY_FAMILY, "Query family must be revision"
            )
        return self._queries.query_resources(
            workspace_id, spec, page_size=page_size, cursor=cursor, context=context
        )

    def query_changed_resources(
        self,
        workspace_id: UUID,
        query: Spec,
        *,
        since: datetime,
        until: datetime | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        scope, spec, ctx = (
            validate(ID, workspace_id),
            parse_query(query),
            caller_context(context),
        )
        low, high = (
            validate(TIME, since),
            validate(TIME, until) if until is not None else None,
        )
        if high is not None and high < low:
            raise WorkManagerError(
                ErrorCode.INVALID_TIME_WINDOW, "Invalid recorded change time range"
            )
        size, after, _ = execution(page_size, cursor, None)
        with self._storage.transaction() as repo:
            run = bound_session(
                repo,
                scope,
                ctx,
                {
                    "query": query_document(spec),
                    "changed_from": timestamp(low),
                    "changed_until": timestamp(high) if high is not None else None,
                },
                None,
                after,
            )
            view = DiscoveryView(repo, scope, spec.visibility)
            refs: set[UUID] = set()
            changes = HistoryQuery(
                recorded_from=low, recorded_to=high or run.evaluated_at
            )
            kind = ResourceKind(spec.family.value)
            visible_events = 0
            for event in _scan_pages(
                repo,
                lambda size, offset: repo.history_activity(
                    scope, replace(changes, limit=size, offset=offset)
                ),
            ):
                targets = {event.target, *(value.target for value in event.revisions)}
                visible = {
                    target.id
                    for target in targets
                    if target.kind is kind and view.visible(target)
                }
                if not visible:
                    continue
                if visible_events == MAX_CANDIDATES:
                    raise WorkManagerError(
                        ErrorCode.QUERY_EVALUATION_LIMIT,
                        "Change activity exceeds the exact limit",
                    )
                visible_events += 1
                refs.update(visible)
            values = matching(
                repo, view, spec, run.evaluated_at, identifiers=tuple(sorted(refs))
            )
            items = [match.record for match in sort_matches(values, spec)]
            return page_items(items, run, size, lambda value: value.target.id.hex)

    def query_stale_outcomes(
        self,
        workspace_id: UUID,
        query: Spec | None = None,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        spec = (
            parse_query(query)
            if query is not None
            else QuerySpec(
                1,
                ResourceFamily.WORK_ITEM,
                QueryAll(()),
                (),
                DiscoveryVisibility.AVAILABLE,
            )
        )
        if spec.family is not ResourceFamily.WORK_ITEM:
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_QUERY_FAMILY, "Query family must be work_item"
            )
        spec = replace(
            spec,
            where=QueryAll(
                (spec.where, QueryPredicate("stale_evaluation", QueryOperator.EQ, True))
            ),
        )
        return self._queries.query_resources(
            workspace_id, spec, page_size=page_size, cursor=cursor, context=context
        )

    def query_historical_context(
        self,
        workspace_id: UUID,
        target: ResourceRef | HistoryTarget,
        anchor: HistoricalAnchorInput,
        *,
        visibility: VisibilityInput = "available",
        include_later: bool = False,
        context: CallerContext | None = None,
    ) -> HistoricalContext:
        scope, ref = validate(ID, workspace_id), history_target(target)
        mode = DiscoveryVisibility(validate(_VISIBILITY, visibility))
        if not any(
            key in anchor
            for key in (
                "resource_version",
                "definition_revision",
                "content_revision",
                "as_of",
            )
        ):
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_HISTORICAL_QUERY,
                "Provide an explicit historical anchor",
            )
        with self._storage.transaction() as repo:
            bound_session(
                repo,
                scope,
                caller_context(context),
                {"historical": str(ref.id)},
                None,
                None,
            )
            return historical_in_view(
                pinned_reader(repo),
                DiscoveryView(repo, scope, mode),
                ref,
                anchor,
                include_later,
            )
