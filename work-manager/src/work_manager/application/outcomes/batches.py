from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.batching import (
    batch_command,
    check_batch_size,
    ensure_batch_scope,
)
from work_manager.application.common import (
    creation_fingerprint,
    creation_key,
    previous_creation_record,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import (
    caller_context,
)
from work_manager.application.outcomes.assessments import (
    CRITERION_ASSESSMENT,
    OUTCOME_ASSESSMENT,
    insert_criterion_assessment,
    insert_outcome_assessment,
)
from work_manager.application.outcomes.definitions import ID
from work_manager.application.outcomes.evaluation import require_assessment
from work_manager.application.outcomes.records import (
    EVIDENCE_INPUT,
    RESULT_INPUT,
    draft_evidence,
    draft_work_result,
    evidence_fingerprint,
    insert_evidence,
    insert_work_result,
    require_evidence,
    require_result,
    result_fingerprint,
)
from work_manager.application.outcomes.validation import (
    AssessCriterion,
    AssessOutcome,
    RegisterEvidence,
    WorkResultInput,
)
from work_manager.application.ports import CreationResult, Storage, WorkRepository
from work_manager.application.validation import CallerContext, validate
from work_manager.core.outcome_documents import outcome_input_document
from work_manager.core.outcomes import (
    CriterionAssessment,
    Evidence,
    OutcomeAssessment,
    WorkResult,
)
from work_manager.core.shared import JsonObject, JsonValue

Draft = TypeVar("Draft", Evidence, WorkResult)
Input = TypeVar("Input", RegisterEvidence, WorkResultInput)
AssessmentInput = TypeVar("AssessmentInput", AssessCriterion, AssessOutcome)
AssessmentType = TypeVar("AssessmentType", CriterionAssessment, OutcomeAssessment)


@dataclass(slots=True)
class OutcomeBatches:
    _storage: Storage
    _max_batch_size: int

    def bulk_register_evidence(
        self,
        workspace_id: UUID,
        commands: list[RegisterEvidence],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[Evidence]:
        return self._bulk_records(
            workspace_id,
            commands,
            context,
            idempotency_key,
            "outcome.bulk_evidence",
            EVIDENCE_INPUT,
            lambda scope, actor, data, _ctx: draft_evidence(scope, actor, data),
            insert_evidence,
            require_evidence,
            evidence_fingerprint,
        )

    def bulk_record_work_results(
        self,
        workspace_id: UUID,
        commands: list[WorkResultInput],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[WorkResult]:
        return self._bulk_records(
            workspace_id,
            commands,
            context,
            idempotency_key,
            "outcome.bulk_results",
            RESULT_INPUT,
            draft_work_result,
            insert_work_result,
            require_result,
            result_fingerprint,
        )

    def _bulk_records(
        self,
        workspace_id: UUID,
        commands: list[Input],
        context: CallerContext | None,
        idempotency_key: str | None,
        operation: str,
        adapter: TypeAdapter[Input],
        prepare: Callable[[UUID, UUID, Input, CallerContext], Draft],
        insert: Callable[[WorkRepository, Draft, CallerContext], Draft],
        lookup: Callable[[WorkRepository, UUID, UUID], Draft],
        describe: Callable[[Draft], JsonObject],
    ) -> list[Draft]:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            drafts: list[Draft] = []
            for index, command in enumerate(commands):
                with batch_command(index):
                    entry = validate(adapter, command)
                    ensure_batch_scope(scope, entry.get("workspace_id"))
                    drafts.append(prepare(scope, actor, entry, ctx))
            fingerprint = creation_fingerprint(
                {"commands": list[JsonValue](describe(value) for value in drafts)}
            )
            key = creation_key(operation, str(scope), str(actor), idempotency_key)
            prior = previous_creation_record(repo, key, fingerprint)
            if prior is not None:
                return [
                    lookup(repo, scope, identifier) for identifier in prior.resource_ids
                ]
            require_writable_workspace(workspace)
            created: list[Draft] = []
            for index, draft in enumerate(drafts):
                with batch_command(index), repo.batch_entry():
                    created.append(insert(repo, draft, ctx))
            if key is not None:
                repo.add_creation(
                    key,
                    CreationResult(
                        fingerprint, created[0].id, tuple(value.id for value in created)
                    ),
                )
            return created

    def bulk_assess_acceptance_criteria(
        self,
        workspace_id: UUID,
        commands: list[AssessCriterion],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[CriterionAssessment]:
        return self._bulk_assess(
            workspace_id,
            commands,
            context,
            idempotency_key,
            "outcome.bulk_criteria",
            CRITERION_ASSESSMENT,
            insert_criterion_assessment,
            lambda command: command["criterion_id"],
            CriterionAssessment,
        )

    def bulk_assess_work_outcomes(
        self,
        workspace_id: UUID,
        commands: list[AssessOutcome],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[OutcomeAssessment]:
        return self._bulk_assess(
            workspace_id,
            commands,
            context,
            idempotency_key,
            "outcome.bulk_assessments",
            OUTCOME_ASSESSMENT,
            insert_outcome_assessment,
            lambda _command: None,
            OutcomeAssessment,
        )

    def _bulk_assess(
        self,
        workspace_id: UUID,
        commands: list[AssessmentInput],
        context: CallerContext | None,
        idempotency_key: str | None,
        operation: str,
        adapter: TypeAdapter[AssessmentInput],
        insert: Callable[
            [WorkRepository, UUID, UUID, AssessmentInput, CallerContext], AssessmentType
        ],
        criterion: Callable[[AssessmentInput], UUID | None],
        response: type[AssessmentType],
    ) -> list[AssessmentType]:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        seen: set[tuple[UUID, int, UUID | None]] = set()
        prepared: list[AssessmentInput] = []
        for index, raw in enumerate(commands):
            with batch_command(index):
                data = validate(adapter, raw)
                ensure_batch_scope(scope, data.get("workspace_id"))
                target = (
                    data["work_item_id"],
                    data["definition_revision"],
                    criterion(data),
                )
                if target in seen:
                    raise WorkManagerError(
                        ErrorCode.ASSESSMENT_CONFLICT,
                        "Duplicate evaluation target in batch",
                    )
                seen.add(target)
                prepared.append(data)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            fingerprint = creation_fingerprint(
                {
                    "commands": list[JsonValue](
                        outcome_input_document(value) for value in prepared
                    )
                }
            )
            key = creation_key(operation, str(scope), str(actor), idempotency_key)
            prior = previous_creation_record(repo, key, fingerprint)
            result: list[AssessmentType] = []
            if prior is not None:
                for identifier in prior.resource_ids:
                    recorded = require_assessment(repo, scope, identifier)
                    if not isinstance(recorded, response):
                        raise WorkManagerError(
                            ErrorCode.PERSISTENCE_ERROR,
                            "Stored batch has the wrong assessment type",
                        )
                    result.append(recorded)
                return result
            require_writable_workspace(workspace)
            for index, command in enumerate(prepared):
                with batch_command(index), repo.batch_entry():
                    result.append(insert(repo, scope, actor, command, ctx))
            if key is not None:
                repo.add_creation(
                    key,
                    CreationResult(
                        fingerprint, result[0].id, tuple(value.id for value in result)
                    ),
                )
            return result
