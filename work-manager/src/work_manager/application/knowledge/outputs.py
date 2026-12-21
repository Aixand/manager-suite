from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.knowledge.results import (
    ApplicableKnowledge,
    KnowledgeContext,
    KnowledgeSummary,
    WorkKnowledgeContext,
)
from work_manager.application.outputs import (
    export_activity,
    export_relationship,
    export_work_item,
    page_document,
)
from work_manager.application.validation import validate
from work_manager.core.documents import reference_documents, timestamp
from work_manager.core.knowledge import (
    AcceptedDecisionSnapshot,
    DecisionRevision,
    KnowledgeRecord,
)
from work_manager.core.knowledge_documents import knowledge_document
from work_manager.core.relationships import RelatedWork
from work_manager.core.shared import JsonObject
from work_manager.core.work import ExternalReference

_RECORD = TypeAdapter(schema.KnowledgeRecord)
_REVISION = TypeAdapter(schema.DecisionRevision)
_SNAPSHOT = TypeAdapter(schema.AcceptedDecisionSnapshot)
_APPLICABLE = TypeAdapter(schema.ApplicableKnowledge)
_CONTEXT = TypeAdapter(schema.KnowledgeContext)
_WORK_CONTEXT = TypeAdapter(schema.WorkKnowledgeContext)
_SUMMARY = TypeAdapter(schema.KnowledgeSummary)


def _id(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def _reference(value: ExternalReference) -> object:
    return reference_documents((value,))[0]


def export_knowledge_record(value: KnowledgeRecord) -> schema.KnowledgeRecord:
    return validate(_RECORD, knowledge_document(value))


def export_decision_revision(value: DecisionRevision) -> schema.DecisionRevision:
    return validate(
        _REVISION,
        {
            "workspace_id": str(value.workspace_id),
            "record_id": str(value.record_id),
            "content_revision": value.content_revision,
            "recorded_by": str(value.recorded_by),
            "recorded_at": timestamp(value.recorded_at),
            "snapshot": value.snapshot,
            "reason": value.reason,
        },
    )


def export_accepted_decision_snapshot(
    value: AcceptedDecisionSnapshot,
) -> schema.AcceptedDecisionSnapshot:
    return validate(
        _SNAPSHOT,
        {
            "revision": export_decision_revision(value.revision),
            "accepted_by": str(value.accepted_by),
            "accepted_at": timestamp(value.accepted_at),
        },
    )


def export_applicable_knowledge(
    value: ApplicableKnowledge,
) -> schema.ApplicableKnowledge:
    reasons: list[JsonObject] = [
        {
            "kind": reason.kind.value,
            "resource_id": _id(reason.resource_id),
            "distance": reason.distance,
            "relationship_id": _id(reason.relationship_id),
            "relationship_kind": reason.relationship_kind.value
            if reason.relationship_kind is not None
            else None,
            "direct": reason.direct,
        }
        for reason in value.applicability_reasons
    ]
    return validate(
        _APPLICABLE,
        {
            "record": export_knowledge_record(value.record),
            "applicability_reasons": reasons,
            "directly_associated": value.directly_associated,
            "scope_distance": value.scope_distance,
            "reasons_truncated": value.reasons_truncated,
        },
    )


def _related_work(value: RelatedWork) -> schema.KnowledgeRelatedWork:
    return {
        "relationship": export_relationship(value.relationship),
        "work_item": export_work_item(value.work_item),
    }


def export_knowledge_context(value: KnowledgeContext) -> schema.KnowledgeContext:
    return validate(
        _CONTEXT,
        {
            "record": export_knowledge_record(value.record),
            "relationships": page_document(value.relationships, export_relationship),
            "related_work": page_document(value.related_work, _related_work),
            "scoped_work": export_work_item(value.scoped_work)
            if value.scoped_work is not None
            else None,
            "source_work": export_work_item(value.source_work)
            if value.source_work is not None
            else None,
            "current_decision": export_knowledge_record(value.current_decision)
            if value.current_decision is not None
            else None,
            "references": page_document(value.references, _reference),
            "recent_activity": page_document(value.recent_activity, export_activity),
            "truncated": value.truncated,
        },
    )


def export_work_knowledge_context(
    value: WorkKnowledgeContext,
) -> schema.WorkKnowledgeContext:
    return validate(
        _WORK_CONTEXT,
        {
            "work_item": export_work_item(value.work_item),
            "directly_associated_records": page_document(
                value.directly_associated_records, export_applicable_knowledge
            ),
            "applicable_decisions": page_document(
                value.applicable_decisions, export_applicable_knowledge
            ),
            "findings": page_document(value.findings, export_applicable_knowledge),
            "documents": page_document(value.documents, export_applicable_knowledge),
            "assumptions": page_document(
                value.assumptions, export_applicable_knowledge
            ),
            "risks": page_document(value.risks, export_applicable_knowledge),
            "notes": page_document(value.notes, export_applicable_knowledge),
            "references": page_document(value.references, _reference),
            "historical_decisions": page_document(
                value.historical_decisions, export_applicable_knowledge
            ),
            "truncated": value.truncated,
        },
    )


def export_knowledge_summary(value: KnowledgeSummary) -> schema.KnowledgeSummary:
    return validate(
        _SUMMARY,
        {
            "total": value.total,
            "by_kind": {kind.value: count for kind, count in value.by_kind.items()},
            "decisions_by_status": {
                status.value: count
                for status, count in value.decisions_by_status.items()
            },
            "assumptions_by_assessment": {
                state.value: count
                for state, count in value.assumptions_by_assessment.items()
            },
            "risks_by_status": {
                status.value: count for status, count in value.risks_by_status.items()
            },
        },
    )
