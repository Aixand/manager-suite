from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.knowledge.decisions import decision_chain
from work_manager.application.knowledge.queries import KnowledgeQuery
from work_manager.application.knowledge.records import ID
from work_manager.application.knowledge.references import reference_page
from work_manager.application.knowledge.results import (
    ApplicabilityOptions,
    ApplicableKnowledge,
    KnowledgeContext,
    KnowledgeSummary,
    WorkKnowledgeContext,
)
from work_manager.application.knowledge.rules import (
    knowledge_query,
    require_knowledge,
    require_visible,
)
from work_manager.application.knowledge.validation import (
    ApplicabilityQueryInput,
    KnowledgeContextQueryInput,
    KnowledgeQueryInput,
)
from work_manager.application.organization.navigation import historical_view
from work_manager.application.organization.rules import visible_work_item
from work_manager.application.ports import Storage
from work_manager.application.queries import (
    HierarchyPage,
    Page,
    PageQuery,
    RelationshipQuery,
    Visibility,
)
from work_manager.application.validation import validate
from work_manager.core.knowledge import (
    DecisionDetails,
    DecisionStatus,
    KnowledgeKind,
    KnowledgeRecord,
    ScopeKind,
)
from work_manager.core.shared import ResourceKind, ResourceRef

_APPLICABILITY = TypeAdapter(ApplicabilityQueryInput)
_CONTEXT = TypeAdapter(KnowledgeContextQueryInput)
_OPTION_KEYS = frozenset(
    {
        "include_ancestors",
        "include_nested_collections",
        "match_external_references",
        "include_historical",
        "include_archived_work",
        "include_deleted_work",
    }
)


def applicability_query(
    terms: ApplicabilityQueryInput | None,
    *,
    kind: KnowledgeKind | None = None,
    accepted_only: bool = False,
) -> tuple[KnowledgeQuery, ApplicabilityOptions, HierarchyPage]:
    data = validate(_APPLICABILITY, {} if terms is None else terms)
    filters = {name: value for name, value in data.items() if name not in _OPTION_KEYS}
    page = knowledge_query(filters)
    if kind is not None and page.kind not in {None, kind}:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "The query specifies another knowledge kind"
        )
    page = replace(page, kind=kind or page.kind, include_governing_archived=True)
    historical = data.get("include_historical", False)
    if historical and "archive_state" not in data:
        page = replace(page, archive_state=Visibility.ANY)
    if accepted_only:
        if page.decision_status not in {None, DecisionStatus.ACCEPTED}:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Current decisions require accepted status"
            )
        page = replace(page, decision_status=DecisionStatus.ACCEPTED)
    if page.decision_status in {DecisionStatus.REJECTED, DecisionStatus.SUPERSEDED}:
        if "archive_state" not in data:
            page = replace(page, archive_state=Visibility.ANY)
    options = ApplicabilityOptions(
        include_ancestors=data.get("include_ancestors", True),
        include_nested_collections=data.get("include_nested_collections", False),
        match_external_references=data.get("match_external_references", False),
        exclude_historical_decisions=not historical and page.decision_status is None,
    )
    return (
        page,
        options,
        historical_view(
            data.get("include_archived_work", False),
            data.get("include_deleted_work", False),
        ),
    )


def _context_options(
    query: KnowledgeContextQueryInput | None,
) -> tuple[KnowledgeContextQueryInput, HierarchyPage, PageQuery]:
    data = validate(_CONTEXT, {} if query is None else query)
    active = historical_view(
        data.get("include_archived", False), data.get("include_deleted", False)
    )
    return (
        data,
        active,
        PageQuery(limit=data.get("limit", 20), offset=data.get("offset", 0)),
    )


@dataclass(slots=True)
class KnowledgeContexts:
    _storage: Storage

    def list_applicable_knowledge(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> Page[ApplicableKnowledge]:
        return self._applicable(workspace_id, work_item_id, query)

    def list_applicable_decisions(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> Page[ApplicableKnowledge]:
        return self._applicable(
            workspace_id, work_item_id, query, kind=KnowledgeKind.DECISION
        )

    def list_current_decisions(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> Page[ApplicableKnowledge]:
        return self._applicable(
            workspace_id,
            work_item_id,
            query,
            kind=KnowledgeKind.DECISION,
            accepted_only=True,
        )

    def get_knowledge_applicability(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        record_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> ApplicableKnowledge | None:
        identifier = validate(ID, record_id)
        found = self._applicable(
            workspace_id,
            work_item_id,
            {**(query or {}), "offset": 0, "limit": 1},
            record_id=identifier,
        )
        return found.items[0] if found.items else None

    def _applicable(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None,
        *,
        kind: KnowledgeKind | None = None,
        accepted_only: bool = False,
        record_id: UUID | None = None,
    ) -> Page[ApplicableKnowledge]:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        page, options, visibility = applicability_query(
            query, kind=kind, accepted_only=accepted_only
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, identifier, visibility)
            return repo.applicable_knowledge(
                scope, item, page, options, record_id=record_id
            )

    def _list_knowledge_for_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None,
        kind: KnowledgeKind,
    ) -> Page[KnowledgeRecord]:
        result = self._applicable(workspace_id, work_item_id, query, kind=kind)
        return Page(
            [value.record for value in result.items],
            result.total,
            result.limit,
            result.offset,
        )

    def list_work_findings(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._list_knowledge_for_work(
            workspace_id, work_item_id, query, KnowledgeKind.FINDING
        )

    def list_work_documents(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._list_knowledge_for_work(
            workspace_id, work_item_id, query, KnowledgeKind.DOCUMENT
        )

    def list_work_assumptions(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._list_knowledge_for_work(
            workspace_id, work_item_id, query, KnowledgeKind.ASSUMPTION
        )

    def list_work_risks(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._list_knowledge_for_work(
            workspace_id, work_item_id, query, KnowledgeKind.RISK
        )

    def get_knowledge_context(
        self,
        workspace_id: UUID,
        record_id: UUID,
        query: KnowledgeContextQueryInput | None = None,
    ) -> KnowledgeContext:
        return self._knowledge_context(workspace_id, record_id, query)

    def get_risk_context(
        self,
        workspace_id: UUID,
        record_id: UUID,
        query: KnowledgeContextQueryInput | None = None,
    ) -> KnowledgeContext:
        return self._knowledge_context(
            workspace_id, record_id, query, kind=KnowledgeKind.RISK
        )

    def _knowledge_context(
        self,
        workspace_id: UUID,
        record_id: UUID,
        query: KnowledgeContextQueryInput | None,
        *,
        kind: KnowledgeKind | None = None,
    ) -> KnowledgeContext:
        scope, identifier = validate(ID, workspace_id), validate(ID, record_id)
        data, view, page = _context_options(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            record = require_visible(
                require_knowledge(repo, scope, identifier, kind),
                include_archived=data.get("include_archived", False),
                include_deleted=data.get("include_deleted", False),
            )
            related = RelationshipQuery(
                knowledge_record_id=identifier,
                limit=page.limit,
                offset=page.offset,
            )
            source_id = record.provenance.source_work_item_id
            scoped_id = (
                record.scope.resource_id
                if record.scope.kind is ScopeKind.WORK_ITEM
                else None
            )
            current: KnowledgeRecord | None = None
            if (
                isinstance(record.details, DecisionDetails)
                and record.details.status.adopted
            ):
                current = decision_chain(repo, record).records[-1]
            return KnowledgeContext(
                record=record,
                relationships=repo.list_relationships(scope, related),
                related_work=repo.knowledge_related_work(scope, related, view),
                scoped_work=repo.get_work_item(scope, scoped_id)
                if scoped_id is not None
                else None,
                source_work=repo.get_work_item(scope, source_id)
                if source_id is not None
                else None,
                current_decision=current,
                references=reference_page(record.references, page),
                recent_activity=repo.list_activity(
                    scope, page, ResourceRef(ResourceKind.KNOWLEDGE_RECORD, identifier)
                ),
            )

    def get_work_knowledge_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: KnowledgeContextQueryInput | None = None,
    ) -> WorkKnowledgeContext:
        return self._work_knowledge_context(
            workspace_id, work_item_id, query, project=False
        )

    def get_project_knowledge_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: KnowledgeContextQueryInput | None = None,
    ) -> WorkKnowledgeContext:
        return self._work_knowledge_context(
            workspace_id, work_item_id, query, project=True
        )

    def _work_knowledge_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: KnowledgeContextQueryInput | None,
        *,
        project: bool,
    ) -> WorkKnowledgeContext:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        data, visibility, page = _context_options(query)
        base = KnowledgeQuery(
            archive_state=visibility.archive_state,
            deletion_state=visibility.deletion_state,
            include_governing_archived=True,
            limit=page.limit,
            offset=page.offset,
        )
        options = ApplicabilityOptions(
            include_descendants=project,
            include_nested_collections=data.get("include_nested_collections", False),
            match_external_references=data.get("match_external_references", False),
            exclude_historical_decisions=True,
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            work = visible_work_item(repo, scope, identifier, visibility)

            def by_kind(kind: KnowledgeKind) -> Page[ApplicableKnowledge]:
                return repo.applicable_knowledge(
                    scope, work, replace(base, kind=kind), options
                )

            return WorkKnowledgeContext(
                work_item=work,
                directly_associated_records=repo.applicable_knowledge(
                    scope, work, base, replace(options, only_direct=True)
                ),
                applicable_decisions=repo.applicable_knowledge(
                    scope,
                    work,
                    replace(
                        base,
                        kind=KnowledgeKind.DECISION,
                        decision_status=DecisionStatus.ACCEPTED,
                    ),
                    options,
                ),
                findings=by_kind(KnowledgeKind.FINDING),
                documents=by_kind(KnowledgeKind.DOCUMENT),
                assumptions=by_kind(KnowledgeKind.ASSUMPTION),
                risks=by_kind(KnowledgeKind.RISK),
                notes=by_kind(KnowledgeKind.NOTE),
                references=reference_page(work.references, page),
                historical_decisions=repo.applicable_knowledge(
                    scope,
                    work,
                    replace(
                        base, kind=KnowledgeKind.DECISION, archive_state=Visibility.ANY
                    ),
                    replace(
                        options,
                        historical_decisions_only=True,
                        exclude_historical_decisions=False,
                    ),
                ),
            )

    def get_knowledge_summary(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None = None,
    ) -> KnowledgeSummary:
        scope = validate(ID, workspace_id)
        options = knowledge_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.knowledge_summary(scope, options)
