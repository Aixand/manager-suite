from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.queries import page_query
from work_manager.application.common import (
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
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.organization.rules import require_active
from work_manager.application.outcomes.baseline import (
    baseline_criterion,
    check_definition,
    require_baseline,
)
from work_manager.application.outcomes.definitions import (
    ID,
    OPTIONAL_ID,
    OPTIONAL_VERSION,
    VERSION,
)
from work_manager.application.outcomes.queries import EvidenceQuery
from work_manager.application.outcomes.validation import (
    EvidenceQueryInput,
    EvidenceReassociation,
    RegisterEvidence,
    WorkResultInput,
)
from work_manager.application.ports import (
    CreationResult,
    DefinitionMutationStore,
    OrganizationStore,
    OutcomeStore,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import Page
from work_manager.application.reference_validation import checked_references
from work_manager.application.validation import (
    CallerContext,
    Pagination,
    to_references,
    validate,
)
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import (
    DiagnosticKind,
    Evidence,
    EvidenceApplicability,
    EvidenceAssociation,
    EvidenceClaim,
    EvidenceKind,
    EvidenceState,
    OutcomeDiagnostic,
    WorkDefinitionBaseline,
    WorkResult,
)
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)
from work_manager.core.work import WorkItem

RESULT_INPUT = TypeAdapter(WorkResultInput)
EVIDENCE_INPUT = TypeAdapter(RegisterEvidence)
_EVIDENCE_QUERY = TypeAdapter(EvidenceQueryInput)
_REASSOCIATE = TypeAdapter(EvidenceReassociation)


def required_reason(
    ctx: CallerContext, code: ErrorCode = ErrorCode.VALIDATION_ERROR
) -> str:
    reason = ctx.get("reason", "")
    if not reason.strip():
        raise WorkManagerError(code, "This operation requires a reason")
    return reason


def unique_ids(values: list[UUID]) -> tuple[UUID, ...]:
    return tuple(sorted(set(values)))


def require_result(repo: OutcomeStore, scope: UUID, identifier: UUID) -> WorkResult:
    result = repo.get_work_result(scope, identifier)
    if result is None:
        raise WorkManagerError(
            ErrorCode.WORK_RESULT_NOT_FOUND, "Work result was not found"
        )
    return result


def bind_work_result(
    repo: OutcomeStore,
    baseline: WorkDefinitionBaseline,
    identifier: UUID | None,
    *,
    active: bool,
) -> WorkResult | None:
    if identifier is None:
        return None
    result = require_result(repo, baseline.workspace_id, identifier)
    if (
        result.work_item_id != baseline.work_item_id
        or result.definition_revision != baseline.definition_revision
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_WORK_RESULT,
            "Work result belongs to a different definition baseline",
        )
    if active and repo.work_result_superseded(baseline.workspace_id, identifier):
        raise WorkManagerError(
            ErrorCode.WORK_RESULT_SUPERSEDED, "This work result has been superseded"
        )
    return result


def require_evidence(repo: OutcomeStore, scope: UUID, identifier: UUID) -> Evidence:
    evidence = repo.get_evidence(scope, identifier)
    if evidence is None:
        raise WorkManagerError(ErrorCode.EVIDENCE_NOT_FOUND, "Evidence was not found")
    return evidence


def evidence_availability(evidence: Evidence) -> DiagnosticKind | None:
    if evidence.status is EvidenceState.WITHDRAWN:
        return DiagnosticKind.EVIDENCE_WITHDRAWN
    if evidence.status is EvidenceState.INVALIDATED:
        return DiagnosticKind.EVIDENCE_INVALIDATED
    return None


def evidence_applicability(
    repo: OutcomeStore,
    evidence: Evidence,
    baseline: WorkDefinitionBaseline,
    *,
    criterion_id: UUID | None = None,
    work_result_id: UUID | None = None,
    association_id: UUID | None = None,
) -> EvidenceApplicability:
    association = (
        repo.evidence_association(
            evidence.workspace_id,
            evidence.id,
            baseline.definition_revision,
        )
        if (
            evidence.work_item_id == baseline.work_item_id
            and evidence.workspace_id == baseline.workspace_id
        )
        else None
    )
    diagnostics: list[OutcomeDiagnostic] = []
    state = evidence_availability(evidence)
    if state is not None:
        diagnostics.append(
            OutcomeDiagnostic(state, criterion_id=criterion_id, evidence_id=evidence.id)
        )
    if (
        association is None
        or (association_id is not None and association.id != association_id)
        or (criterion_id is not None and criterion_id not in association.criterion_ids)
        or (
            work_result_id is not None
            and association.work_result_id not in (None, work_result_id)
        )
    ):
        diagnostics.append(
            OutcomeDiagnostic(
                DiagnosticKind.EVIDENCE_APPLICABILITY_CHANGED,
                criterion_id=criterion_id,
                evidence_id=evidence.id,
                work_result_id=work_result_id,
            )
        )
    if (
        association is not None
        and association.work_result_id is not None
        and repo.work_result_superseded(
            evidence.workspace_id, association.work_result_id
        )
    ):
        diagnostics.append(
            OutcomeDiagnostic(
                DiagnosticKind.WORK_RESULT_SUPERSEDED,
                criterion_id=criterion_id,
                evidence_id=evidence.id,
                work_result_id=association.work_result_id,
            )
        )
    return EvidenceApplicability(evidence, association, tuple(diagnostics))


def evidence_query(query: EvidenceQueryInput | None) -> EvidenceQuery:
    data = validate(_EVIDENCE_QUERY, {} if query is None else query)
    after, before = data.get("observed_from"), data.get("observed_to")
    if after is not None and before is not None and after > before:
        raise WorkManagerError(
            ErrorCode.INVALID_TIME_WINDOW, "Invalid observation timestamp range"
        )
    return EvidenceQuery(
        work_item_id=data.get("work_item_id"),
        definition_revision=data.get("definition_revision"),
        criterion_id=data.get("criterion_id"),
        kind=EvidenceKind(data["kind"]) if "kind" in data else None,
        status=EvidenceState(data["status"]) if "status" in data else None,
        observed_from=after,
        observed_to=before,
        recorded_by=data.get("recorded_by"),
        limit=data.get("limit", 50),
        offset=data.get("offset", 0),
    )


def result_fingerprint(value: WorkResult) -> JsonObject:
    data = outcome_document(value)
    for name in ("id", "workspace_id", "reported_by", "reported_at", "sequence"):
        del data[name]
    return data


def evidence_fingerprint(value: Evidence) -> JsonObject:
    data = outcome_document(value)
    for name in ("id", "workspace_id", "recorded_by", "recorded_at"):
        del data[name]
    return data


def draft_work_result(
    scope: UUID,
    actor: UUID,
    command: WorkResultInput,
    ctx: CallerContext,
    previous: UUID | None = None,
) -> WorkResult:
    return WorkResult(
        id=new_id(),
        workspace_id=scope,
        work_item_id=command["work_item_id"],
        definition_revision=command["definition_revision"],
        summary=command["summary"],
        details=command.get("details", ""),
        limitations=tuple(command.get("limitations", [])),
        references=checked_references(to_references(command.get("references", []))),
        reported_by=actor,
        reported_at=utc_now(),
        sequence=0,
        supersedes_id=previous,
        supersession_reason=ctx.get("reason") if previous is not None else None,
    )


def insert_work_result(
    repo: DefinitionMutationStore,
    value: WorkResult,
    ctx: CallerContext,
) -> WorkResult:
    scope, actor = value.workspace_id, value.reported_by
    work = require_work_item(repo, scope, value.work_item_id)
    require_active(repo, ResourceKind.WORK_ITEM, work)
    require_baseline(repo, work, value.definition_revision)
    prior: WorkResult | None = None
    if value.supersedes_id is not None:
        prior = require_result(repo, scope, value.supersedes_id)
        if prior.work_item_id != value.work_item_id:
            raise WorkManagerError(
                ErrorCode.INVALID_WORK_RESULT, "Replacement requires the same work item"
            )
        if repo.work_result_superseded(scope, prior.id):
            raise WorkManagerError(
                ErrorCode.WORK_RESULT_SUPERSEDED,
                "Work result already has a replacement",
            )
        required_reason(ctx)
    created = replace(value, sequence=repo.result_sequence(scope, work.id) + 1)
    repo.add_work_result(created)
    record_activity(
        repo,
        scope,
        actor,
        ResourceRef(ResourceKind.WORK_RESULT, created.id),
        ActivityType.WORK_RESULT_RECORDED
        if prior is None
        else ActivityType.WORK_RESULT_SUPERSEDED,
        {},
        outcome_document(created),
        ctx,
        occurred_at=created.reported_at,
        extra_changes={
            "original_result": {"before": outcome_document(prior), "after": None}
        }
        if prior is not None
        else None,
    )
    return created


def draft_evidence(scope: UUID, actor: UUID, command: RegisterEvidence) -> Evidence:
    value = Evidence(
        id=new_id(),
        workspace_id=scope,
        work_item_id=command["work_item_id"],
        definition_revision=command["definition_revision"],
        kind=EvidenceKind(command["kind"]),
        title=command["title"],
        summary=command.get("summary", ""),
        content=command.get("content", ""),
        claim=EvidenceClaim(command["claim"]) if "claim" in command else None,
        observed_at=command.get("observed_at"),
        source_actor_id=command.get("source_actor_id"),
        work_result_id=command.get("work_result_id"),
        references=checked_references(to_references(command.get("references", []))),
        criterion_ids=unique_ids(command.get("criterion_ids", [])),
        supporting_evidence_ids=unique_ids(command.get("supporting_evidence_ids", [])),
        supporting_result_ids=unique_ids(command.get("supporting_result_ids", [])),
        replaces_evidence_id=command.get("replaces_evidence_id"),
        metadata=command.get("metadata", {}),
        recorded_at=utc_now(),
        recorded_by=actor,
    )
    if not (value.references or value.content.strip() or value.summary.strip()):
        raise WorkManagerError(
            ErrorCode.INVALID_EVIDENCE_REFERENCE,
            "Provide evidence content, a summary, or an external reference",
        )
    return value


def _descendant_reference(repo: OrganizationStore, work: WorkItem, child: UUID) -> None:
    if not repo.is_ancestor(ResourceKind.WORK_ITEM, work.workspace_id, work.id, child):
        raise WorkManagerError(
            ErrorCode.INVALID_EVIDENCE_REFERENCE,
            "Supporting work must be a descendant of the evidence target",
        )


def association(
    repo: OutcomeStore,
    baseline: WorkDefinitionBaseline,
    evidence_id: UUID,
    criterion_ids: tuple[UUID, ...],
    result_id: UUID | None,
    actor: UUID,
    at: datetime,
    reason: str | None,
    *,
    active_result: bool,
) -> EvidenceAssociation:
    for identifier in criterion_ids:
        baseline_criterion(baseline, identifier)
    bind_work_result(repo, baseline, result_id, active=active_result)
    return EvidenceAssociation(
        new_id(),
        baseline.workspace_id,
        baseline.work_item_id,
        baseline.definition_revision,
        evidence_id,
        result_id,
        criterion_ids,
        at,
        actor,
        reason,
    )


def insert_evidence(
    repo: WorkRepository, value: Evidence, ctx: CallerContext
) -> Evidence:
    work = require_work_item(repo, value.workspace_id, value.work_item_id)
    require_active(repo, ResourceKind.WORK_ITEM, work)
    baseline = require_baseline(repo, work, value.definition_revision)
    scope = work.workspace_id
    if value.source_actor_id is not None:
        source = repo.get_actor(value.source_actor_id)
        if source is None or source.workspace_id != scope:
            raise WorkManagerError(
                ErrorCode.INVALID_EVIDENCE_REFERENCE,
                "Evidence source actor is outside this workspace",
            )
    if value.replaces_evidence_id is not None:
        prior = require_evidence(repo, scope, value.replaces_evidence_id)
        if prior.work_item_id != work.id:
            raise WorkManagerError(
                ErrorCode.INVALID_EVIDENCE_REFERENCE,
                "Replacement evidence must refer to the same work item",
            )
    for identifier in value.supporting_evidence_ids:
        _descendant_reference(
            repo, work, require_evidence(repo, scope, identifier).work_item_id
        )
    for identifier in value.supporting_result_ids:
        _descendant_reference(
            repo, work, require_result(repo, scope, identifier).work_item_id
        )
    link = association(
        repo,
        baseline,
        value.id,
        value.criterion_ids,
        value.work_result_id,
        value.recorded_by,
        value.recorded_at,
        None,
        active_result=False,
    )
    repo.add_evidence(value)
    repo.add_evidence_association(link)
    record_activity(
        repo,
        scope,
        value.recorded_by,
        ResourceRef(ResourceKind.EVIDENCE, value.id),
        ActivityType.EVIDENCE_REGISTERED,
        {},
        outcome_document(value),
        ctx,
        extra_changes={
            "applicability": {"before": None, "after": outcome_document(link)}
        },
        occurred_at=value.recorded_at,
    )
    return value


@dataclass(slots=True)
class OutcomeRecords:
    _storage: Storage

    def record_work_result(
        self,
        command: WorkResultInput,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
        expected_work_item_version: int | None = None,
    ) -> WorkResult:
        """Record a result, optionally requiring the current item and definition."""
        return self._write_work_result(
            command,
            caller_context(context),
            idempotency_key,
            None,
            expected_work_item_version,
        )

    def supersede_work_result(
        self,
        workspace_id: UUID,
        result_id: UUID,
        command: WorkResultInput,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
        idempotency_key: str | None = None,
    ) -> WorkResult:
        scope, identifier = validate(ID, workspace_id), validate(ID, result_id)
        ctx = context_reason(caller_context(context), reason)
        required_reason(ctx)
        data = validate(RESULT_INPUT, command)
        if data.get("workspace_id") not in (None, scope):
            raise WorkManagerError(
                ErrorCode.INVALID_WORK_RESULT, "Replacement scopes disagree"
            )
        return self._write_work_result(
            {**data, "workspace_id": scope}, ctx, idempotency_key, identifier
        )

    def _write_work_result(
        self,
        command: WorkResultInput,
        ctx: CallerContext,
        key_input: str | None,
        previous: UUID | None,
        expected_work_item_version: int | None = None,
    ) -> WorkResult:
        data = validate(RESULT_INPUT, command)
        expected = validate(OPTIONAL_VERSION, expected_work_item_version)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            draft = draft_work_result(scope, actor, data, ctx, previous)
            operation = (
                "outcome.work_result"
                if previous is None
                else "outcome.result_replacement"
            )
            key = creation_key(operation, str(scope), str(actor), key_input)
            fingerprint = creation_fingerprint(result_fingerprint(draft))
            prior = previous_creation(repo, key, fingerprint)
            if prior is not None:
                return require_result(repo, scope, prior)
            require_writable_workspace(workspace)
            if expected is not None:
                work = require_work_item(repo, scope, draft.work_item_id)
                check_version(expected, work.version)
                check_definition(work, draft.definition_revision)
            created = insert_work_result(repo, draft, ctx)
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, created.id))
            return created

    def get_work_result(self, workspace_id: UUID, result_id: UUID) -> WorkResult:
        scope, identifier = validate(ID, workspace_id), validate(ID, result_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_result(repo, scope, identifier)

    def list_work_results(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
        *,
        definition_revision: int | None = None,
    ) -> Page[WorkResult]:
        scope, item = validate(ID, workspace_id), validate(ID, work_item_id)
        revision = validate(OPTIONAL_VERSION, definition_revision)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            work = require_work_item(repo, scope, item)
            if revision is not None:
                require_baseline(repo, work, revision)
            return repo.list_work_results(scope, item, revision, page)

    def get_latest_work_result(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        definition_revision: int | None = None,
    ) -> WorkResult | None:
        scope, item = validate(ID, workspace_id), validate(ID, work_item_id)
        revision = validate(OPTIONAL_VERSION, definition_revision)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            work = require_work_item(repo, scope, item)
            return latest_work_result(repo, work, revision or work.definition_revision)

    def register_evidence(
        self,
        command: RegisterEvidence,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> Evidence:
        data, ctx = validate(EVIDENCE_INPUT, command), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            draft = draft_evidence(scope, actor, data)
            key = creation_key(
                "outcome.evidence", str(scope), str(actor), idempotency_key
            )
            fingerprint = creation_fingerprint(evidence_fingerprint(draft))
            prior = previous_creation(repo, key, fingerprint)
            if prior is not None:
                return require_evidence(repo, scope, prior)
            require_writable_workspace(workspace)
            record = insert_evidence(repo, draft, ctx)
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, record.id))
            return record

    def get_evidence(self, workspace_id: UUID, evidence_id: UUID) -> Evidence:
        scope, identifier = validate(ID, workspace_id), validate(ID, evidence_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_evidence(repo, scope, identifier)

    def list_evidence(
        self, workspace_id: UUID, query: EvidenceQueryInput | None = None
    ) -> Page[Evidence]:
        scope = validate(ID, workspace_id)
        page = evidence_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_evidence(scope, page)

    def list_work_evidence(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: EvidenceQueryInput | None = None,
    ) -> Page[Evidence]:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        page = evidence_query(query)
        if page.work_item_id not in (None, identifier):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Evidence query refers to different work"
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.list_evidence(scope, replace(page, work_item_id=identifier))

    def list_criterion_evidence(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
        query: EvidenceQueryInput | None = None,
    ) -> Page[Evidence]:
        from work_manager.application.outcomes.definitions import require_criterion

        scope, identifier = validate(ID, workspace_id), validate(ID, criterion_id)
        page = evidence_query(query)
        if page.criterion_id not in (None, identifier):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Evidence query refers to a different criterion",
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_criterion(repo, scope, identifier, include_removed=True)
            return repo.list_evidence(scope, replace(page, criterion_id=identifier))

    def get_evidence_applicability(
        self,
        workspace_id: UUID,
        evidence_id: UUID,
        *,
        work_item_id: UUID | None = None,
        definition_revision: int | None = None,
        criterion_id: UUID | None = None,
        work_result_id: UUID | None = None,
    ) -> EvidenceApplicability:
        scope, identifier = validate(ID, workspace_id), validate(ID, evidence_id)
        work_id, revision = (
            validate(OPTIONAL_ID, work_item_id),
            validate(OPTIONAL_VERSION, definition_revision),
        )
        criterion, result = (
            validate(OPTIONAL_ID, criterion_id),
            validate(OPTIONAL_ID, work_result_id),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            evidence = require_evidence(repo, scope, identifier)
            item = require_work_item(repo, scope, work_id or evidence.work_item_id)
            baseline = require_baseline(
                repo, item, revision or item.definition_revision
            )
            if criterion is not None:
                baseline_criterion(baseline, criterion)
            bind_work_result(repo, baseline, result, active=False)
            return evidence_applicability(
                repo, evidence, baseline, criterion_id=criterion, work_result_id=result
            )

    def list_applicable_evidence(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: EvidenceQueryInput | None = None,
    ) -> Page[EvidenceApplicability]:
        scope, item_id = validate(ID, workspace_id), validate(ID, work_item_id)
        page = evidence_query(query)
        if page.work_item_id not in (None, item_id):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Evidence query refers to different work"
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, item_id)
            baseline = require_baseline(
                repo, item, page.definition_revision or item.definition_revision
            )
            return applicable_evidence_page(repo, baseline, page)

    def list_historical_evidence(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: EvidenceQueryInput | None = None,
    ) -> Page[Evidence]:
        scope, item_id = validate(ID, workspace_id), validate(ID, work_item_id)
        page = evidence_query(query)
        if page.work_item_id not in (None, item_id):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Evidence query refers to different work"
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, item_id)
            if page.definition_revision is not None:
                require_baseline(repo, item, page.definition_revision)
            return repo.list_evidence_for_baseline(
                scope,
                item.id,
                item.definition_revision,
                page,
                historical=True,
            )

    def reassociate_evidence(
        self,
        workspace_id: UUID,
        evidence_id: UUID,
        command: EvidenceReassociation,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> EvidenceAssociation:
        scope, identifier = validate(ID, workspace_id), validate(ID, evidence_id)
        data, version = (
            validate(_REASSOCIATE, command),
            validate(VERSION, expected_version),
        )
        ctx = context_reason(caller_context(context), data.get("reason"))
        reason = required_reason(ctx)
        criteria = unique_ids(data.get("criterion_ids", []))
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            evidence = require_evidence(repo, scope, identifier)
            check_version(version, evidence.version)
            if evidence.status is not EvidenceState.ACTIVE:
                raise WorkManagerError(
                    ErrorCode.EVIDENCE_NOT_APPLICABLE,
                    "Only active evidence can be reassociated",
                )
            item = require_work_item(repo, scope, evidence.work_item_id)
            require_active(repo, ResourceKind.WORK_ITEM, item)
            baseline = require_baseline(repo, item, data["definition_revision"])
            prior = repo.evidence_association(
                scope, identifier, baseline.definition_revision
            )
            if prior is not None:
                if prior.criterion_ids == criteria and prior.work_result_id == data.get(
                    "work_result_id"
                ):
                    return prior
                raise WorkManagerError(
                    ErrorCode.HISTORICAL_RECORD_IMMUTABLE,
                    "This evidence already has an immutable assertion "
                    "for that baseline",
                )
            link = association(
                repo,
                baseline,
                identifier,
                criteria,
                data.get("work_result_id"),
                actor,
                utc_now(),
                reason,
                active_result=True,
            )
            repo.add_evidence_association(link)
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.EVIDENCE, identifier),
                ActivityType.EVIDENCE_REASSOCIATED,
                {},
                outcome_document(link),
                ctx,
                occurred_at=link.associated_at,
            )
            return link

    def withdraw_evidence(
        self,
        workspace_id: UUID,
        evidence_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Evidence:
        return self._change_evidence_state(
            workspace_id,
            evidence_id,
            expected_version,
            context_reason(caller_context(context), reason),
            EvidenceState.WITHDRAWN,
        )

    def invalidate_evidence(
        self,
        workspace_id: UUID,
        evidence_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Evidence:
        return self._change_evidence_state(
            workspace_id,
            evidence_id,
            expected_version,
            context_reason(caller_context(context), reason),
            EvidenceState.INVALIDATED,
        )

    def _change_evidence_state(
        self,
        workspace_id: UUID,
        evidence_id: UUID,
        expected_version: int,
        ctx: CallerContext,
        state: EvidenceState,
    ) -> Evidence:
        scope, identifier = validate(ID, workspace_id), validate(ID, evidence_id)
        version, reason = validate(VERSION, expected_version), required_reason(ctx)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            record = require_evidence(repo, scope, identifier)
            check_version(version, record.version)
            if record.status is state:
                return record
            if record.status is EvidenceState.INVALIDATED:
                raise WorkManagerError(
                    ErrorCode.EVIDENCE_INVALIDATED,
                    "Invalidated evidence remains historical",
                )
            at = utc_now()
            value = replace(
                record,
                status=state,
                version=version + 1,
                state_changed_at=at,
                state_changed_by=actor,
                state_reason=reason,
            )
            if not repo.save_evidence_state(value, version):
                raise write_conflict(version)
            event = (
                ActivityType.EVIDENCE_WITHDRAWN
                if state is EvidenceState.WITHDRAWN
                else ActivityType.EVIDENCE_INVALIDATED
            )
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.EVIDENCE, identifier),
                event,
                outcome_document(record),
                outcome_document(value),
                ctx,
                occurred_at=at,
            )
            return value


def latest_work_result(
    repo: OutcomeStore, item: WorkItem, revision: int
) -> WorkResult | None:
    from work_manager.application.queries import PageQuery

    require_baseline(repo, item, revision)
    page = repo.list_work_results(
        item.workspace_id, item.id, revision, PageQuery(limit=1), current=True
    )
    return page.items[0] if page.items else None


def applicable_evidence_page(
    repo: OutcomeStore,
    baseline: WorkDefinitionBaseline,
    query: EvidenceQuery,
) -> Page[EvidenceApplicability]:
    if query.criterion_id is not None:
        baseline_criterion(baseline, query.criterion_id)
    values = repo.list_evidence_for_baseline(
        baseline.workspace_id,
        baseline.work_item_id,
        baseline.definition_revision,
        replace(query, current_availability=True),
    )
    return Page(
        [
            evidence_applicability(
                repo, value, baseline, criterion_id=query.criterion_id
            )
            for value in values.items
        ],
        values.total,
        values.limit,
        values.offset,
    )
