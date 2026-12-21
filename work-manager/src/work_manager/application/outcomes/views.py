from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from typing import TypeVar, cast
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.queries import page_query
from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.queries import work_query
from work_manager.application.organization.navigation import historical_view
from work_manager.application.organization.rules import (
    require_collection,
    visible_work_item,
)
from work_manager.application.outcomes.acceptance import acceptance_summary
from work_manager.application.outcomes.baseline import require_baseline
from work_manager.application.outcomes.definitions import ID, OPTIONAL_ID
from work_manager.application.outcomes.evaluation import (
    assessment_applicability,
    evaluate_work,
)
from work_manager.application.outcomes.queries import (
    AssessmentQuery,
    CriterionQuery,
    EvidenceQuery,
)
from work_manager.application.outcomes.records import (
    applicable_evidence_page,
    latest_work_result,
    require_evidence,
)
from work_manager.application.outcomes.validation import (
    OutcomeContextQueryInput,
    OutcomeWorkQueryInput,
)
from work_manager.application.ports import (
    OutcomeContextStore,
    OutcomeStore,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import Page, PageQuery, WorkItemQuery
from work_manager.application.validation import Pagination, WorkItemQueryInput, validate
from work_manager.core.outcomes import (
    AcceptanceCriterion,
    AcceptanceState,
    AcceptanceSummary,
    AssessmentApplicability,
    CriterionResult,
    DiagnosticKind,
    Evidence,
    EvidenceApplicability,
    EvidenceKind,
    EvidenceState,
    OutcomeAcceptance,
    OutcomeAssessment,
    OutcomeDiagnostic,
    VerificationStatus,
    VerificationSummary,
    WorkDefinitionBaseline,
    WorkResult,
)
from work_manager.core.verification import limit_diagnostics
from work_manager.core.work import StatusCategory, WorkItem

_CONTEXT = TypeAdapter(OutcomeContextQueryInput)
_QUERY = TypeAdapter(OutcomeWorkQueryInput)
_FILTERS = frozenset(OutcomeWorkQueryInput.__annotations__) - frozenset(
    WorkItemQueryInput.__annotations__
)
_SCAN = 100
T = TypeVar("T")

_STALE_DIAGNOSTICS = frozenset(
    {
        DiagnosticKind.DEFINITION_REVISION_CHANGED,
        DiagnosticKind.CRITERION_REVISION_CHANGED,
        DiagnosticKind.CRITERION_REMOVED,
        DiagnosticKind.EVIDENCE_WITHDRAWN,
        DiagnosticKind.EVIDENCE_INVALIDATED,
        DiagnosticKind.EVIDENCE_APPLICABILITY_CHANGED,
        DiagnosticKind.WORK_RESULT_SUPERSEDED,
        DiagnosticKind.CRITERION_ASSESSMENT_REPLACED,
        DiagnosticKind.OUTCOME_ASSESSMENT_REPLACED,
        DiagnosticKind.ACCEPTANCE_WITHDRAWN,
    }
)


@dataclass(frozen=True, slots=True)
class OutcomeContext:
    work_item: WorkItem
    current_baseline: WorkDefinitionBaseline
    baseline_criteria_total: int
    expected_outcome: str | None
    criteria: Page[AcceptanceCriterion]
    current_result: WorkResult | None
    applicable_evidence: Page[EvidenceApplicability]
    historical_evidence: Page[Evidence]
    criterion_assessments: Page[AssessmentApplicability]
    outcome_assessment: OutcomeAssessment | None
    stale_outcome_assessment: AssessmentApplicability | None
    verification: VerificationSummary
    acceptance: AcceptanceSummary
    diagnostics: tuple[OutcomeDiagnostic, ...]
    dependency_inconsistent: bool
    truncated: bool


@dataclass(frozen=True, slots=True)
class OutcomeScopeSummary:
    scope_id: UUID
    total: int
    by_verification: dict[VerificationStatus, int]
    by_acceptance: dict[AcceptanceState, int]
    parent_verification: VerificationStatus | None
    accepted_exceptions: int
    verified_with_dependency_issues: int


@dataclass(frozen=True, slots=True)
class VerificationChangeImpact:
    work_item_id: UUID
    definition_revision: int
    verification: VerificationSummary
    acceptance: AcceptanceSummary
    stale_assessments: Page[AssessmentApplicability]


@dataclass(frozen=True, slots=True)
class EvidenceInvalidationImpact:
    evidence: Evidence
    assessments: Page[AssessmentApplicability]
    acceptances: Page[OutcomeAcceptance]
    verification: VerificationSummary
    acceptance: AcceptanceSummary


@dataclass(frozen=True, slots=True)
class _WorkState:
    work_item: WorkItem
    baseline: WorkDefinitionBaseline
    verification: VerificationSummary
    acceptance: AcceptanceSummary
    dependency_inconsistent: bool

    @property
    def stale(self) -> bool:
        return self.acceptance.state is AcceptanceState.STALE or any(
            issue.kind in _STALE_DIAGNOSTICS for issue in self.verification.diagnostics
        )

    @property
    def outstanding_exception(self) -> bool:
        return (
            self.acceptance.state is AcceptanceState.ACCEPTED
            and self.acceptance.record is not None
            and self.acceptance.record.exception is not None
            and self.verification.status is not VerificationStatus.VERIFIED
        )


def work_outcome_state(repo: WorkRepository, item: WorkItem) -> _WorkState:
    baseline, verification = evaluate_work(repo, item)
    acceptance = acceptance_summary(repo, baseline, verification)
    inconsistent = (
        verification.status is VerificationStatus.VERIFIED
        and not repo.dependency_counts(
            item.workspace_id, item.id, available_only=not repo.allows_history
        ).ready
    )
    return _WorkState(item, baseline, verification, acceptance, inconsistent)


def _paginate(values: Iterator[T], limit: int, offset: int) -> Page[T]:
    result: list[T] = []
    total = 0
    for value in values:
        if offset <= total < offset + limit:
            result.append(value)
        total += 1
    return Page(result, total, limit, offset)


def _work_query(
    query: OutcomeWorkQueryInput | None,
) -> tuple[WorkItemQuery, OutcomeWorkQueryInput]:
    data = validate(_QUERY, {} if query is None else query)
    work = work_query(
        cast(
            WorkItemQueryInput,
            {key: val for key, val in data.items() if key not in _FILTERS},
        )
    )
    after, before = data.get("evidence_observed_from"), data.get("evidence_observed_to")
    if after is not None and before is not None and after > before:
        raise WorkManagerError(
            ErrorCode.INVALID_TIME_WINDOW,
            "Invalid evidence observation timestamp range",
        )
    return work, data


def _work_matches(
    repo: OutcomeStore, state: _WorkState, request: OutcomeWorkQueryInput
) -> bool:
    item, baseline = state.work_item, state.baseline
    if request.get("definition_revision") not in (None, baseline.definition_revision):
        return False
    if (
        "verification_status" in request
        and request["verification_status"] != state.verification.status.value
    ):
        return False
    if (
        "acceptance_state" in request
        and request["acceptance_state"] != state.acceptance.state.value
    ):
        return False
    for key, actual in (
        ("stale", state.stale),
        ("missing_criteria", not baseline.criteria),
        (
            "missing_outcome_assessment",
            state.verification.outcome_assessment_id is None,
        ),
        ("has_acceptance_exception", state.outstanding_exception),
        ("dependency_inconsistent", state.dependency_inconsistent),
    ):
        if request.get(key) not in (None, actual):
            return False

    if "criterion_required" in request or "criterion_result" in request:
        required = request.get("criterion_required")
        criteria = {
            value.criterion_id
            for value in baseline.criteria
            if required in (None, value.required)
        }
        if not criteria:
            return False
        if "criterion_result" in request:
            from work_manager.core.outcomes import CriterionAssessment

            result = CriterionResult(request["criterion_result"])
            matched = any(
                isinstance(record, CriterionAssessment)
                and record.criterion_id in criteria
                and record.result is result
                and assessment_applicability(
                    repo, record, baseline, check_latest=False
                ).applicable
                for record in repo.latest_work_assessments(
                    item.workspace_id, item.id, item.definition_revision
                )
            )
            if not matched:
                return False
    if any(
        key in request
        for key in (
            "evidence_kind",
            "evidence_state",
            "evidence_recorded_by",
            "evidence_observed_from",
            "evidence_observed_to",
            "missing_evidence",
        )
    ):
        evidence = EvidenceQuery(
            kind=EvidenceKind(request["evidence_kind"])
            if "evidence_kind" in request
            else None,
            status=EvidenceState(request["evidence_state"])
            if "evidence_state" in request
            else None,
            recorded_by=request.get("evidence_recorded_by"),
            observed_from=request.get("evidence_observed_from"),
            observed_to=request.get("evidence_observed_to"),
            limit=1,
            current_availability="evidence_state" not in request,
        )
        found = (
            repo.list_evidence_for_baseline(
                item.workspace_id,
                item.id,
                baseline.definition_revision,
                evidence,
            ).total
            > 0
        )
        if found == request.get("missing_evidence", False):
            return False
    return True


def _states(
    repo: WorkRepository,
    scope: UUID,
    query: WorkItemQuery,
    filters: OutcomeWorkQueryInput,
    selector: Callable[[_WorkState], bool],
) -> Iterator[_WorkState]:
    offset = 0
    while True:
        page = repo.list_work_items(scope, replace(query, limit=_SCAN, offset=offset))
        for item in page.items:
            state = work_outcome_state(repo, item)
            if selector(state) and _work_matches(repo, state, filters):
                yield state
        if not page.has_more:
            return
        offset += len(page.items)


def _select_all(_state: _WorkState) -> bool:
    return True


def _exception_view(
    value: AcceptanceSummary, limit: int
) -> tuple[AcceptanceSummary, bool]:
    prior = value.record
    exception_limited = False
    if prior is not None and prior.exception is not None:
        exception = limit_diagnostics(prior.exception, limit)
        exception_limited = exception.diagnostics_truncated
        prior = replace(prior, exception=exception)
    return (
        replace(value, record=prior, diagnostics=value.diagnostics[:limit]),
        exception_limited or len(value.diagnostics) > limit,
    )


def _stale_assessments(
    repo: OutcomeContextStore,
    scope: UUID,
    page: PageQuery,
    work_item: UUID | None,
) -> Page[AssessmentApplicability]:
    def scan() -> Iterator[AssessmentApplicability]:
        offset = 0
        while True:
            claims = repo.list_assessments(
                scope,
                AssessmentQuery(
                    limit=_SCAN,
                    offset=offset,
                    work_item_id=work_item,
                ),
            )
            for claim in claims.items:
                work = require_work_item(repo, scope, claim.work_item_id)
                baseline = require_baseline(repo, work, work.definition_revision)
                evaluated = assessment_applicability(repo, claim, baseline)
                if not evaluated.applicable:
                    yield evaluated
            if not claims.has_more:
                return
            offset += len(claims.items)

    return _paginate(scan(), page.limit, page.offset)


@dataclass(slots=True)
class OutcomeViews:
    _storage: Storage

    def list_verified_work(
        self, workspace_id: UUID, query: OutcomeWorkQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_outcome_work(
            workspace_id,
            query,
            lambda state: state.verification.status is VerificationStatus.VERIFIED,
        )

    def list_unverified_work(
        self, workspace_id: UUID, query: OutcomeWorkQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_outcome_work(
            workspace_id,
            query,
            lambda state: state.verification.status is not VerificationStatus.VERIFIED,
        )

    def list_stale_verification(
        self, workspace_id: UUID, query: OutcomeWorkQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_outcome_work(
            workspace_id,
            query,
            lambda state: state.verification.status is VerificationStatus.STALE,
        )

    def list_stale_acceptance(
        self, workspace_id: UUID, query: OutcomeWorkQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_outcome_work(
            workspace_id,
            query,
            lambda state: state.acceptance.state is AcceptanceState.STALE,
        )

    def list_rejected_outcomes(
        self, workspace_id: UUID, query: OutcomeWorkQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_outcome_work(
            workspace_id,
            query,
            lambda state: state.acceptance.state is AcceptanceState.REJECTED,
        )

    def list_work_requiring_reassessment(
        self,
        workspace_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_outcome_work(workspace_id, query, lambda state: state.stale)

    def list_work_requiring_verification(
        self,
        workspace_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_outcome_work(
            workspace_id,
            query,
            lambda state: state.verification.status is not VerificationStatus.VERIFIED,
        )

    def list_work_requiring_acceptance(
        self,
        workspace_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_outcome_work(
            workspace_id,
            query,
            lambda state: (
                state.verification.status is VerificationStatus.VERIFIED
                and state.acceptance.state
                in {AcceptanceState.NOT_DECIDED, AcceptanceState.STALE}
            ),
        )

    def list_completed_unverified_work(
        self,
        workspace_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> Page[WorkItem]:
        return self._list_outcome_work(
            workspace_id,
            query,
            lambda state: state.verification.status is not VerificationStatus.VERIFIED,
            completed_only=True,
        )

    def _list_outcome_work(
        self,
        workspace_id: UUID,
        query: OutcomeWorkQueryInput | None,
        selector: Callable[[_WorkState], bool],
        *,
        completed_only: bool = False,
    ) -> Page[WorkItem]:
        scope = validate(ID, workspace_id)
        work, rules = _work_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if completed_only and work.lifecycle_category not in (
                None,
                StatusCategory.COMPLETED,
            ):
                return Page([], 0, work.limit, work.offset)
            if completed_only:
                work = replace(work, lifecycle_category=StatusCategory.COMPLETED)
            found = (
                state.work_item for state in _states(repo, scope, work, rules, selector)
            )
            return _paginate(found, work.limit, work.offset)

    def get_child_verification_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> OutcomeScopeSummary:
        return self._outcome_summary(
            workspace_id, query, ancestor=validate(ID, work_item_id), depth=1
        )

    def get_descendant_verification_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> OutcomeScopeSummary:
        return self._outcome_summary(
            workspace_id, query, ancestor=validate(ID, work_item_id)
        )

    def get_project_outcome_summary(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> OutcomeScopeSummary:
        return self._outcome_summary(
            workspace_id, query, ancestor=validate(ID, work_item_id), include_root=True
        )

    def get_workspace_outcome_summary(
        self,
        workspace_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> OutcomeScopeSummary:
        return self._outcome_summary(workspace_id, query)

    def get_collection_outcome_summary(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: OutcomeWorkQueryInput | None = None,
    ) -> OutcomeScopeSummary:
        return self._outcome_summary(
            workspace_id, query, collection=validate(ID, collection_id)
        )

    def _outcome_summary(
        self,
        workspace_id: UUID,
        query: OutcomeWorkQueryInput | None,
        *,
        ancestor: UUID | None = None,
        collection: UUID | None = None,
        depth: int | None = None,
        include_root: bool = False,
    ) -> OutcomeScopeSummary:
        scope = validate(ID, workspace_id)
        work, filters = _work_query(query)
        root_state: VerificationStatus | None = None
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if ancestor is not None:
                if work.ancestor_id not in (None, ancestor):
                    raise WorkManagerError(
                        ErrorCode.VALIDATION_ERROR,
                        "Outcome query refers to a different ancestor",
                    )
                root = require_work_item(repo, scope, ancestor)
                root_state = evaluate_work(repo, root)[1].status
                work = replace(
                    work,
                    ancestor_id=ancestor,
                    min_depth=int(not include_root),
                    max_depth=depth,
                )
            if collection is not None:
                if work.collection_id not in (None, collection):
                    raise WorkManagerError(
                        ErrorCode.VALIDATION_ERROR,
                        "Outcome query refers to a different collection",
                    )
                require_collection(repo, scope, collection)
                work = replace(work, collection_id=collection)
            verification: Counter[VerificationStatus] = Counter()
            acceptance: Counter[AcceptanceState] = Counter()
            total = exceptions = inconsistencies = 0
            for state in _states(repo, scope, work, filters, _select_all):
                total += 1
                verification[state.verification.status] += 1
                acceptance[state.acceptance.state] += 1
                exceptions += state.outstanding_exception
                inconsistencies += state.dependency_inconsistent
            return OutcomeScopeSummary(
                ancestor or collection or scope,
                total,
                dict(verification),
                dict(acceptance),
                root_state,
                exceptions,
                inconsistencies,
            )

    def get_work_outcome_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OutcomeContextQueryInput | None = None,
    ) -> OutcomeContext:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        terms = validate(_CONTEXT, {} if query is None else query)
        visibility = historical_view(
            terms.get("include_archived", False), terms.get("include_deleted", False)
        )
        limit, offset = terms.get("limit", 20), terms.get("offset", 0)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, identifier, visibility)
            state = work_outcome_state(repo, item)
            baseline = state.baseline
            criteria = repo.list_criteria(
                scope, item.id, CriterionQuery(limit=limit, offset=offset)
            )
            applicable = applicable_evidence_page(
                repo, baseline, EvidenceQuery(limit=limit, offset=offset)
            )
            historical = (
                repo.list_evidence_for_baseline(
                    scope,
                    item.id,
                    item.definition_revision,
                    EvidenceQuery(limit=limit, offset=offset),
                    historical=True,
                    include_reassociated_history=False,
                )
                if repo.allows_history
                else Page[Evidence]([], 0, limit, offset)
            )
            selected = repo.latest_work_assessments(
                scope, item.id, item.definition_revision
            )
            if not repo.allows_history:
                selected = [
                    record
                    for record in selected
                    if record.definition_revision == item.definition_revision
                ]
            criteria_assessed = sorted(
                (
                    record
                    for record in selected
                    if not isinstance(record, OutcomeAssessment)
                ),
                key=lambda record: (record.assessed_at, record.id),
                reverse=True,
            )
            evaluated = [
                assessment_applicability(repo, record, baseline, check_latest=False)
                for record in criteria_assessed[offset : offset + limit]
            ]
            assessed_page = Page(
                [
                    replace(value, diagnostics=value.diagnostics[:limit])
                    for value in evaluated
                ],
                len(criteria_assessed),
                limit,
                offset,
            )
            outcome = next(
                (value for value in selected if isinstance(value, OutcomeAssessment)),
                None,
            )
            evaluated_outcome = (
                assessment_applicability(repo, outcome, baseline, check_latest=False)
                if outcome is not None
                else None
            )
            acceptance, acceptance_truncated = _exception_view(state.acceptance, limit)
            verification = limit_diagnostics(state.verification, limit)
            notes = verification.diagnostics + acceptance.diagnostics
            visible_baseline = replace(
                baseline, criteria=baseline.criteria[offset : offset + limit]
            )
            return OutcomeContext(
                item,
                visible_baseline,
                len(baseline.criteria),
                item.expected_outcome,
                criteria,
                latest_work_result(repo, item, baseline.definition_revision),
                applicable,
                historical,
                assessed_page,
                outcome
                if evaluated_outcome is not None and evaluated_outcome.applicable
                else None,
                replace(
                    evaluated_outcome, diagnostics=evaluated_outcome.diagnostics[:limit]
                )
                if evaluated_outcome is not None and not evaluated_outcome.applicable
                else None,
                verification,
                acceptance,
                tuple(dict.fromkeys(notes))[:limit],
                state.dependency_inconsistent,
                bool(
                    offset
                    or len(baseline.criteria) > limit
                    or criteria.has_more
                    or applicable.has_more
                    or historical.has_more
                    or assessed_page.has_more
                    or verification.diagnostics_truncated
                    or acceptance_truncated
                    or len(set(notes)) > limit
                    or any(len(value.diagnostics) > limit for value in evaluated)
                    or (
                        evaluated_outcome is not None
                        and len(evaluated_outcome.diagnostics) > limit
                    )
                ),
            )

    get_verification_context = get_work_outcome_context
    get_acceptance_context = get_work_outcome_context

    def list_stale_assessments(
        self,
        workspace_id: UUID,
        query: Pagination | None = None,
        *,
        work_item_id: UUID | None = None,
    ) -> Page[AssessmentApplicability]:
        scope, work = validate(ID, workspace_id), validate(OPTIONAL_ID, work_item_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if work is not None:
                require_work_item(repo, scope, work)
            return _stale_assessments(repo, scope, page, work)

    def get_verification_change_impact(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
    ) -> VerificationChangeImpact:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            state = work_outcome_state(repo, item)
            return VerificationChangeImpact(
                item.id,
                item.definition_revision,
                limit_diagnostics(state.verification),
                state.acceptance,
                _stale_assessments(repo, scope, page, item.id),
            )

    def get_evidence_invalidation_impact(
        self,
        workspace_id: UUID,
        evidence_id: UUID,
        query: Pagination | None = None,
    ) -> EvidenceInvalidationImpact:
        scope, identifier = validate(ID, workspace_id), validate(ID, evidence_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            evidence = require_evidence(repo, scope, identifier)
            item = require_work_item(repo, scope, evidence.work_item_id)
            state = work_outcome_state(repo, item)
            affected = repo.assessment_evidence_impact(scope, identifier, page)
            return EvidenceInvalidationImpact(
                evidence,
                Page(
                    [
                        assessment_applicability(repo, value, state.baseline)
                        for value in affected.items
                    ],
                    affected.total,
                    affected.limit,
                    affected.offset,
                ),
                repo.acceptance_evidence_impact(scope, identifier, page),
                limit_diagnostics(state.verification),
                state.acceptance,
            )
