from dataclasses import dataclass
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import (
    record_activity,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    resolve_creation_workspace,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.organization.rules import require_active
from work_manager.application.outcomes.baseline import (
    baseline_criterion,
    require_baseline,
)
from work_manager.application.outcomes.definitions import (
    ID,
    OPTIONAL_VERSION,
    require_criterion,
)
from work_manager.application.outcomes.evaluation import (
    assessment_applicability,
    require_assessment,
)
from work_manager.application.outcomes.queries import AssessmentQuery
from work_manager.application.outcomes.records import (
    bind_work_result,
    evidence_applicability,
    require_evidence,
    unique_ids,
)
from work_manager.application.outcomes.validation import (
    AssessCriterion,
    AssessOutcome,
    CriterionAssessmentQuery,
    OutcomeAssessmentQuery,
)
from work_manager.application.ports import (
    DefinitionMutationStore,
    OutcomeMutationStore,
    OutcomeStore,
    Storage,
)
from work_manager.application.queries import Page
from work_manager.application.validation import CallerContext, validate
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import (
    Assessment,
    AssessmentApplicability,
    AssessmentKind,
    CriterionAssessment,
    CriterionResult,
    EvidenceApplicability,
    EvidenceClaim,
    OutcomeAssessment,
    OutcomeResult,
    WorkDefinitionBaseline,
)
from work_manager.core.shared import (
    ActivityType,
    JsonValue,
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)

CRITERION_ASSESSMENT = TypeAdapter(AssessCriterion)
OUTCOME_ASSESSMENT = TypeAdapter(AssessOutcome)
_CRITERION_QUERY = TypeAdapter(CriterionAssessmentQuery)
_OUTCOME_QUERY = TypeAdapter(OutcomeAssessmentQuery)


def _check_head(prior: Assessment | None, expected: UUID | None) -> None:
    actual = prior.id if prior is not None else None
    if actual != expected:
        raise WorkManagerError(
            ErrorCode.ASSESSMENT_CONFLICT,
            "The current assessment changed",
            {"current_assessment_id": str(actual) if actual is not None else None},
        )


def _select_evidence(
    repo: OutcomeStore,
    baseline: WorkDefinitionBaseline,
    evidence_ids: tuple[UUID, ...],
    *,
    criterion_id: UUID | None = None,
    work_result_id: UUID | None = None,
) -> list[EvidenceApplicability]:
    applicable: list[EvidenceApplicability] = []
    for identifier in evidence_ids:
        evidence = require_evidence(repo, baseline.workspace_id, identifier)
        result = evidence_applicability(
            repo,
            evidence,
            baseline,
            criterion_id=criterion_id,
            work_result_id=work_result_id,
        )
        if not result.applicable:
            raise WorkManagerError(
                ErrorCode.EVIDENCE_NOT_APPLICABLE,
                "Evidence does not apply to this assessment",
                {
                    "evidence_id": str(identifier),
                    "reasons": [reason.kind.value for reason in result.diagnostics],
                },
            )
        applicable.append(result)
    return applicable


def _positive_support(values: list[EvidenceApplicability]) -> bool:
    return any(
        value.evidence.claim in {None, EvidenceClaim.SUPPORTING} for value in values
    )


def _record_assessment(
    repo: OutcomeMutationStore,
    record: Assessment,
    prior: Assessment | None,
    ctx: CallerContext,
) -> None:
    repo.add_assessment(record)
    is_criterion = isinstance(record, CriterionAssessment)
    record_activity(
        repo,
        record.workspace_id,
        record.assessed_by,
        ResourceRef(
            ResourceKind.CRITERION_ASSESSMENT
            if is_criterion
            else ResourceKind.OUTCOME_ASSESSMENT,
            record.id,
        ),
        ActivityType.CRITERION_ASSESSMENT_ASSESSED
        if is_criterion
        else ActivityType.OUTCOME_ASSESSED,
        outcome_document(prior) if prior is not None else {},
        outcome_document(record),
        ctx,
        occurred_at=record.assessed_at,
        correction=prior is not None and bool(ctx.get("reason", "").strip()),
    )


def insert_criterion_assessment(
    repo: DefinitionMutationStore,
    scope: UUID,
    actor: UUID,
    command: AssessCriterion,
    ctx: CallerContext,
) -> CriterionAssessment:
    item = require_work_item(repo, scope, command["work_item_id"])
    require_active(repo, ResourceKind.WORK_ITEM, item)
    baseline = require_baseline(repo, item, command["definition_revision"])
    identifier = command["criterion_id"]
    criterion = baseline_criterion(baseline, identifier)
    if criterion.criterion_revision != command["criterion_revision"]:
        raise WorkManagerError(
            ErrorCode.DEFINITION_REVISION_MISMATCH,
            "Incorrect criterion revision for this baseline",
        )
    result = CriterionResult(command["result"])
    if result is CriterionResult.NOT_APPLICABLE and criterion.required:
        raise WorkManagerError(
            ErrorCode.REQUIRED_CRITERION_NOT_APPLICABLE,
            "Required criteria cannot be excluded",
        )
    if not command["rationale"].strip():
        raise WorkManagerError(
            ErrorCode.INVALID_CRITERION_ASSESSMENT, "Provide an assessment rationale"
        )
    current = repo.latest_assessment(
        scope, item.id, baseline.definition_revision, identifier
    )
    _check_head(current, command["expected_assessment_id"])
    selected = _select_evidence(
        repo,
        baseline,
        unique_ids(command.get("evidence_ids", [])),
        criterion_id=identifier,
    )
    if result is CriterionResult.SATISFIED and not _positive_support(selected):
        raise WorkManagerError(
            ErrorCode.ASSESSMENT_EVIDENCE_REQUIRED,
            "A satisfied criterion requires applicable supporting evidence",
        )
    record = CriterionAssessment(
        id=new_id(),
        workspace_id=scope,
        work_item_id=item.id,
        definition_revision=baseline.definition_revision,
        criterion_id=criterion.criterion_id,
        criterion_revision=criterion.criterion_revision,
        result=result,
        rationale=command["rationale"],
        assessed_by=actor,
        assessed_at=utc_now(),
        sequence=current.sequence + 1 if current is not None else 1,
        previous_assessment_id=current.id if current is not None else None,
        evidence_ids=tuple(value.evidence.id for value in selected),
        evidence_association_ids=tuple(
            value.association.id for value in selected if value.association is not None
        ),
    )
    _record_assessment(repo, record, current, ctx)
    return record


def _selected_criteria(
    repo: OutcomeStore,
    baseline: WorkDefinitionBaseline,
    command: AssessOutcome,
) -> dict[UUID, CriterionAssessment]:
    scope, item = baseline.workspace_id, baseline.work_item_id
    identifiers = set(command.get("criterion_assessment_ids", []))
    result: dict[UUID, CriterionAssessment] = {}
    for identifier in identifiers:
        value = require_assessment(repo, scope, identifier)
        if (
            not isinstance(value, CriterionAssessment)
            or value.work_item_id != item
            or (value.definition_revision != baseline.definition_revision)
        ):
            raise WorkManagerError(
                ErrorCode.INVALID_OUTCOME_ASSESSMENT,
                "Criterion assessment belongs to a different target",
            )
        if value.criterion_id in result:
            raise WorkManagerError(
                ErrorCode.INVALID_OUTCOME_ASSESSMENT,
                "Choose one assessment per criterion",
            )
        result[value.criterion_id] = value
    include_current = (
        "criterion_assessment_ids" not in command or command["result"] == "achieved"
    )
    if include_current:
        for value in repo.latest_work_assessments(
            scope, item, baseline.definition_revision
        ):
            if (
                isinstance(value, CriterionAssessment)
                and value.definition_revision == baseline.definition_revision
                and value.criterion_id not in result
                and assessment_applicability(
                    repo,
                    value,
                    baseline,
                    work_result_id=command.get("work_result_id"),
                    check_latest=False,
                ).applicable
            ):
                result[value.criterion_id] = value
    for value in result.values():
        match = assessment_applicability(
            repo, value, baseline, work_result_id=command.get("work_result_id")
        )
        if not match.applicable:
            raise WorkManagerError(
                ErrorCode.INVALID_OUTCOME_ASSESSMENT,
                "Outcome references a stale criterion assessment",
                {
                    "criterion_id": str(value.criterion_id),
                    "reasons": [item.kind.value for item in match.diagnostics],
                },
            )
    return result


def insert_outcome_assessment(
    repo: DefinitionMutationStore,
    scope: UUID,
    actor: UUID,
    command: AssessOutcome,
    ctx: CallerContext,
) -> OutcomeAssessment:
    item = require_work_item(repo, scope, command["work_item_id"])
    require_active(repo, ResourceKind.WORK_ITEM, item)
    baseline = require_baseline(repo, item, command["definition_revision"])
    work_result = bind_work_result(
        repo, baseline, command.get("work_result_id"), active=True
    )
    if not command["rationale"].strip():
        raise WorkManagerError(
            ErrorCode.INVALID_OUTCOME_ASSESSMENT, "Provide an assessment rationale"
        )
    current = repo.latest_assessment(scope, item.id, baseline.definition_revision, None)
    _check_head(current, command["expected_assessment_id"])
    criteria = _selected_criteria(repo, baseline, command)
    selected = _select_evidence(
        repo,
        baseline,
        unique_ids(command.get("evidence_ids", [])),
        work_result_id=command.get("work_result_id"),
    )
    state = OutcomeResult(command["result"])
    if state is OutcomeResult.ACHIEVED:
        open_criteria = [
            str(value.criterion_id)
            for value in baseline.criteria
            if value.required
            and (
                value.criterion_id not in criteria
                or criteria[value.criterion_id].result is not CriterionResult.SATISFIED
            )
        ]
        if open_criteria:
            raise WorkManagerError(
                ErrorCode.REQUIRED_CRITERIA_UNSATISFIED,
                "Satisfy every required criterion before recording achievement",
                {"criterion_ids": list[JsonValue](open_criteria)},
            )
        if not _positive_support(selected) and not any(
            value.result is CriterionResult.SATISFIED for value in criteria.values()
        ):
            raise WorkManagerError(
                ErrorCode.ASSESSMENT_EVIDENCE_REQUIRED,
                "An achieved assessment requires supporting evidence",
            )
    record = OutcomeAssessment(
        id=new_id(),
        workspace_id=scope,
        work_item_id=item.id,
        definition_revision=baseline.definition_revision,
        result=state,
        summary=command.get("summary", ""),
        rationale=command["rationale"],
        assessed_by=actor,
        assessed_at=utc_now(),
        sequence=current.sequence + 1 if current is not None else 1,
        previous_assessment_id=current.id if current is not None else None,
        work_result_id=work_result.id if work_result is not None else None,
        criterion_assessment_ids=tuple(sorted(value.id for value in criteria.values())),
        evidence_ids=tuple(value.evidence.id for value in selected),
        evidence_association_ids=tuple(
            value.association.id for value in selected if value.association is not None
        ),
    )
    _record_assessment(repo, record, current, ctx)
    return record


@dataclass(slots=True)
class OutcomeAssessments:
    _storage: Storage

    def assess_acceptance_criterion(
        self,
        command: AssessCriterion,
        context: CallerContext | None = None,
    ) -> CriterionAssessment:
        data, ctx = validate(CRITERION_ASSESSMENT, command), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            require_writable_workspace(require_workspace(repo, scope))
            return insert_criterion_assessment(
                repo, scope, resolve_caller(repo, scope, ctx), data, ctx
            )

    def assess_work_outcome(
        self,
        command: AssessOutcome,
        context: CallerContext | None = None,
    ) -> OutcomeAssessment:
        data, ctx = validate(OUTCOME_ASSESSMENT, command), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            require_writable_workspace(require_workspace(repo, scope))
            return insert_outcome_assessment(
                repo, scope, resolve_caller(repo, scope, ctx), data, ctx
            )

    def _get_assessment(self, workspace_id: UUID, assessment_id: UUID) -> Assessment:
        scope, identifier = validate(ID, workspace_id), validate(ID, assessment_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_assessment(repo, scope, identifier)

    def get_criterion_assessment(
        self, workspace_id: UUID, assessment_id: UUID
    ) -> CriterionAssessment:
        value = self._get_assessment(workspace_id, assessment_id)
        if not isinstance(value, CriterionAssessment):
            raise WorkManagerError(
                ErrorCode.ASSESSMENT_NOT_FOUND, "Criterion assessment was not found"
            )
        return value

    def get_outcome_assessment(
        self, workspace_id: UUID, assessment_id: UUID
    ) -> OutcomeAssessment:
        value = self._get_assessment(workspace_id, assessment_id)
        if not isinstance(value, OutcomeAssessment):
            raise WorkManagerError(
                ErrorCode.ASSESSMENT_NOT_FOUND, "Outcome assessment was not found"
            )
        return value

    def list_criterion_assessments(
        self,
        workspace_id: UUID,
        query: CriterionAssessmentQuery | None = None,
    ) -> Page[CriterionAssessment]:
        scope = validate(ID, workspace_id)
        data = validate(_CRITERION_QUERY, {} if query is None else query)
        page = AssessmentQuery(
            work_item_id=data.get("work_item_id"),
            criterion_id=data.get("criterion_id"),
            definition_revision=data.get("definition_revision"),
            kind=AssessmentKind.CRITERION,
            result=CriterionResult(data["result"]) if "result" in data else None,
            limit=data.get("limit", 50),
            offset=data.get("offset", 0),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            result = repo.list_assessments(scope, page)
            return Page(
                [
                    value
                    for value in result.items
                    if isinstance(value, CriterionAssessment)
                ],
                result.total,
                page.limit,
                page.offset,
            )

    def list_outcome_assessments(
        self,
        workspace_id: UUID,
        query: OutcomeAssessmentQuery | None = None,
    ) -> Page[OutcomeAssessment]:
        scope = validate(ID, workspace_id)
        data = validate(_OUTCOME_QUERY, {} if query is None else query)
        page = AssessmentQuery(
            work_item_id=data.get("work_item_id"),
            definition_revision=data.get("definition_revision"),
            kind=AssessmentKind.OUTCOME,
            result=OutcomeResult(data["result"]) if "result" in data else None,
            limit=data.get("limit", 50),
            offset=data.get("offset", 0),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            result = repo.list_assessments(scope, page)
            return Page(
                [
                    value
                    for value in result.items
                    if isinstance(value, OutcomeAssessment)
                ],
                result.total,
                page.limit,
                page.offset,
            )

    def get_current_criterion_assessment(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
    ) -> CriterionAssessment | None:
        scope, identifier = validate(ID, workspace_id), validate(ID, criterion_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            criterion = require_criterion(repo, scope, identifier, include_removed=True)
            work = require_work_item(repo, scope, criterion.work_item_id)
            baseline = require_baseline(repo, work, work.definition_revision)
            record = repo.latest_assessment(
                scope, work.id, baseline.definition_revision, identifier
            )
            if (
                isinstance(record, CriterionAssessment)
                and assessment_applicability(
                    repo, record, baseline, check_latest=False
                ).applicable
            ):
                return record
            return None

    def get_current_outcome_assessment(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
    ) -> OutcomeAssessment | None:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            baseline = require_baseline(repo, item, item.definition_revision)
            record = repo.latest_assessment(
                scope, item.id, baseline.definition_revision, None
            )
            if (
                isinstance(record, OutcomeAssessment)
                and assessment_applicability(
                    repo, record, baseline, check_latest=False
                ).applicable
            ):
                return record
            return None

    def get_assessment_applicability(
        self,
        workspace_id: UUID,
        assessment_id: UUID,
        *,
        definition_revision: int | None = None,
    ) -> AssessmentApplicability:
        scope, identifier = validate(ID, workspace_id), validate(ID, assessment_id)
        requested = validate(OPTIONAL_VERSION, definition_revision)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            record = require_assessment(repo, scope, identifier)
            item = require_work_item(repo, scope, record.work_item_id)
            baseline = require_baseline(
                repo, item, requested or item.definition_revision
            )
            return assessment_applicability(repo, record, baseline)
