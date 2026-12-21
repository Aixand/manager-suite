from dataclasses import dataclass
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.queries import page_query
from work_manager.application.common import (
    creation_fingerprint,
    creation_key,
    previous_creation,
    record_activity,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason, mutation_target
from work_manager.application.lifecycle.admin import require_lifecycle_config
from work_manager.application.lifecycle.operations import apply_transition, target_id
from work_manager.application.organization.rules import require_active
from work_manager.application.outcomes.baseline import check_definition
from work_manager.application.outcomes.definitions import ID, VERSION
from work_manager.application.outcomes.evaluation import (
    assessment_applicability,
    evaluate_work,
    require_assessment,
)
from work_manager.application.outcomes.records import bind_work_result, required_reason
from work_manager.application.outcomes.validation import OutcomeAcceptanceInput
from work_manager.application.ports import (
    CreationResult,
    OutcomeMutationStore,
    OutcomeStore,
    Storage,
)
from work_manager.application.queries import Page
from work_manager.application.validation import CallerContext, Pagination, validate
from work_manager.core.lifecycle import LifecycleAction
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import (
    AcceptanceDecision,
    AcceptanceState,
    AcceptanceSummary,
    DiagnosticKind,
    OutcomeAcceptance,
    OutcomeAssessment,
    OutcomeDiagnostic,
    VerificationStatus,
    VerificationSummary,
    WorkDefinitionBaseline,
)
from work_manager.core.shared import (
    ActivityType,
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)
from work_manager.core.verification import limit_diagnostics
from work_manager.core.work import WorkItem

_INPUT = TypeAdapter(OutcomeAcceptanceInput)


def acceptance_summary(
    repo: OutcomeStore,
    baseline: WorkDefinitionBaseline,
    verification: VerificationSummary,
    record: OutcomeAcceptance | None = None,
) -> AcceptanceSummary:
    scope = baseline.workspace_id
    latest = (
        record
        if record is not None
        else repo.latest_acceptance(scope, baseline.work_item_id)
    )
    if latest is None:
        return AcceptanceSummary(AcceptanceState.NOT_DECIDED, None)

    diagnostics: list[OutcomeDiagnostic] = []
    if latest.definition_revision != baseline.definition_revision:
        diagnostics.append(
            OutcomeDiagnostic(DiagnosticKind.DEFINITION_REVISION_CHANGED)
        )
    if latest.decision is AcceptanceDecision.WITHDRAWN:
        diagnostics.append(OutcomeDiagnostic(DiagnosticKind.ACCEPTANCE_WITHDRAWN))
    if latest.work_result_id is not None and repo.work_result_superseded(
        scope, latest.work_result_id
    ):
        diagnostics.append(
            OutcomeDiagnostic(
                DiagnosticKind.WORK_RESULT_SUPERSEDED,
                work_result_id=latest.work_result_id,
            )
        )
    if latest.outcome_assessment_id is not None:
        outcome = require_assessment(repo, scope, latest.outcome_assessment_id)
        if not isinstance(outcome, OutcomeAssessment):
            raise WorkManagerError(
                ErrorCode.PERSISTENCE_ERROR,
                "Acceptance references the wrong assessment type",
            )
        diagnostics.extend(
            assessment_applicability(repo, outcome, baseline).diagnostics
        )
    if (
        latest.decision is AcceptanceDecision.ACCEPTED
        and latest.exception is None
        and verification.status is not VerificationStatus.VERIFIED
    ):
        diagnostics.extend(verification.diagnostics)
    if diagnostics:
        state = AcceptanceState.STALE
    elif latest.decision is AcceptanceDecision.ACCEPTED:
        state = AcceptanceState.ACCEPTED
    else:
        state = AcceptanceState.REJECTED
    return AcceptanceSummary(state, latest, tuple(dict.fromkeys(diagnostics)))


def _check_acceptance_head(
    record: OutcomeAcceptance | None, expected: UUID | None
) -> None:
    identifier = record.id if record is not None else None
    if identifier != expected:
        raise WorkManagerError(
            ErrorCode.ACCEPTANCE_CONFLICT,
            "The latest acceptance decision changed",
            {
                "current_acceptance_id": str(identifier)
                if identifier is not None
                else None
            },
        )


def _write_acceptance(
    repo: OutcomeMutationStore,
    value: OutcomeAcceptance,
    previous: OutcomeAcceptance | None,
    ctx: CallerContext,
    event: ActivityType,
) -> OutcomeAcceptance:
    repo.add_acceptance(value)
    record_activity(
        repo,
        value.workspace_id,
        value.decided_by,
        ResourceRef(ResourceKind.OUTCOME_ACCEPTANCE, value.id),
        event,
        outcome_document(previous) if previous is not None else {},
        outcome_document(value),
        ctx,
        occurred_at=value.decided_at,
    )
    return value


@dataclass(slots=True)
class OutcomeAcceptanceOperations:
    _storage: Storage

    def complete_verified_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        *,
        definition_revision: int,
        acceptance_id: UUID,
        work_result_id: UUID,
        idempotency_key: str,
        context: CallerContext | None = None,
    ) -> WorkItem:
        """Complete a work item using its current, ordinarily accepted outcome."""
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        expected = validate(VERSION, expected_version)
        revision = validate(VERSION, definition_revision)
        acceptance, result = validate(ID, acceptance_id), validate(ID, work_result_id)
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            key = creation_key(
                "outcome.complete_verified", str(scope), str(actor), idempotency_key
            )
            fingerprint = creation_fingerprint(
                {
                    "work_item_id": str(identifier),
                    "definition_revision": revision,
                    "acceptance_id": str(acceptance),
                    "work_result_id": str(result),
                    "reason": ctx.get("reason"),
                }
            )
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_work_item(repo, scope, previous)
            item, actor = mutation_target(repo, scope, identifier, expected, ctx)
            check_definition(item, revision)
            record = repo.latest_acceptance(scope, identifier)
            _check_acceptance_head(record, acceptance)
            baseline, verification = evaluate_work(repo, item)
            if (
                record is None
                or record.work_result_id != result
                or record.exception is not None
                or verification.status is not VerificationStatus.VERIFIED
                or acceptance_summary(repo, baseline, verification, record).state
                is not AcceptanceState.ACCEPTED
            ):
                raise WorkManagerError(
                    ErrorCode.OUTCOME_NOT_VERIFIED,
                    "Completion requires a current verified acceptance of this result",
                )
            if repo.dependency_counts(scope, identifier).total_blockers:
                raise WorkManagerError(
                    ErrorCode.LIFECYCLE_OPERATION_NOT_ALLOWED,
                    "Resolve the work item's blockers before completing it",
                )
            config = require_lifecycle_config(repo, scope)
            action = LifecycleAction.COMPLETE
            completed = apply_transition(
                repo,
                scope,
                actor,
                item,
                config,
                action,
                target_id(config, action, None),
                ctx,
            )
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, completed.id))
            return completed

    def get_verification_summary(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> VerificationSummary:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            _, verification = evaluate_work(repo, item)
            return limit_diagnostics(verification)

    def get_work_verification_status(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> VerificationStatus:
        return self.get_verification_summary(workspace_id, work_item_id).status

    def accept_work_outcome(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: OutcomeAcceptanceInput,
        context: CallerContext | None = None,
    ) -> OutcomeAcceptance:
        return self._decide_outcome(
            workspace_id,
            work_item_id,
            command,
            context,
            AcceptanceDecision.ACCEPTED,
        )

    def accept_work_outcome_with_exception(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: OutcomeAcceptanceInput,
        context: CallerContext | None = None,
    ) -> OutcomeAcceptance:
        return self._decide_outcome(
            workspace_id,
            work_item_id,
            command,
            context,
            AcceptanceDecision.ACCEPTED,
            exception=True,
        )

    def reject_work_outcome(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: OutcomeAcceptanceInput,
        context: CallerContext | None = None,
    ) -> OutcomeAcceptance:
        return self._decide_outcome(
            workspace_id,
            work_item_id,
            command,
            context,
            AcceptanceDecision.REJECTED,
        )

    def _decide_outcome(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: OutcomeAcceptanceInput,
        context: CallerContext | None,
        decision: AcceptanceDecision,
        *,
        exception: bool = False,
    ) -> OutcomeAcceptance:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        data = validate(_INPUT, command)
        ctx = context_reason(caller_context(context), data.get("reason"))
        if exception:
            required_reason(ctx, ErrorCode.ACCEPTANCE_EXCEPTION_REASON_REQUIRED)
        elif decision is AcceptanceDecision.REJECTED:
            required_reason(ctx, ErrorCode.INVALID_OUTCOME_ACCEPTANCE)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            item = require_work_item(repo, scope, identifier)
            require_active(repo, ResourceKind.WORK_ITEM, item)
            check_definition(item, data["definition_revision"])
            previous = repo.latest_acceptance(scope, identifier)
            _check_acceptance_head(previous, data["expected_acceptance_id"])
            baseline, verification = evaluate_work(repo, item)
            ordinary = decision is AcceptanceDecision.ACCEPTED and not exception
            if ordinary and verification.status is not VerificationStatus.VERIFIED:
                raise WorkManagerError(
                    ErrorCode.OUTCOME_NOT_VERIFIED,
                    "Ordinary acceptance requires current recorded verification",
                    {"verification_status": verification.status.value},
                )
            assessed = verification.outcome_assessment_id
            if data.get("outcome_assessment_id") not in (None, assessed):
                raise WorkManagerError(
                    ErrorCode.ACCEPTANCE_CONFLICT,
                    "The applicable outcome assessment changed",
                )
            assessment = (
                require_assessment(repo, scope, assessed)
                if assessed is not None
                else None
            )
            assessed_result = (
                assessment.work_result_id
                if isinstance(assessment, OutcomeAssessment)
                else None
            )
            explicit_result = data.get("work_result_id")
            if explicit_result is not None and (
                (assessed_result is not None and explicit_result != assessed_result)
                or (ordinary and explicit_result != assessed_result)
            ):
                raise WorkManagerError(
                    ErrorCode.INVALID_OUTCOME_ACCEPTANCE,
                    "The requested result was not assessed in this outcome context",
                )
            result = bind_work_result(
                repo, baseline, explicit_result or assessed_result, active=True
            )
            value = OutcomeAcceptance(
                id=new_id(),
                workspace_id=scope,
                work_item_id=item.id,
                definition_revision=baseline.definition_revision,
                decision=decision,
                outcome_assessment_id=assessed,
                work_result_id=result.id if result is not None else None,
                previous_acceptance_id=previous.id if previous is not None else None,
                decided_by=actor,
                decided_at=utc_now(),
                sequence=previous.sequence + 1 if previous else 1,
                reason=ctx.get("reason"),
                exception=verification if exception else None,
            )
            event = (
                ActivityType.OUTCOME_ACCEPTED_WITH_EXCEPTION
                if exception
                else ActivityType.OUTCOME_ACCEPTED
                if ordinary
                else ActivityType.OUTCOME_REJECTED
            )
            return _write_acceptance(repo, value, previous, ctx, event)

    def withdraw_outcome_acceptance(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_acceptance_id: UUID,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> OutcomeAcceptance:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        expected = validate(ID, expected_acceptance_id)
        ctx = context_reason(caller_context(context), reason)
        explanation = required_reason(ctx, ErrorCode.INVALID_OUTCOME_ACCEPTANCE)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            require_work_item(repo, scope, identifier)
            previous = repo.latest_acceptance(scope, identifier)
            _check_acceptance_head(previous, expected)
            if previous is None or previous.decision is not AcceptanceDecision.ACCEPTED:
                raise WorkManagerError(
                    ErrorCode.INVALID_OUTCOME_ACCEPTANCE,
                    "Only the latest acceptance can be withdrawn",
                )
            value = OutcomeAcceptance(
                id=new_id(),
                workspace_id=scope,
                work_item_id=identifier,
                definition_revision=previous.definition_revision,
                decision=AcceptanceDecision.WITHDRAWN,
                previous_acceptance_id=previous.id,
                outcome_assessment_id=previous.outcome_assessment_id,
                work_result_id=previous.work_result_id,
                decided_at=utc_now(),
                decided_by=actor,
                sequence=previous.sequence + 1,
                reason=explanation,
            )
            return _write_acceptance(
                repo, value, previous, ctx, ActivityType.OUTCOME_ACCEPTANCE_WITHDRAWN
            )

    def get_current_outcome_acceptance(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
    ) -> AcceptanceSummary:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            baseline, verification = evaluate_work(repo, item)
            return acceptance_summary(repo, baseline, verification)

    def list_outcome_acceptance_history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
    ) -> Page[OutcomeAcceptance]:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.list_acceptances(scope, identifier, page)
