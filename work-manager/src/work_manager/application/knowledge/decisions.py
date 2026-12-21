from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.queries import page_query
from work_manager.application.common import (
    check_version,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.knowledge.records import (
    FLAG,
    ID,
    VERSION,
    KnowledgeRecords,
)
from work_manager.application.knowledge.rules import (
    decision_details,
    persist_revision,
    require_available,
    require_knowledge,
    save_knowledge,
    scope_identity,
)
from work_manager.application.knowledge.validation import (
    CreateDecision,
    DecisionCorrection,
    KnowledgePatch,
    KnowledgeQueryInput,
)
from work_manager.application.ports import (
    KnowledgeMutationStore,
    KnowledgeRelationshipStore,
    RelationshipStore,
    Storage,
)
from work_manager.application.queries import Page, RelationshipQuery
from work_manager.application.relationships.rules import (
    create_typed_relationship_record,
)
from work_manager.application.validation import CallerContext, Pagination, validate
from work_manager.core.knowledge import (
    AcceptedDecisionSnapshot,
    DecisionRevision,
    DecisionStatus,
    DecisionType,
    KnowledgeKind,
    KnowledgeRecord,
    ScopeKind,
)
from work_manager.core.knowledge_documents import (
    decision_markdown_sections,
    knowledge_content,
)
from work_manager.core.relationships import (
    Relationship,
    RelationshipDirection,
    RelationshipKind,
)
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    ResourceKind,
    ResourceRef,
    Title,
    utc_now,
)

_CORRECTION = TypeAdapter(DecisionCorrection)
_CREATE_DECISION = TypeAdapter(CreateDecision)

_TRANSITIONS = {
    DecisionStatus.ACCEPTED: (DecisionStatus.PROPOSED, ActivityType.DECISION_ACCEPTED),
    DecisionStatus.REJECTED: (DecisionStatus.PROPOSED, ActivityType.DECISION_REJECTED),
    DecisionStatus.PROPOSED: (DecisionStatus.REJECTED, ActivityType.DECISION_REOPENED),
}


@dataclass(frozen=True, slots=True)
class SupersessionResult:
    previous_decision: KnowledgeRecord
    replacement_decision: KnowledgeRecord
    relationship: Relationship


@dataclass(frozen=True, slots=True)
class DecisionSupersessionChain:
    records: tuple[KnowledgeRecord, ...]
    relationships: tuple[Relationship, ...]
    truncated: bool


def need_decision_reason(ctx: CallerContext) -> str:
    reason = ctx.get("reason", "")
    if not reason.strip():
        raise WorkManagerError(
            ErrorCode.DECISION_REASON_REQUIRED, "This operation requires a reason"
        )
    return reason


def transition_decision(
    repo: KnowledgeMutationStore,
    current: KnowledgeRecord,
    target: DecisionStatus,
    actor: UUID,
    ctx: CallerContext,
    at: datetime,
) -> KnowledgeRecord:
    require_available(current)
    state = decision_details(current)
    source, event = _TRANSITIONS[target]
    if state.status is not source:
        raise WorkManagerError(
            ErrorCode.INVALID_DECISION_TRANSITION,
            "The requested decision transition is unavailable",
            {"source": state.status.value, "destination": target.value},
        )
    if target is DecisionStatus.ACCEPTED:
        if not state.decision.strip():
            raise WorkManagerError(
                ErrorCode.DECISION_CONTENT_REQUIRED,
                "Acceptance requires a decision statement",
            )
        if not state.rationale.strip():
            raise WorkManagerError(
                ErrorCode.DECISION_RATIONALE_REQUIRED, "Acceptance requires a rationale"
            )
        if (
            repo.get_decision_revision(
                current.workspace_id, current.id, current.content_revision
            )
            is None
        ):
            persist_revision(repo, current, actor, ctx)
        proposed = replace(
            state,
            status=target,
            accepted_at=at,
            accepted_by=actor,
            accepted_content_revision=current.content_revision,
        )
    elif target is DecisionStatus.REJECTED:
        proposed = replace(
            state,
            status=target,
            rejected_by=actor,
            rejected_at=at,
            rejection_reason=need_decision_reason(ctx),
        )
    else:
        need_decision_reason(ctx)
        proposed = replace(
            state,
            status=target,
            rejected_at=None,
            rejected_by=None,
            rejection_reason=None,
        )
    return save_knowledge(
        repo,
        current,
        replace(current, details=proposed),
        actor,
        event,
        ctx,
        at,
    )


def _decision_link_query(
    identifier: UUID, direction: RelationshipDirection, limit: int, offset: int
) -> RelationshipQuery:
    return RelationshipQuery(
        kind=RelationshipKind.SUPERSEDES,
        source_kind=ResourceKind.KNOWLEDGE_RECORD,
        target_kind=ResourceKind.KNOWLEDGE_RECORD,
        knowledge_record_id=identifier,
        direction=direction,
        limit=limit,
        offset=offset,
    )


def _successor(
    repo: RelationshipStore, scope: UUID, record_id: UUID
) -> Relationship | None:
    result = repo.list_relationships(
        scope, _decision_link_query(record_id, RelationshipDirection.INCOMING, 1, 0)
    )
    return result.items[0] if result.items else None


def decision_chain(
    repo: KnowledgeRelationshipStore,
    start: KnowledgeRecord,
    *,
    limit: int | None = None,
) -> DecisionSupersessionChain:
    visited = {start.id}
    records = [start]
    links: list[Relationship] = []
    current = start
    while True:
        link = _successor(repo, start.workspace_id, current.id)
        if link is None:
            if decision_details(current).status is DecisionStatus.SUPERSEDED:
                raise WorkManagerError(
                    ErrorCode.PERSISTENCE_ERROR,
                    "A superseded decision has no replacement",
                )
            return DecisionSupersessionChain(tuple(records), tuple(links), False)
        if link.source.id in visited:
            raise WorkManagerError(
                ErrorCode.DECISION_SUPERSESSION_CYCLE,
                "Decision history contains a cycle",
            )
        if limit is not None and len(links) == limit:
            return DecisionSupersessionChain(tuple(records), tuple(links), True)
        visited.add(link.source.id)
        current = require_knowledge(
            repo, start.workspace_id, link.source.id, KnowledgeKind.DECISION
        )
        records.append(current)
        links.append(link)


@dataclass(slots=True)
class DecisionOperations:
    _storage: Storage
    _records: KnowledgeRecords

    def create_decision(
        self,
        command: CreateDecision,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.create_knowledge_record(
            {**command, "kind": "decision"}, context, idempotency_key=idempotency_key
        )

    def get_decision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> KnowledgeRecord:
        return self._records.get_typed_knowledge(
            workspace_id,
            decision_id,
            KnowledgeKind.DECISION,
            include_archived,
            include_deleted,
        )

    def list_decisions(
        self, workspace_id: UUID, query: KnowledgeQueryInput | None = None
    ) -> Page[KnowledgeRecord]:
        return self._records.list_typed_knowledge(
            workspace_id, query, KnowledgeKind.DECISION
        )

    def update_decision_draft(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        patch: KnowledgePatch,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.update_typed_knowledge(
            workspace_id,
            decision_id,
            patch,
            expected_version,
            context,
            KnowledgeKind.DECISION,
            reason,
        )

    def accept_decision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._decision_transition(
            workspace_id,
            decision_id,
            expected_version,
            context,
            reason,
            DecisionStatus.ACCEPTED,
        )

    def reject_decision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._decision_transition(
            workspace_id,
            decision_id,
            expected_version,
            context,
            reason,
            DecisionStatus.REJECTED,
        )

    def reopen_decision_proposal(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._decision_transition(
            workspace_id,
            decision_id,
            expected_version,
            context,
            reason,
            DecisionStatus.PROPOSED,
        )

    def _decision_transition(
        self,
        workspace_id: UUID,
        identifier: UUID,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        state: DecisionStatus,
    ) -> KnowledgeRecord:
        scope, record_id = validate(ID, workspace_id), validate(ID, identifier)
        expected, ctx = (
            validate(VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            record = require_knowledge(repo, scope, record_id, KnowledgeKind.DECISION)
            check_version(expected, record.version)
            return transition_decision(repo, record, state, actor, ctx, utc_now())

    def get_decision_status(
        self, workspace_id: UUID, decision_id: UUID
    ) -> DecisionStatus:
        return decision_details(
            self.get_decision(
                workspace_id, decision_id, include_archived=True, include_deleted=True
            )
        ).status

    def get_decision_history(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        query: Pagination | None = None,
    ) -> Page[ActivityEvent]:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            return repo.list_activity(
                scope, page, ResourceRef(ResourceKind.KNOWLEDGE_RECORD, identifier)
            )

    list_decision_history = get_decision_history

    def list_decision_revisions(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        query: Pagination | None = None,
    ) -> Page[DecisionRevision]:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            return repo.list_decision_revisions(scope, identifier, page)

    def get_decision_revision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        content_revision: int,
    ) -> DecisionRevision:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        number = validate(VERSION, content_revision)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            result = repo.get_decision_revision(scope, identifier, number)
            if result is None:
                raise WorkManagerError(
                    ErrorCode.DECISION_SNAPSHOT_NOT_FOUND,
                    "Decision revision is unavailable",
                )
            return result

    def get_accepted_decision_snapshot(
        self,
        workspace_id: UUID,
        decision_id: UUID,
    ) -> AcceptedDecisionSnapshot:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            state = decision_details(
                require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            )
            if (
                state.accepted_by is not None
                and state.accepted_at is not None
                and state.accepted_content_revision is not None
            ):
                revision = repo.get_decision_revision(
                    scope, identifier, state.accepted_content_revision
                )
                if revision is not None:
                    return AcceptedDecisionSnapshot(
                        revision, state.accepted_by, state.accepted_at
                    )
            raise WorkManagerError(
                ErrorCode.DECISION_SNAPSHOT_NOT_FOUND,
                "An accepted decision snapshot is unavailable",
            )

    def correct_decision_record(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        patch: DecisionCorrection,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        expected, ctx = (
            validate(VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        data = validate(_CORRECTION, patch)
        need_decision_reason(ctx)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            record = require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            check_version(expected, record.version)
            if not decision_details(record).status.adopted:
                raise WorkManagerError(
                    ErrorCode.INVALID_DECISION_CORRECTION,
                    "Corrections apply to adopted decisions",
                )
            changed = replace(
                record,
                title=Title(data["title"]) if "title" in data else record.title,
                metadata=data.get("metadata", record.metadata),
            )
            return save_knowledge(
                repo,
                record,
                changed,
                actor,
                ActivityType.DECISION_CORRECTED,
                ctx,
                utc_now(),
                correction=True,
            )

    def supersede_decision(
        self,
        workspace_id: UUID,
        previous_decision_id: UUID,
        replacement_decision_id: UUID,
        expected_previous_version: int,
        expected_replacement_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> SupersessionResult:
        scope = validate(ID, workspace_id)
        previous, replacement = (
            validate(ID, previous_decision_id),
            validate(ID, replacement_decision_id),
        )
        first, second = (
            validate(VERSION, expected_previous_version),
            validate(VERSION, expected_replacement_version),
        )
        ctx = context_reason(caller_context(context), reason)
        explanation = need_decision_reason(ctx)
        if previous == replacement:
            raise WorkManagerError(
                ErrorCode.DECISION_SUPERSESSION_CYCLE,
                "A decision cannot replace itself",
            )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            old = require_knowledge(repo, scope, previous, KnowledgeKind.DECISION)
            new = require_knowledge(repo, scope, replacement, KnowledgeKind.DECISION)
            check_version(first, old.version)
            check_version(second, new.version)
            old_state, new_state = decision_details(old), decision_details(new)
            if new_state.status is DecisionStatus.SUPERSEDED and any(
                item.id == previous for item in decision_chain(repo, new).records
            ):
                raise WorkManagerError(
                    ErrorCode.DECISION_SUPERSESSION_CYCLE,
                    "Replacement would create a cycle",
                )
            if (
                old_state.status is not DecisionStatus.ACCEPTED
                or _successor(repo, scope, previous) is not None
            ):
                raise WorkManagerError(
                    ErrorCode.DECISION_SUPERSESSION_CONFLICT,
                    "Previous decision must be currently accepted",
                )
            if scope_identity(old.scope) != scope_identity(new.scope):
                raise WorkManagerError(
                    ErrorCode.DECISION_SCOPE_MISMATCH,
                    "Replacement requires the same primary scope",
                )
            at = utc_now()
            if new_state.status is DecisionStatus.PROPOSED:
                new = transition_decision(
                    repo, new, DecisionStatus.ACCEPTED, actor, ctx, at
                )
            elif new_state.status is not DecisionStatus.ACCEPTED:
                raise WorkManagerError(
                    ErrorCode.DECISION_SUPERSESSION_CONFLICT,
                    "Replacement must be accepted or an eligible proposal",
                )
            _, relation = create_typed_relationship_record(
                repo,
                scope,
                actor,
                RelationshipKind.SUPERSEDES,
                ResourceRef(ResourceKind.KNOWLEDGE_RECORD, new.id),
                ResourceRef(ResourceKind.KNOWLEDGE_RECORD, old.id),
                {"reason": explanation},
                ctx,
                decision_supersession=True,
            )
            changed = save_knowledge(
                repo,
                old,
                replace(
                    old, details=replace(old_state, status=DecisionStatus.SUPERSEDED)
                ),
                actor,
                ActivityType.DECISION_SUPERSEDED,
                ctx,
                at,
                extra={
                    "replacement_decision_id": {"before": None, "after": str(new.id)},
                    "relationship_id": {"before": None, "after": str(relation.id)},
                },
            )
            return SupersessionResult(changed, new, relation)

    def get_current_decision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        *,
        max_links: int | None = None,
    ) -> KnowledgeRecord | None:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            record = require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            chain = decision_chain(
                repo,
                record,
                limit=validate(VERSION, max_links) if max_links is not None else None,
            )
            if chain.truncated:
                raise WorkManagerError(
                    ErrorCode.TRAVERSAL_LIMIT_EXCEEDED,
                    "Decision resolution exceeds the traversal limit",
                    {"limit": max_links},
                )
            head = chain.records[-1]
            return (
                head
                if decision_details(head).status is DecisionStatus.ACCEPTED
                else None
            )

    def get_decision_supersession_chain(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        query: Pagination | None = None,
    ) -> DecisionSupersessionChain:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            record = require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            chain = decision_chain(repo, record, limit=page.offset + page.limit - 1)
            return DecisionSupersessionChain(
                chain.records[page.offset :],
                chain.relationships[page.offset :],
                chain.truncated or page.offset > 0,
            )

    def get_decision_predecessors(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        query: Pagination | None = None,
    ) -> Page[Relationship]:
        return self._decision_links(
            workspace_id, decision_id, query, RelationshipDirection.OUTGOING
        )

    def get_decision_successors(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        query: Pagination | None = None,
    ) -> Page[Relationship]:
        return self._decision_links(
            workspace_id, decision_id, query, RelationshipDirection.INCOMING
        )

    def _decision_links(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        query: Pagination | None,
        direction: RelationshipDirection,
    ) -> Page[Relationship]:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            return repo.list_relationships(
                scope,
                _decision_link_query(identifier, direction, page.limit, page.offset),
            )

    def create_adr(
        self,
        command: CreateDecision,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> KnowledgeRecord:
        data = validate(_CREATE_DECISION, command)
        provided = data.get("details", {})
        if provided.get("decision_type", "architecture") != "architecture":
            raise WorkManagerError(
                ErrorCode.INVALID_KNOWLEDGE_DETAILS,
                "ADRs require the architecture decision type",
            )
        return self.create_decision(
            {**data, "details": {**provided, "decision_type": "architecture"}},
            context,
            idempotency_key=idempotency_key,
        )

    def get_adr(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> KnowledgeRecord:
        value = self.get_decision(
            workspace_id,
            decision_id,
            include_archived=include_archived,
            include_deleted=include_deleted,
        )
        if decision_details(value).decision_type is not DecisionType.ARCHITECTURE:
            raise WorkManagerError(
                ErrorCode.KNOWLEDGE_RECORD_NOT_FOUND,
                "Architectural decision was not found",
            )
        return value

    def list_adrs(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        if (
            query is not None
            and query.get("decision_type", "architecture") != "architecture"
        ):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "ADR queries require the architecture decision type",
            )
        return self.list_decisions(
            workspace_id, {**(query or {}), "decision_type": "architecture"}
        )

    def render_adr_markdown(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        *,
        include_archived: bool = True,
        related_work_page: Pagination | None = None,
    ) -> str:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        page = page_query(related_work_page)
        archived = validate(FLAG, include_archived)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            record = require_knowledge(repo, scope, identifier, KnowledgeKind.DECISION)
            state = decision_details(record)
            if (
                state.decision_type is not DecisionType.ARCHITECTURE
                or record.deleted_at is not None
                or (record.archived_at is not None and not archived)
            ):
                raise WorkManagerError(
                    ErrorCode.KNOWLEDGE_RECORD_NOT_FOUND,
                    "Architectural decision was not found",
                )
            related = repo.list_relationships(
                scope,
                RelationshipQuery(
                    knowledge_record_id=identifier,
                    target_kind=ResourceKind.WORK_ITEM,
                    limit=page.limit,
                    offset=page.offset,
                ),
            )
            work_ids = dict.fromkeys(relation.target.id for relation in related.items)
            if (
                record.scope.kind is ScopeKind.WORK_ITEM
                and record.scope.resource_id is not None
            ):
                work_ids.setdefault(record.scope.resource_id)
            titles = [
                value.title.value
                for work_id in work_ids
                if (value := repo.get_work_item(scope, work_id)) is not None
            ]
        parts = [
            f"# ADR — {record.title.value}",
            f"## Status\n\n{state.status.value.capitalize()}",
        ]
        for heading, value in (
            *decision_markdown_sections(knowledge_content(record)),
            ("Related work", "\n".join(f"- {title}" for title in titles)),
            ("Documentation", record.content),
        ):
            if value.strip():
                parts.append(f"## {heading}\n\n{value}")
        return "\n\n".join(parts) + "\n"
