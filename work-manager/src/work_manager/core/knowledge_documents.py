from datetime import datetime
from uuid import UUID

from work_manager.core.documents import (
    provenance_document,
    reference_documents,
    timestamp,
)
from work_manager.core.knowledge import (
    AssumptionDetails,
    DecisionDetails,
    FindingDetails,
    KnowledgeDetails,
    KnowledgeRecord,
    KnowledgeScope,
    RiskDetails,
)
from work_manager.core.shared import JsonObject, JsonValue


def _date(value: datetime | None) -> str | None:
    return timestamp(value) if value is not None else None


def _id(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def scope_document(scope: KnowledgeScope) -> JsonObject:
    result: JsonObject = {"kind": scope.kind.value}
    if scope.resource_id is not None:
        result["resource_id"] = str(scope.resource_id)
    if scope.reference is not None:
        result["reference"] = reference_documents((scope.reference,))[0]
    return result


def detail_content(value: KnowledgeDetails) -> JsonObject:
    if isinstance(value, DecisionDetails):
        return {
            "decision_type": value.decision_type.value,
            "context": value.context,
            "decision": value.decision,
            "rationale": value.rationale,
            "alternatives": [
                {
                    "title": alt.title,
                    "description": alt.description,
                    "rationale": alt.rationale,
                }
                for alt in value.alternatives
            ],
            "consequences": {
                "positive": list[JsonValue](value.consequences.positive),
                "negative": list[JsonValue](value.consequences.negative),
                "tradeoffs": list[JsonValue](value.consequences.tradeoffs),
            },
            "constraints": list[JsonValue](value.constraints),
        }
    if isinstance(value, FindingDetails):
        return {
            "observation": value.observation,
            "context": value.context,
            "confidence": value.confidence.value
            if value.confidence is not None
            else None,
            "limitations": value.limitations,
            "implications": value.implications,
        }
    if isinstance(value, AssumptionDetails):
        return {
            "statement": value.statement,
            "basis": value.basis,
            "review_at": _date(value.review_at),
            "implications": value.implications,
        }
    if isinstance(value, RiskDetails):
        return {
            "statement": value.statement,
            "likelihood": value.likelihood.value
            if value.likelihood is not None
            else None,
            "impact": value.impact.value if value.impact is not None else None,
            "mitigation": value.mitigation,
        }
    return {}


def detail_document(value: KnowledgeDetails) -> JsonObject:
    content = detail_content(value)
    if isinstance(value, DecisionDetails):
        content.update(
            status=value.status.value,
            accepted_by=_id(value.accepted_by),
            accepted_at=_date(value.accepted_at),
            accepted_content_revision=value.accepted_content_revision,
            rejected_by=_id(value.rejected_by),
            rejected_at=_date(value.rejected_at),
            rejection_reason=value.rejection_reason,
        )
    if isinstance(value, AssumptionDetails):
        content.update(
            assessment=value.assessment.value,
            assessed_by=_id(value.assessed_by),
            assessed_at=_date(value.assessed_at),
            assessment_reason=value.assessment_reason,
        )
    if isinstance(value, RiskDetails):
        content["status"] = value.status.value
    return content


def knowledge_content(record: KnowledgeRecord) -> JsonObject:
    return {
        "title": record.title.value,
        "summary": record.summary,
        "content": record.content,
        "scope": scope_document(record.scope),
        "references": reference_documents(record.references),
        "details": detail_content(record.details),
    }


def knowledge_document(record: KnowledgeRecord) -> JsonObject:
    result: JsonObject = {
        **knowledge_content(record),
        "id": str(record.id),
        "workspace_id": str(record.workspace_id),
        "kind": record.kind.value,
        "provenance": provenance_document(record.provenance),
        "metadata": record.metadata,
        "created_by": _id(record.created_by),
        "created_at": timestamp(record.created_at),
        "updated_at": timestamp(record.updated_at),
        "archived_at": _date(record.archived_at),
        "deleted_at": _date(record.deleted_at),
        "version": record.version,
        "content_revision": record.content_revision,
    }
    if record.details is None:
        del result["details"]
    else:
        result["details"] = detail_document(record.details)
    return result


def decision_markdown_sections(document: JsonObject) -> tuple[tuple[str, str], ...]:
    details = document.get("details")
    fields: JsonObject = details if isinstance(details, dict) else {}
    consequences = fields.get("consequences")
    consequences = consequences if isinstance(consequences, dict) else {}

    def plain(value: JsonValue) -> str:
        return value if isinstance(value, str) else ""

    def bullets(value: JsonValue) -> str:
        if not isinstance(value, list):
            return ""
        return "\n".join(f"- {item}" for item in value if isinstance(item, str))

    alternatives = fields.get("alternatives")
    lines = (
        "\n".join(
            "- "
            + " — ".join(
                plain(option.get(key))
                for key in ("title", "description", "rationale")
                if option.get(key)
            )
            for option in alternatives
            if isinstance(option, dict)
        )
        if isinstance(alternatives, list)
        else ""
    )
    return (
        ("Summary", plain(document.get("summary"))),
        ("Context", plain(fields.get("context"))),
        ("Decision", plain(fields.get("decision"))),
        ("Rationale", plain(fields.get("rationale"))),
        ("Alternatives", lines),
        ("Positive consequences", bullets(consequences.get("positive"))),
        ("Negative consequences", bullets(consequences.get("negative"))),
        ("Tradeoffs", bullets(consequences.get("tradeoffs"))),
        ("Constraints", bullets(fields.get("constraints"))),
    )
