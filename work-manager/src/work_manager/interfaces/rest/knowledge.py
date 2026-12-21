from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response
from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.discovery.navigation import MAX_TRAVERSAL_NODES
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.knowledge.outputs import (
    export_accepted_decision_snapshot,
    export_applicable_knowledge,
    export_decision_revision,
    export_knowledge_context,
    export_knowledge_record,
    export_knowledge_summary,
    export_work_knowledge_context,
)
from work_manager.application.knowledge.validation import (
    ApplicabilityQueryInput,
    BulkKnowledgeArchive,
    BulkKnowledgeUpdate,
    CreateDecision,
    CreateKnowledgeRecord,
    DecisionCorrection,
    KnowledgeContextQueryInput,
    KnowledgeKindInput,
    KnowledgePatch,
    KnowledgeQueryInput,
    WorkFromFinding,
)
from work_manager.application.outputs import (
    export_relationship,
    export_work_item,
    page_document,
)
from work_manager.application.relationships.validation import CreateRelationship
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext, Version, VisibilityInput
from work_manager.core.knowledge import KnowledgeRecord
from work_manager.interfaces.knowledge import (
    AssessAssumption,
    AssumptionsForReview,
    ChangeKnowledgeScope,
    ChangeRiskStatus,
    DecisionAction,
    DecisionRevisionPage,
    DecisionSupersession,
    DecisionTransition,
    applicability_access,
    export_decision_supersession,
    knowledge_access,
    transition_decision,
)
from work_manager.interfaces.requests import BatchInput, PatchInput, VersionInput
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    HISTORY,
    IDEMPOTENCY_HEADER,
    READ,
    VERSION_HEADER,
    WRITE,
    Caller,
    expected_version,
    set_etag,
)

router = APIRouter(
    prefix="/workspaces/{workspace_id}", tags=["Knowledge"], responses=ERROR_RESPONSES
)
_KNOWLEDGE = "/knowledge"
_RECORD = _KNOWLEDGE + "/{record_id}"
_WORK = "/work-items/{work_item_id}"
_DECISIONS = "/decisions"
_DECISION = _DECISIONS + "/{record_id}"
_Limit = Annotated[int | None, Query(ge=1, le=100)]
_Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
_PAGE = TypeAdapter(schema.KnowledgePage)
_DECISION_RECORD = TypeAdapter(schema.DecisionRecord)
_DECISION_LINKS = TypeAdapter(schema.RelationshipPage)
_WORK_CONTEXT = TypeAdapter(schema.WorkKnowledgeContext)
_APPLICABLE = TypeAdapter(schema.ApplicableKnowledgePage)


_REVISIONS = TypeAdapter(DecisionRevisionPage)


@router.post(
    _KNOWLEDGE + "/batch", operation_id="bulk_create_knowledge_records", status_code=201
)
def create_knowledge_batch(
    workspace_id: UUID,
    command: BatchInput[CreateKnowledgeRecord],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.KnowledgeRecord]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        rows = op.manager.bulk_create_knowledge_records(
            workspace_id,
            command["commands"],
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
        return [export_knowledge_record(row) for row in rows]


@router.post(
    _KNOWLEDGE + "/batch/actions/update", operation_id="bulk_update_knowledge_records"
)
def update_knowledge_batch(
    workspace_id: UUID, command: BatchInput[BulkKnowledgeUpdate], caller: Caller
) -> list[schema.KnowledgeRecord]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        rows = op.manager.bulk_update_knowledge_records(
            workspace_id, command["commands"], op.context
        )
        return [export_knowledge_record(row) for row in rows]


@router.post(
    _KNOWLEDGE + "/batch/actions/archive", operation_id="bulk_archive_knowledge_records"
)
def archive_knowledge_batch(
    workspace_id: UUID, command: BatchInput[BulkKnowledgeArchive], caller: Caller
) -> list[schema.KnowledgeRecord]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        rows = op.manager.bulk_archive_knowledge_records(
            workspace_id, command["commands"], op.context
        )
        return [export_knowledge_record(row) for row in rows]


@router.post(
    _KNOWLEDGE + "/batch/actions/link",
    operation_id="bulk_link_knowledge",
    status_code=201,
)
def link_knowledge_batch(
    workspace_id: UUID,
    command: BatchInput[CreateRelationship],
    caller: Caller,
    key: IDEMPOTENCY_HEADER = None,
) -> list[schema.Relationship]:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        rows = op.manager.bulk_link_knowledge(
            workspace_id,
            command["commands"],
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
        return [export_relationship(row) for row in rows]


@router.post(
    _RECORD + "/actions/create-work",
    operation_id="create_work_from_finding",
    status_code=201,
)
def finding_work(
    workspace_id: UUID,
    record_id: UUID,
    command: WorkFromFinding,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.WorkItem:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        item = op.manager.create_work_from_finding(
            workspace_id,
            record_id,
            command,
            op.context,
            idempotency_key=op.idempotency_key(key),
        )
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/work-items/{item.id}"
    )
    set_etag(response, item.version)
    return export_work_item(item)


@router.post(
    "/assumptions/due-for-review/query", operation_id="list_assumptions_due_for_review"
)
def assumptions_for_review(
    workspace_id: UUID, command: AssumptionsForReview, caller: Caller
) -> schema.KnowledgePage:
    requested = command.get("query", {})
    query: KnowledgeQueryInput = {
        **requested,
        "limit": caller.page_size(requested.get("limit")),
    }
    with caller.workspace(workspace_id, knowledge_access(query)) as op:
        page = op.manager.list_assumptions_due_for_review(
            workspace_id, query, as_of=command.get("as_of")
        )
        return _PAGE.validate_python(page_document(page, export_knowledge_record))


@router.post(_RECORD + "/actions/assess-assumption", operation_id="assess_assumption")
def assess_assumption(
    workspace_id: UUID,
    record_id: UUID,
    command: AssessAssumption,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.KnowledgeRecord:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        record = op.manager.assess_assumption(
            workspace_id,
            record_id,
            command.assessment,
            expected_version(request, if_match, command.expected_version),
            op.context,
            reason=command.reason,
        )
    set_etag(response, record.version)
    return export_knowledge_record(record)


@router.post(_RECORD + "/actions/set-risk-status", operation_id="set_risk_status")
def change_risk_status(
    workspace_id: UUID,
    record_id: UUID,
    command: ChangeRiskStatus,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.KnowledgeRecord:
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        record = op.manager.set_risk_status(
            workspace_id,
            record_id,
            command.status,
            expected_version(request, if_match, command.expected_version),
            op.context,
            reason=command.reason,
        )
    set_etag(response, record.version)
    return export_knowledge_record(record)


def _collection(
    workspace: UUID,
    query: KnowledgeQueryInput,
    caller: Caller,
    *,
    decisions: bool = False,
) -> schema.KnowledgePage:
    query = {**query, "limit": caller.page_size(query.get("limit"))}
    with caller.workspace(workspace, knowledge_access(query)) as operation:
        load = (
            operation.manager.list_decisions
            if decisions
            else operation.manager.list_knowledge_records
        )
        return _PAGE.validate_python(
            page_document(load(workspace, query), export_knowledge_record)
        )


@router.get(_KNOWLEDGE, operation_id="list_knowledge_records")
def list_knowledge(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
    kind: KnowledgeKindInput | None = None,
    archive_state: VisibilityInput = "active",
    deletion_state: VisibilityInput = "active",
) -> schema.KnowledgePage:
    query: KnowledgeQueryInput = {
        "limit": caller.page_size(limit),
        "offset": offset,
        "archive_state": archive_state,
        "deletion_state": deletion_state,
    }
    if kind is not None:
        query["kind"] = kind
    return _collection(workspace_id, query, caller)


@router.post(_KNOWLEDGE + "/query", operation_id="query_knowledge_records")
def query_knowledge(
    workspace_id: UUID, command: KnowledgeQueryInput, caller: Caller
) -> schema.KnowledgePage:
    return _collection(workspace_id, command, caller)


@router.post(_KNOWLEDGE, operation_id="create_knowledge_record", status_code=201)
def create_knowledge(
    workspace_id: UUID,
    command: Annotated[CreateKnowledgeRecord, Body()],
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.KnowledgeRecord:
    """Create a note, document, finding, assumption, risk, or proposed decision."""
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        if command.get("workspace_id", workspace_id) != workspace_id:
            raise WorkManagerError(
                ErrorCode.WORKSPACE_MISMATCH, "Command workspace must match the route"
            )
        result = operation.manager.create_knowledge_record(
            command,
            operation.context,
            idempotency_key=operation.idempotency_key(key),
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/knowledge/{result.id}"
    )
    return export_knowledge_record(result)


def _get(
    workspace: UUID,
    record: UUID,
    caller: Caller,
    response: Response,
    archived: bool,
    deleted: bool,
    *,
    decision: bool = False,
) -> schema.KnowledgeRecord:
    with caller.workspace(
        workspace, HISTORY if archived or deleted else READ
    ) as operation:
        load = (
            operation.manager.get_decision
            if decision
            else operation.manager.get_knowledge_record
        )
        result = load(
            workspace, record, include_archived=archived, include_deleted=deleted
        )
    set_etag(response, result.version)
    return export_knowledge_record(result)


@router.get(_RECORD, operation_id="get_knowledge_record")
def get_knowledge(
    workspace_id: UUID,
    record_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
    include_deleted: bool = False,
) -> schema.KnowledgeRecord:
    return _get(
        workspace_id, record_id, caller, response, include_archived, include_deleted
    )


@router.patch(_RECORD, operation_id="update_knowledge_record")
def update_knowledge(
    workspace_id: UUID,
    record_id: UUID,
    command: PatchInput[KnowledgePatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.KnowledgeRecord:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.update_knowledge_record(
            workspace_id,
            record_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_knowledge_record(result)


@router.post(_RECORD + "/actions/change-scope", operation_id="change_knowledge_scope")
def change_scope(
    workspace_id: UUID,
    record_id: UUID,
    command: ChangeKnowledgeScope,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.KnowledgeRecord:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.change_knowledge_scope(
            workspace_id,
            record_id,
            command.scope,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_knowledge_record(result)


@router.delete(_RECORD, operation_id="delete_knowledge_record")
def delete_knowledge(
    workspace_id: UUID,
    record_id: UUID,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.KnowledgeRecord:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.delete_knowledge_record(
            workspace_id,
            record_id,
            expected_version(request, if_match, None),
            operation.context,
        )
    set_etag(response, result.version)
    return export_knowledge_record(result)


def _availability(
    action: str,
    method: Callable[[WorkManager, UUID, UUID, int, CallerContext], KnowledgeRecord],
) -> None:
    def change(
        workspace_id: UUID,
        record_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: VersionInput | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.KnowledgeRecord:
        with caller.workspace(workspace_id, WRITE, write=True) as operation:
            result = method(
                operation.manager,
                workspace_id,
                record_id,
                expected_version(
                    request, if_match, command.expected_version if command else None
                ),
                operation.context,
            )
        set_etag(response, result.version)
        return export_knowledge_record(result)

    router.add_api_route(
        _RECORD + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=f"{action}_knowledge_record",
    )


_availability("archive", WorkManager.archive_knowledge_record)
_availability("unarchive", WorkManager.unarchive_knowledge_record)
_availability("restore", WorkManager.restore_knowledge_record)


@router.post(_RECORD + "/context", operation_id="get_knowledge_context")
def knowledge_context(
    workspace_id: UUID,
    record_id: UUID,
    command: KnowledgeContextQueryInput,
    caller: Caller,
) -> schema.KnowledgeContext:
    """Read the record, related work, references, and recent activity."""
    query: KnowledgeContextQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as operation:
        return export_knowledge_context(
            operation.manager.get_knowledge_context(workspace_id, record_id, query)
        )


@router.post(_KNOWLEDGE + "/summary", operation_id="get_knowledge_summary")
def knowledge_summary(
    workspace_id: UUID, command: KnowledgeQueryInput, caller: Caller
) -> schema.KnowledgeSummary:
    with caller.workspace(workspace_id, knowledge_access(command)) as op:
        return export_knowledge_summary(
            op.manager.get_knowledge_summary(workspace_id, command)
        )


@router.post(_WORK + "/knowledge/context", operation_id="get_work_knowledge_context")
def work_knowledge_context(
    workspace_id: UUID,
    work_item_id: UUID,
    command: KnowledgeContextQueryInput,
    caller: Caller,
    include_descendants: bool = False,
) -> schema.WorkKnowledgeContext:
    """Read work or project knowledge and the relevant historical decisions."""
    query: KnowledgeContextQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, HISTORY) as op:
        read = (
            op.manager.get_project_knowledge_context
            if include_descendants
            else op.manager.get_work_knowledge_context
        )
        result = export_work_knowledge_context(read(workspace_id, work_item_id, query))
        maximum = caller.settings.maximum_context_bytes
        if len(_WORK_CONTEXT.dump_json(result)) > maximum:
            raise WorkManagerError(
                ErrorCode.CONTEXT_BUDGET_EXCEEDED,
                "Knowledge context exceeds the configured byte budget",
                {"limit": maximum},
            )
        return result


@router.post(
    "/work-items/{work_item_id}/applicable-knowledge/query",
    operation_id="list_applicable_knowledge",
)
def applicable_knowledge(
    workspace_id: UUID,
    work_item_id: UUID,
    command: ApplicabilityQueryInput,
    caller: Caller,
) -> schema.ApplicableKnowledgePage:
    query: ApplicabilityQueryInput = {
        **command,
        "limit": caller.page_size(command.get("limit")),
    }
    with caller.workspace(workspace_id, applicability_access(query)) as operation:
        page = operation.manager.list_applicable_knowledge(
            workspace_id, work_item_id, query
        )
        return _APPLICABLE.validate_python(
            page_document(page, export_applicable_knowledge)
        )


@router.post(
    _WORK + "/applicable-knowledge/{record_id}/query",
    operation_id="get_knowledge_applicability",
)
def knowledge_applicability(
    workspace_id: UUID,
    work_item_id: UUID,
    record_id: UUID,
    command: ApplicabilityQueryInput,
    caller: Caller,
) -> schema.ApplicableKnowledge | None:
    with caller.workspace(workspace_id, applicability_access(command)) as op:
        value = op.manager.get_knowledge_applicability(
            workspace_id, work_item_id, record_id, command
        )
        return export_applicable_knowledge(value) if value is not None else None


@router.get(_DECISIONS, operation_id="list_decisions")
def list_decisions(
    workspace_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.KnowledgePage:
    return _collection(
        workspace_id,
        {"limit": caller.page_size(limit), "offset": offset},
        caller,
        decisions=True,
    )


@router.get(_DECISION, operation_id="get_decision")
def get_decision(
    workspace_id: UUID,
    record_id: UUID,
    caller: Caller,
    response: Response,
    include_archived: bool = False,
    include_deleted: bool = False,
) -> schema.KnowledgeRecord:
    return _get(
        workspace_id,
        record_id,
        caller,
        response,
        include_archived,
        include_deleted,
        decision=True,
    )


@router.patch(_DECISION, operation_id="update_decision_draft")
def update_decision_draft(
    workspace_id: UUID,
    record_id: UUID,
    command: PatchInput[KnowledgePatch],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.KnowledgeRecord:
    """Update a decision draft at the expected version."""
    with caller.workspace(workspace_id, WRITE, write=True) as op:
        value = op.manager.update_decision_draft(
            workspace_id,
            record_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            op.context,
        )
    set_etag(response, value.version)
    return export_knowledge_record(value)


@router.get(_DECISION + "/current", operation_id="get_current_decision")
def current_decision(
    workspace_id: UUID,
    record_id: UUID,
    caller: Caller,
    historical: bool = False,
) -> schema.DecisionRecord | None:
    with caller.workspace(workspace_id, HISTORY if historical else READ) as op:
        op.manager.get_decision(
            workspace_id,
            record_id,
            include_archived=historical,
            include_deleted=historical,
        )
        record = op.manager.get_current_decision(
            workspace_id, record_id, max_links=MAX_TRAVERSAL_NODES - 1
        )
        if record is None or (
            not historical
            and (record.archived_at is not None or record.deleted_at is not None)
        ):
            return None
        return _DECISION_RECORD.validate_python(export_knowledge_record(record))


@router.get(_DECISION + "/chain", operation_id="get_decision_supersession_chain")
def decision_chain(
    workspace_id: UUID,
    record_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.DecisionSupersessionChain:
    with caller.workspace(workspace_id, HISTORY) as op:
        size = caller.page_size(limit)
        if offset + size > MAX_TRAVERSAL_NODES:
            raise WorkManagerError(
                ErrorCode.TRAVERSAL_LIMIT_EXCEEDED,
                "Decision chain page exceeds the traversal limit",
                {"limit": MAX_TRAVERSAL_NODES},
            )
        chain = op.manager.get_decision_supersession_chain(
            workspace_id,
            record_id,
            {"limit": size, "offset": offset},
        )
        return {
            "records": [
                _DECISION_RECORD.validate_python(export_knowledge_record(row))
                for row in chain.records
            ],
            "relationships": [export_relationship(row) for row in chain.relationships],
            "truncated": chain.truncated,
        }


@router.get(
    _DECISION + "/chain/{direction}", operation_id="list_decision_supersession_links"
)
def decision_chain_links(
    workspace_id: UUID,
    record_id: UUID,
    direction: Literal["predecessors", "successors"],
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> schema.RelationshipPage:
    with caller.workspace(workspace_id, HISTORY) as op:
        read = (
            op.manager.get_decision_predecessors
            if direction == "predecessors"
            else op.manager.get_decision_successors
        )
        page = read(
            workspace_id,
            record_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _DECISION_LINKS.validate_python(page_document(page, export_relationship))


@router.post(_DECISIONS, operation_id="create_decision", status_code=201)
def create_decision(
    workspace_id: UUID,
    command: CreateDecision,
    caller: Caller,
    response: Response,
    key: IDEMPOTENCY_HEADER = None,
) -> schema.KnowledgeRecord:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        if command.get("workspace_id", workspace_id) != workspace_id:
            raise WorkManagerError(
                ErrorCode.WORKSPACE_MISMATCH, "Command workspace must match the route"
            )
        result = operation.manager.create_decision(
            command, operation.context, idempotency_key=operation.idempotency_key(key)
        )
    set_etag(response, result.version)
    response.headers["Location"] = (
        f"/api/v1/workspaces/{workspace_id}/decisions/{result.id}"
    )
    return export_knowledge_record(result)


def _transition(action: DecisionAction, name: str) -> None:
    def change(
        workspace_id: UUID,
        record_id: UUID,
        caller: Caller,
        request: Request,
        response: Response,
        command: DecisionTransition | None = None,
        if_match: VERSION_HEADER = None,
    ) -> schema.KnowledgeRecord:
        with caller.workspace(workspace_id, WRITE, write=True) as operation:
            result = transition_decision(
                operation.manager,
                operation.context,
                workspace_id,
                record_id,
                action,
                expected_version(
                    request, if_match, command.expected_version if command else None
                ),
                command.reason if command else None,
            )
        set_etag(response, result["version"])
        return result

    router.add_api_route(
        _DECISION + f"/actions/{action}",
        change,
        methods=["POST"],
        operation_id=name,
    )


_transition("accept", "accept_decision")
_transition("reject", "reject_decision")
_transition("reopen", "reopen_decision_proposal")


@router.post(_DECISION + "/actions/correct", operation_id="correct_decision_record")
def correct_decision(
    workspace_id: UUID,
    record_id: UUID,
    command: PatchInput[DecisionCorrection],
    caller: Caller,
    request: Request,
    response: Response,
    if_match: VERSION_HEADER = None,
) -> schema.KnowledgeRecord:
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        result = operation.manager.correct_decision_record(
            workspace_id,
            record_id,
            command.patch,
            expected_version(request, if_match, command.expected_version),
            operation.context,
        )
    set_etag(response, result.version)
    return export_knowledge_record(result)


@router.post(_DECISION + "/actions/supersede", operation_id="supersede_decision")
def supersede_decision(
    workspace_id: UUID,
    record_id: UUID,
    command: DecisionSupersession,
    caller: Caller,
    request: Request,
    if_match: VERSION_HEADER = None,
) -> schema.DecisionSupersessionResult:
    """Replace a decision atomically using the current version of both records."""
    with caller.workspace(workspace_id, WRITE, write=True) as operation:
        return export_decision_supersession(
            operation.manager.supersede_decision(
                workspace_id,
                record_id,
                command.replacement_decision_id,
                expected_version(request, if_match, command.expected_version),
                command.expected_replacement_version,
                operation.context,
                reason=command.reason,
            )
        )


@router.get(
    _DECISION + "/accepted-snapshot", operation_id="get_accepted_decision_snapshot"
)
def accepted_snapshot(
    workspace_id: UUID, record_id: UUID, caller: Caller
) -> schema.AcceptedDecisionSnapshot:
    with caller.workspace(workspace_id, HISTORY) as operation:
        return export_accepted_decision_snapshot(
            operation.manager.get_accepted_decision_snapshot(workspace_id, record_id)
        )


@router.get(_DECISION + "/revisions", operation_id="list_decision_revisions")
def list_decision_revisions(
    workspace_id: UUID,
    record_id: UUID,
    caller: Caller,
    limit: _Limit = None,
    offset: _Offset = 0,
) -> DecisionRevisionPage:
    with caller.workspace(workspace_id, HISTORY) as operation:
        page = operation.manager.list_decision_revisions(
            workspace_id,
            record_id,
            {"limit": caller.page_size(limit), "offset": offset},
        )
        return _REVISIONS.validate_python(page_document(page, export_decision_revision))


@router.get(
    _DECISION + "/revisions/{content_revision}", operation_id="get_decision_revision"
)
def decision_revision(
    workspace_id: UUID,
    record_id: UUID,
    content_revision: Version,
    caller: Caller,
) -> schema.DecisionRevision:
    with caller.workspace(workspace_id, HISTORY) as operation:
        return export_decision_revision(
            operation.manager.get_decision_revision(
                workspace_id, record_id, content_revision
            )
        )
