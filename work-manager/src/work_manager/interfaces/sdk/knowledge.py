from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.knowledge.validation import (
    ApplicabilityQueryInput,
    CreateDecision,
    CreateKnowledgeRecord,
    DecisionCorrection,
    KnowledgeContextQueryInput,
    KnowledgePatch,
    KnowledgeQueryInput,
    KnowledgeScopeInput,
)
from work_manager.interfaces.client_transport import (
    Transport,
    request_document,
    resource_path,
    workspace_path,
)
from work_manager.interfaces.knowledge import (
    ChangeKnowledgeScope,
    DecisionAction,
    DecisionSupersession,
    DecisionTransition,
)
from work_manager.interfaces.requests import PatchInput

_KNOWLEDGE = TypeAdapter(schema.KnowledgeRecord)
_PAGE = TypeAdapter(schema.KnowledgePage)
_CREATE = TypeAdapter(CreateKnowledgeRecord)
_PROPOSE = TypeAdapter(CreateDecision)
_QUERY = TypeAdapter(KnowledgeQueryInput)
_CONTEXT_QUERY = TypeAdapter(KnowledgeContextQueryInput)
_CONTEXT = TypeAdapter(schema.KnowledgeContext)
_SNAPSHOT = TypeAdapter(schema.AcceptedDecisionSnapshot)
_SUPERSESSION = TypeAdapter(schema.DecisionSupersessionResult)
_APPLICABLE = TypeAdapter(schema.ApplicableKnowledgePage)
_APPLICABILITY_QUERY = TypeAdapter(ApplicabilityQueryInput)
_REVISION = TypeAdapter(schema.DecisionRevision)


class Knowledge:
    """Knowledge records and versioned decision commands."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def create(
        self,
        workspace_id: UUID,
        command: CreateKnowledgeRecord,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.KnowledgeRecord:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/knowledge",
            _KNOWLEDGE,
            document=request_document(_CREATE, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def get(
        self,
        workspace_id: UUID,
        record_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> schema.KnowledgeRecord:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "knowledge", record_id),
            _KNOWLEDGE,
            params={
                "include_archived": include_archived,
                "include_deleted": include_deleted,
            },
        )

    def list(
        self, workspace_id: UUID, query: KnowledgeQueryInput | None = None
    ) -> schema.KnowledgePage:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/knowledge/query",
            _PAGE,
            document=request_document(_QUERY, {} if query is None else query),
        )

    def update(
        self,
        workspace_id: UUID,
        record_id: UUID,
        patch: KnowledgePatch,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.KnowledgeRecord:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "knowledge", record_id),
            _KNOWLEDGE,
            document=PatchInput[KnowledgePatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def change_scope(
        self,
        workspace_id: UUID,
        record_id: UUID,
        scope: KnowledgeScopeInput,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.KnowledgeRecord:
        command = ChangeKnowledgeScope(scope=scope)
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "knowledge", record_id)
            + "/actions/change-scope",
            _KNOWLEDGE,
            document=command.model_dump(mode="json", exclude_unset=True),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def change_availability(
        self,
        workspace_id: UUID,
        record_id: UUID,
        action: Literal["archive", "unarchive", "restore"],
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.KnowledgeRecord:
        if action not in ("archive", "unarchive", "restore"):
            raise ValueError("Unknown knowledge availability action")
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "knowledge", record_id) + f"/actions/{action}",
            _KNOWLEDGE,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def delete(
        self,
        workspace_id: UUID,
        record_id: UUID,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.KnowledgeRecord:
        return self._transport.send(
            "DELETE",
            resource_path(workspace_id, "knowledge", record_id),
            _KNOWLEDGE,
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def context(
        self,
        workspace_id: UUID,
        record_id: UUID,
        query: KnowledgeContextQueryInput | None = None,
    ) -> schema.KnowledgeContext:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "knowledge", record_id) + "/context",
            _CONTEXT,
            document=request_document(_CONTEXT_QUERY, {} if query is None else query),
        )

    def list_applicable(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: ApplicabilityQueryInput | None = None,
    ) -> schema.ApplicableKnowledgePage:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/applicable-knowledge/query",
            _APPLICABLE,
            document=request_document(
                _APPLICABILITY_QUERY, {} if query is None else query
            ),
        )

    def propose_decision(
        self,
        workspace_id: UUID,
        command: CreateDecision,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.KnowledgeRecord:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/decisions",
            _KNOWLEDGE,
            document=request_document(_PROPOSE, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def transition_decision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        action: DecisionAction,
        expected_version: int,
        *,
        reason: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.KnowledgeRecord:
        if action not in ("accept", "reject", "reopen"):
            raise ValueError("Unknown decision action")
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "decisions", decision_id)
            + f"/actions/{action}",
            _KNOWLEDGE,
            document=DecisionTransition(reason=reason).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def correct_decision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        patch: DecisionCorrection,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.KnowledgeRecord:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "decisions", decision_id) + "/actions/correct",
            _KNOWLEDGE,
            document=PatchInput[DecisionCorrection](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def supersede_decision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        command: DecisionSupersession,
        *,
        correlation_id: str | None = None,
    ) -> schema.DecisionSupersessionResult:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "decisions", decision_id)
            + "/actions/supersede",
            _SUPERSESSION,
            document=command.model_dump(mode="json", exclude_unset=True),
            correlation_id=correlation_id,
        )

    def accepted_snapshot(
        self, workspace_id: UUID, decision_id: UUID
    ) -> schema.AcceptedDecisionSnapshot:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "decisions", decision_id)
            + "/accepted-snapshot",
            _SNAPSHOT,
        )

    def decision_revision(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        content_revision: int,
    ) -> schema.DecisionRevision:
        if type(content_revision) is not int or content_revision < 1:
            raise ValueError("Content revision must be a positive integer")
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "decisions", decision_id)
            + f"/revisions/{content_revision}",
            _REVISION,
        )
