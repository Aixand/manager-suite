from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import (
    check_version,
    creation_fingerprint,
    creation_key,
    previous_creation,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context, chosen_type
from work_manager.application.intake.mutations import context_reason
from work_manager.application.knowledge.records import ID, VERSION, KnowledgeRecords
from work_manager.application.knowledge.rules import (
    require_available,
    require_knowledge,
    save_knowledge,
)
from work_manager.application.knowledge.validation import (
    AssessmentInput,
    CreateAssumption,
    CreateRisk,
    KnowledgeCreation,
    KnowledgePatch,
    KnowledgeQueryInput,
    RecordFinding,
    RiskStatusInput,
    WorkFromFinding,
)
from work_manager.application.ports import CreationResult, Storage
from work_manager.application.queries import Page
from work_manager.application.relationships.operations import (
    create_relationship_in_transaction,
)
from work_manager.application.validation import CallerContext, Timestamp, validate
from work_manager.application.work.mutations import WorkDraft, create_item
from work_manager.core.knowledge import (
    AssumptionAssessment,
    AssumptionDetails,
    KnowledgeKind,
    KnowledgeRecord,
    RiskDetails,
    RiskStatus,
)
from work_manager.core.shared import ActivityType, utc_now
from work_manager.core.work import Origin, Provenance, WorkItem

_ASSESSMENT = TypeAdapter(AssessmentInput)
_RISK_STATUS = TypeAdapter(RiskStatusInput)
_TIME = TypeAdapter(Timestamp)
_FOLLOW_UP = TypeAdapter(WorkFromFinding)


@dataclass(slots=True)
class KnowledgeKinds:
    _storage: Storage
    _records: KnowledgeRecords

    def record_finding(
        self,
        command: RecordFinding,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.create_knowledge_record(
            {**command, "kind": "finding"}, context, idempotency_key=idempotency_key
        )

    def get_finding(
        self,
        workspace_id: UUID,
        record_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> KnowledgeRecord:
        return self._records.get_typed_knowledge(
            workspace_id,
            record_id,
            KnowledgeKind.FINDING,
            include_archived,
            include_deleted,
        )

    def list_findings(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._records.list_typed_knowledge(
            workspace_id, query, KnowledgeKind.FINDING
        )

    def update_finding(
        self,
        workspace_id: UUID,
        record_id: UUID,
        patch: KnowledgePatch,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.update_typed_knowledge(
            workspace_id,
            record_id,
            patch,
            expected_version,
            context,
            KnowledgeKind.FINDING,
            reason,
        )

    def create_work_from_finding(
        self,
        workspace_id: UUID,
        finding_id: UUID,
        command: WorkFromFinding,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        scope, identifier = validate(ID, workspace_id), validate(ID, finding_id)
        input_data, ctx = validate(_FOLLOW_UP, command), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            record = require_knowledge(repo, scope, identifier, KnowledgeKind.FINDING)
            draft = WorkDraft(
                title=input_data["title"],
                description=input_data.get("description", ""),
                type_id=chosen_type(repo, scope, input_data.get("type_id"), None),
                parent_id=input_data.get("parent_id"),
                metadata=input_data.get("metadata", {}),
                provenance=Provenance(
                    origin=Origin.DERIVED,
                    source_work_item_id=record.provenance.source_work_item_id,
                    source_knowledge_record_id=identifier,
                ),
            )
            key = creation_key(
                "knowledge.follow_up", str(scope), str(actor), idempotency_key
            )
            fingerprint = creation_fingerprint(draft.document())
            already_created = previous_creation(repo, key, fingerprint)
            if already_created is not None:
                return require_work_item(repo, scope, already_created)
            require_writable_workspace(workspace)
            require_available(record)
            item = create_item(
                repo,
                scope,
                actor,
                draft,
                ActivityType.WORK_ITEM_FOLLOW_UP_CREATED,
                ctx,
                utc_now(),
            )
            create_relationship_in_transaction(
                repo,
                scope,
                actor,
                {
                    "kind": "informs",
                    "source": {"kind": "knowledge_record", "id": identifier},
                    "target": {"kind": "work_item", "id": item.id},
                },
                ctx,
            )
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, item.id))
            return item

    def create_assumption(
        self,
        command: CreateAssumption,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.create_knowledge_record(
            {**command, "kind": "assumption"}, context, idempotency_key=idempotency_key
        )

    def get_assumption(
        self,
        workspace_id: UUID,
        record_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> KnowledgeRecord:
        return self._records.get_typed_knowledge(
            workspace_id,
            record_id,
            KnowledgeKind.ASSUMPTION,
            include_archived,
            include_deleted,
        )

    def list_assumptions(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._records.list_typed_knowledge(
            workspace_id, query, KnowledgeKind.ASSUMPTION
        )

    def list_assumptions_due_for_review(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None = None,
        *,
        as_of: datetime | None = None,
    ) -> Page[KnowledgeRecord]:
        when = utc_now() if as_of is None else validate(_TIME, as_of)
        before = (query or {}).get("review_to")
        end = when if before is None else min(when, validate(_TIME, before))
        return self.list_assumptions(workspace_id, {**(query or {}), "review_to": end})

    def assess_assumption(
        self,
        workspace_id: UUID,
        record_id: UUID,
        assessment: AssessmentInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        scope, identifier = validate(ID, workspace_id), validate(ID, record_id)
        value = AssumptionAssessment(validate(_ASSESSMENT, assessment))
        expected, ctx = (
            validate(VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        basis = ctx.get("reason")
        if value is AssumptionAssessment.CONTRADICTED and not (basis or "").strip():
            raise WorkManagerError(
                ErrorCode.INVALID_ASSUMPTION_ASSESSMENT,
                "Contradiction requires a reason",
            )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_knowledge(
                repo, scope, identifier, KnowledgeKind.ASSUMPTION
            )
            check_version(expected, current.version)
            require_available(current)
            state = current.details
            if not isinstance(state, AssumptionDetails):
                raise WorkManagerError(
                    ErrorCode.PERSISTENCE_ERROR, "Assumption details are unavailable"
                )
            if state.assessment is value and state.assessment_reason == basis:
                return current
            at = utc_now()
            changed = replace(
                state,
                assessment=value,
                assessed_by=actor,
                assessed_at=at,
                assessment_reason=basis,
            )
            return save_knowledge(
                repo,
                current,
                replace(current, details=changed),
                actor,
                ActivityType.ASSUMPTION_ASSESSED,
                ctx,
                at,
            )

    def create_risk(
        self,
        command: CreateRisk,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.create_knowledge_record(
            {**command, "kind": "risk"}, context, idempotency_key=idempotency_key
        )

    def get_risk(
        self,
        workspace_id: UUID,
        record_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> KnowledgeRecord:
        return self._records.get_typed_knowledge(
            workspace_id,
            record_id,
            KnowledgeKind.RISK,
            include_archived,
            include_deleted,
        )

    def list_risks(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._records.list_typed_knowledge(
            workspace_id, query, KnowledgeKind.RISK
        )

    def update_risk(
        self,
        workspace_id: UUID,
        record_id: UUID,
        patch: KnowledgePatch,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.update_typed_knowledge(
            workspace_id,
            record_id,
            patch,
            expected_version,
            context,
            KnowledgeKind.RISK,
            reason,
        )

    def set_risk_status(
        self,
        workspace_id: UUID,
        record_id: UUID,
        status: RiskStatusInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        scope, identifier = validate(ID, workspace_id), validate(ID, record_id)
        state = RiskStatus(validate(_RISK_STATUS, status))
        expected, ctx = (
            validate(VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        if (
            state in {RiskStatus.ACCEPTED, RiskStatus.CLOSED}
            and not ctx.get("reason", "").strip()
        ):
            raise WorkManagerError(
                ErrorCode.INVALID_RISK_STATUS,
                "Risk acceptance and closure require a reason",
            )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_knowledge(repo, scope, identifier, KnowledgeKind.RISK)
            check_version(expected, current.version)
            require_available(current)
            if not isinstance(current.details, RiskDetails):
                raise WorkManagerError(
                    ErrorCode.PERSISTENCE_ERROR, "Risk details are unavailable"
                )
            return save_knowledge(
                repo,
                current,
                replace(current, details=replace(current.details, status=state)),
                actor,
                ActivityType.RISK_STATUS_CHANGED,
                ctx,
                utc_now(),
            )

    def create_note(
        self,
        command: KnowledgeCreation,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.create_knowledge_record(
            {**command, "kind": "note"}, context, idempotency_key=idempotency_key
        )

    def create_document(
        self,
        command: KnowledgeCreation,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.create_knowledge_record(
            {**command, "kind": "document"}, context, idempotency_key=idempotency_key
        )

    def get_document(
        self,
        workspace_id: UUID,
        record_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> KnowledgeRecord:
        return self._records.get_typed_knowledge(
            workspace_id,
            record_id,
            KnowledgeKind.DOCUMENT,
            include_archived,
            include_deleted,
        )

    def list_notes(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._records.list_typed_knowledge(
            workspace_id, query, KnowledgeKind.NOTE
        )

    def list_documents(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None = None,
    ) -> Page[KnowledgeRecord]:
        return self._records.list_typed_knowledge(
            workspace_id, query, KnowledgeKind.DOCUMENT
        )

    def update_document(
        self,
        workspace_id: UUID,
        record_id: UUID,
        patch: KnowledgePatch,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._records.update_typed_knowledge(
            workspace_id,
            record_id,
            patch,
            expected_version,
            context,
            KnowledgeKind.DOCUMENT,
            reason,
        )
