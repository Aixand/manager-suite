from dataclasses import replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import record_activity, write_conflict
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.knowledge.queries import KnowledgeQuery
from work_manager.application.knowledge.validation import (
    KnowledgeQueryInput,
    to_knowledge_details,
)
from work_manager.application.ports import (
    ActivityStore,
    KnowledgeMutationStore,
    KnowledgeStore,
    WorkRepository,
)
from work_manager.application.queries import SortDirection, SortField, Visibility
from work_manager.application.reference_validation import (
    checked_reference,
    reference_key,
)
from work_manager.application.validation import CallerContext, to_references, validate
from work_manager.core.knowledge import (
    AssumptionAssessment,
    AssumptionDetails,
    DecisionDetails,
    DecisionRevision,
    DecisionStatus,
    DecisionType,
    KnowledgeDetails,
    KnowledgeKind,
    KnowledgeRecord,
    KnowledgeScope,
    RiskDetails,
    RiskStatus,
    ScopeKind,
)
from work_manager.core.knowledge_documents import (
    detail_content,
    knowledge_content,
    knowledge_document,
)
from work_manager.core.shared import ActivityType, JsonObject, ResourceKind, ResourceRef

_QUERY = TypeAdapter(KnowledgeQueryInput)


def knowledge_query(data: object) -> KnowledgeQuery:
    q = validate(_QUERY, {} if data is None else data)
    for bounds in (
        ("created_from", "created_to"),
        ("updated_from", "updated_to"),
        ("review_from", "review_to"),
    ):
        lower, upper = bounds
        # Keep range validation alongside the typed query assembly.
        start = q.get(lower)
        end = q.get(upper)
        if isinstance(start, datetime) and isinstance(end, datetime) and start > end:
            raise WorkManagerError(
                ErrorCode.INVALID_TIME_WINDOW, "Invalid knowledge date range"
            )
    return KnowledgeQuery(
        kind=KnowledgeKind(q["kind"]) if "kind" in q else None,
        decision_type=DecisionType(q["decision_type"])
        if "decision_type" in q
        else None,
        decision_status=DecisionStatus(q["decision_status"])
        if "decision_status" in q
        else None,
        scope_kind=ScopeKind(q["scope_kind"]) if "scope_kind" in q else None,
        scope_resource_id=q.get("scope_resource_id"),
        scope_reference=checked_reference(to_references([q["scope_reference"]])[0])
        if "scope_reference" in q
        else None,
        related_work_item_id=q.get("related_work_item_id"),
        source_work_item_id=q.get("source_work_item_id"),
        related_knowledge_id=q.get("related_knowledge_id"),
        created_by=q.get("created_by"),
        created_from=q.get("created_from"),
        created_to=q.get("created_to"),
        updated_from=q.get("updated_from"),
        updated_to=q.get("updated_to"),
        assessment=AssumptionAssessment(q["assessment"]) if "assessment" in q else None,
        risk_status=RiskStatus(q["risk_status"]) if "risk_status" in q else None,
        review_from=q.get("review_from"),
        review_to=q.get("review_to"),
        archive_state=Visibility(q.get("archive_state", "active")),
        deletion_state=Visibility(q.get("deletion_state", "active")),
        title=q.get("title"),
        text=q.get("text"),
        sort=SortField(q.get("sort", "created_at")),
        direction=SortDirection(q.get("direction", "desc")),
        limit=q.get("limit", 50),
        offset=q.get("offset", 0),
    )


def require_knowledge(
    repo: KnowledgeStore,
    scope: UUID,
    identifier: UUID,
    kind: KnowledgeKind | None = None,
) -> KnowledgeRecord:
    record = repo.get_knowledge(scope, identifier)
    if record is None or (kind is not None and record.kind is not kind):
        raise WorkManagerError(
            ErrorCode.KNOWLEDGE_RECORD_NOT_FOUND,
            "Knowledge record was not found in this workspace",
            {"record_id": str(identifier)},
        )
    return record


def require_visible(
    record: KnowledgeRecord,
    *,
    include_archived: bool = False,
    include_deleted: bool = False,
) -> KnowledgeRecord:
    if (record.deleted_at is not None and not include_deleted) or (
        record.archived_at is not None and not include_archived
    ):
        raise WorkManagerError(
            ErrorCode.KNOWLEDGE_RECORD_NOT_FOUND,
            "Knowledge record is unavailable",
            {"record_id": str(record.id)},
        )
    return record


def require_available(record: KnowledgeRecord) -> None:
    if record.deleted_at is not None:
        raise WorkManagerError(
            ErrorCode.RESOURCE_DELETED, "Knowledge record is deleted"
        )
    if record.archived_at is not None:
        raise WorkManagerError(
            ErrorCode.RESOURCE_ARCHIVED, "Knowledge record is archived"
        )


def validate_scope(
    repo: WorkRepository, workspace: UUID, value: KnowledgeScope
) -> KnowledgeScope:
    if value.kind is ScopeKind.WORKSPACE and value.resource_id in {None, workspace}:
        return KnowledgeScope()
    if value.kind is ScopeKind.EXTERNAL_RESOURCE and value.reference is not None:
        return replace(value, reference=checked_reference(value.reference))
    if value.resource_id is not None:
        if value.kind is ScopeKind.WORK_ITEM:
            work = repo.get_work_item(workspace, value.resource_id)
            if work is not None:
                from work_manager.application.organization.rules import require_active

                require_active(repo, ResourceKind.WORK_ITEM, work)
                return value
        elif value.kind is ScopeKind.COLLECTION:
            collection = repo.get_collection(workspace, value.resource_id)
            if collection is not None:
                from work_manager.application.organization.rules import require_active

                require_active(repo, ResourceKind.COLLECTION, collection)
                return value
    raise WorkManagerError(
        ErrorCode.INVALID_KNOWLEDGE_SCOPE,
        "Knowledge scope must identify an available resource in this workspace",
        {"scope_kind": value.kind.value},
    )


def scope_identity(value: KnowledgeScope) -> tuple[ScopeKind, object]:
    reference = value.reference
    return value.kind, reference_key(
        reference
    ) if reference is not None else value.resource_id


def decision_details(record: KnowledgeRecord) -> DecisionDetails:
    if not isinstance(record.details, DecisionDetails):
        raise WorkManagerError(
            ErrorCode.INVALID_KNOWLEDGE_DETAILS, "A decision is required"
        )
    return record.details


def merged_details(
    record: KnowledgeRecord, patch: dict[str, object]
) -> KnowledgeDetails:
    result = to_knowledge_details(
        record.kind, {**detail_content(record.details), **patch}
    )
    if isinstance(result, DecisionDetails):
        state = decision_details(record)
        return replace(
            result,
            status=state.status,
            accepted_by=state.accepted_by,
            accepted_at=state.accepted_at,
            accepted_content_revision=state.accepted_content_revision,
            rejected_at=state.rejected_at,
            rejected_by=state.rejected_by,
            rejection_reason=state.rejection_reason,
        )
    if isinstance(result, AssumptionDetails) and isinstance(
        record.details, AssumptionDetails
    ):
        return replace(
            result,
            assessment=record.details.assessment,
            assessed_by=record.details.assessed_by,
            assessed_at=record.details.assessed_at,
            assessment_reason=record.details.assessment_reason,
        )
    if isinstance(result, RiskDetails) and isinstance(record.details, RiskDetails):
        return replace(result, status=record.details.status)
    return result


def persist_revision(
    repo: KnowledgeStore, record: KnowledgeRecord, actor: UUID, context: CallerContext
) -> DecisionRevision:
    revision = DecisionRevision(
        record.workspace_id,
        record.id,
        record.content_revision,
        actor,
        record.updated_at,
        knowledge_content(record),
        context.get("reason"),
    )
    repo.add_decision_revision(revision)
    return revision


def record_knowledge_activity(
    repo: ActivityStore,
    before: KnowledgeRecord | None,
    after: KnowledgeRecord,
    actor: UUID,
    event: ActivityType,
    context: CallerContext,
    *,
    extra: JsonObject | None = None,
    restored_from_revision_id: UUID | None = None,
    correction: bool = False,
) -> None:
    record_activity(
        repo,
        after.workspace_id,
        actor,
        ResourceRef(ResourceKind.KNOWLEDGE_RECORD, after.id),
        event,
        knowledge_document(before) if before is not None else {},
        knowledge_document(after),
        context,
        extra_changes=extra,
        occurred_at=after.updated_at,
        restored_from_revision_id=restored_from_revision_id,
        correction=correction,
    )


def save_knowledge(
    repo: KnowledgeMutationStore,
    before: KnowledgeRecord,
    after: KnowledgeRecord,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
    at: datetime,
    *,
    correction: bool = False,
    extra: JsonObject | None = None,
    restored_from_revision_id: UUID | None = None,
) -> KnowledgeRecord:
    if before == after:
        return before
    material = validate_knowledge_content_change(before, after, correction=correction)
    updated = replace(
        after,
        updated_at=at,
        version=before.version + 1,
        content_revision=before.content_revision + int(material),
    )
    if not repo.save_knowledge(updated, before.version):
        raise write_conflict(before.version)
    if material and updated.kind is KnowledgeKind.DECISION:
        persist_revision(repo, updated, actor, ctx)
    record_knowledge_activity(
        repo,
        before,
        updated,
        actor,
        event,
        ctx,
        extra=extra,
        restored_from_revision_id=restored_from_revision_id,
        correction=correction,
    )
    return updated


def validate_knowledge_content_change(
    before: KnowledgeRecord, after: KnowledgeRecord, *, correction: bool = False
) -> bool:
    material = knowledge_content(before) != knowledge_content(after) and not correction
    if material and isinstance(before.details, DecisionDetails):
        if before.details.status.adopted:
            raise WorkManagerError(
                ErrorCode.ACCEPTED_DECISION_IMMUTABLE,
                "Create a replacement decision to change adopted content or scope",
            )
        if before.details.status is DecisionStatus.REJECTED:
            raise WorkManagerError(
                ErrorCode.INVALID_DECISION_TRANSITION,
                "Reopen the rejected proposal before editing content",
            )
    return material
