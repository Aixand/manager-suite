import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from work_manager.application.discovery.reader import pinned_reader
from work_manager.application.discovery.redaction import (
    redact_context,
    redact_history_changes,
)
from work_manager.application.documentation.resources import (
    documentation_view,
    inline,
    markdown_export,
)
from work_manager.application.outcomes.evaluation import assessment_applicability
from work_manager.application.outcomes.queries import AssessmentQuery, EvidenceQuery
from work_manager.application.outcomes.records import evidence_applicability
from work_manager.application.outcomes.views import work_outcome_state
from work_manager.application.ports import Storage
from work_manager.application.queries import PageQuery
from work_manager.application.validation import CallerContext, validate
from work_manager.application.visibility import ID, LIMIT, VisibilityInput
from work_manager.core.documentation import DocumentationExport
from work_manager.core.outcome_documents import structured_document
from work_manager.core.outcomes import CriterionAssessment
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind, ResourceRef

_Report = Literal["traceability", "evidence", "verification", "acceptance", "outcome"]
_CSV_HEADERS = (
    "work_item_id",
    "definition_revision",
    "criterion_id",
    "criterion_revision",
    "criterion",
    "required",
    "evidence_ids",
    "assessment_id",
    "result",
    "applicability",
)


def _csv_field(value: JsonValue) -> str:
    if isinstance(value, list):
        return " | ".join(_csv_field(entry) for entry in value)
    if value is None:
        return ""
    text = str(value)
    if isinstance(value, str) and (
        value[:1] in {"\t", "\r", "\n"} or value.lstrip()[:1] in {"=", "+", "-", "@"}
    ):
        return "'" + text
    return text


def _csv(headers: Sequence[str], rows: Sequence[JsonObject]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(headers)
    writer.writerows([_csv_field(row.get(key)) for key in headers] for row in rows)
    return buffer.getvalue()


def _cell(value: JsonValue) -> str:
    return inline(_csv_field(value)).replace("|", r"\|").replace("<", "&lt;")


def _table(headers: Sequence[str], rows: Sequence[JsonObject]) -> str:
    if not rows:
        return ""
    lines = [
        "| "
        + " | ".join(header.replace("_", " ").capitalize() for header in headers)
        + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines.extend(
        "| " + " | ".join(_cell(row.get(key)) for key in headers) + " |" for row in rows
    )
    return "\n".join(lines)


@dataclass(slots=True)
class TraceabilityDocumentation:
    _storage: Storage

    def export_work_trace(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int = 50,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        scope, identifier, size = (
            validate(ID, workspace_id),
            validate(ID, work_item_id),
            validate(LIMIT, limit),
        )
        target = ResourceRef(ResourceKind.WORK_ITEM, identifier)
        with self._storage.transaction() as repo:
            view = documentation_view(repo, scope, visibility, context)
            document = view.require(target)
            trace = pinned_reader(repo).get_work_trace(
                scope, identifier, {"max_resources": size}
            )
            related = [
                redact_context(view, structured_document(entry))
                for entry in trace.related
                if view.visible(entry.source) and view.visible(entry.link.target)
            ]
            activity: list[JsonObject] = []
            for event in trace.activity.items:
                if view.visible(event.target):
                    activity.append(
                        redact_context(
                            view,
                            {
                                "id": str(event.id),
                                "target": structured_document(event.target),
                                "event_type": event.event_type.value,
                                "occurred_at": event.occurred_at.isoformat(),
                                "actor_id": str(event.actor_id),
                                "operation_id": str(event.operation_id)
                                if event.operation_id
                                else None,
                                "field_changes": [
                                    structured_document(value)
                                    for value in redact_history_changes(
                                        view, event.field_changes
                                    )
                                ],
                            },
                        )
                    )
            rows: list[JsonObject] = []
            for entry in trace.related:
                if view.visible(entry.source) and view.visible(entry.link.target):
                    rows.append(
                        {
                            "source": f"{entry.source.kind}:{entry.source.id}",
                            "relation": entry.link.relation.value,
                            "target": (
                                f"{entry.link.target.kind}:{entry.link.target.id}"
                            ),
                        }
                    )
            return markdown_export(
                f"Work trace — {document.get('title')}",
                target,
                {
                    "root": redact_context(view, structured_document(trace.root)),
                    "related": list[JsonValue](related),
                    "activity": list[JsonValue](activity),
                },
                (
                    (
                        "Historical coverage",
                        "Some recorded history is unavailable."
                        if trace.root.coverage_missing
                        else "",
                    ),
                    (
                        "Recorded relations",
                        _table(("source", "relation", "target"), rows),
                    ),
                    ("Activity", _table(("occurred_at", "event_type", "id"), activity)),
                ),
                truncated=trace.truncated,
            )

    def _evaluation_document(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        report: _Report,
        limit: int,
        visibility: VisibilityInput,
        ctx: CallerContext | None,
    ) -> DocumentationExport:
        scope, identifier, size = (
            validate(ID, workspace_id),
            validate(ID, work_item_id),
            validate(LIMIT, limit),
        )
        target = ResourceRef(ResourceKind.WORK_ITEM, identifier)
        with self._storage.transaction() as repo:
            view = documentation_view(repo, scope, visibility, ctx)
            view.require(target)
            item = repo.get_work_item(scope, identifier)
            assert item is not None
            state = work_outcome_state(repo, item)
            baseline = state.baseline
            assessments = repo.list_assessments(
                scope, AssessmentQuery(work_item_id=identifier, limit=size)
            )
            evidence = repo.list_evidence(
                scope, EvidenceQuery(work_item_id=identifier, limit=size)
            )
            acceptances = repo.list_acceptances(
                scope, identifier, PageQuery(limit=size)
            )
            result = repo.list_work_results(
                scope, identifier, None, PageQuery(limit=size)
            )
            assessment_rows: list[JsonObject] = []
            evaluations: dict[UUID, CriterionAssessment] = {}
            for value in assessments.items:
                evaluated = assessment_applicability(repo, value, baseline)
                assessment_rows.append(
                    redact_context(
                        view,
                        {
                            **structured_document(value),
                            "applicable": evaluated.applicable,
                            "diagnostics": [
                                structured_document(diagnostic)
                                for diagnostic in evaluated.diagnostics
                            ],
                        },
                    )
                )
                if (
                    isinstance(value, CriterionAssessment)
                    and value.criterion_id not in evaluations
                ):
                    evaluations[value.criterion_id] = value
            evidence_rows: list[JsonObject] = []
            for value in evidence.items:
                applicability = evidence_applicability(repo, value, baseline)
                evidence_rows.append(
                    redact_context(
                        view,
                        {
                            **structured_document(value),
                            "applicable": applicability.applicable,
                            "association": structured_document(
                                applicability.association
                            )
                            if applicability.association
                            else None,
                            "diagnostics": [
                                structured_document(diagnostic)
                                for diagnostic in applicability.diagnostics
                            ],
                        },
                    )
                )
            criteria: list[JsonObject] = []
            for criterion in baseline.criteria[:size]:
                value = evaluations.get(criterion.criterion_id)
                evidence_ids = (
                    [
                        str(value_id)
                        for value_id in value.evidence_ids
                        if view.visible(ResourceRef(ResourceKind.EVIDENCE, value_id))
                    ]
                    if value
                    else []
                )
                evidence_ids.extend(
                    str(record["id"])
                    for record in evidence_rows
                    if isinstance(association := record.get("association"), dict)
                    and isinstance(associated := association.get("criterion_ids"), list)
                    and str(criterion.criterion_id) in associated
                )
                applicable = (
                    assessment_applicability(repo, value, baseline).applicable
                    if value
                    else None
                )
                criteria.append(
                    {
                        "work_item_id": str(identifier),
                        "definition_revision": baseline.definition_revision,
                        "criterion_id": str(criterion.criterion_id),
                        "criterion_revision": criterion.criterion_revision,
                        "criterion": criterion.title,
                        "required": criterion.required,
                        "evidence_ids": list[JsonValue](sorted(set(evidence_ids))),
                        "assessment_id": str(value.id) if value else None,
                        "result": value.result.value if value else None,
                        "applicability": "current"
                        if applicable
                        else "stale"
                        if applicable is False
                        else "unassessed",
                    }
                )
            verification = redact_context(view, structured_document(state.verification))
            acceptance = redact_context(view, structured_document(state.acceptance))
            recorded = [
                redact_context(view, structured_document(value))
                for value in acceptances.items
            ]
            result_rows = [
                redact_context(view, structured_document(value))
                for value in result.items
            ]
            data: JsonObject = {
                "baseline": redact_context(view, structured_document(baseline)),
                "traceability": list[JsonValue](criteria),
                "evidence": list[JsonValue](evidence_rows),
                "verification": verification,
                "assessments": list[JsonValue](assessment_rows),
                "acceptance": acceptance,
                "acceptance_history": list[JsonValue](recorded),
                "work_results": list[JsonValue](result_rows),
            }
            headings = {
                "traceability": "Traceability matrix",
                "evidence": "Evidence register",
                "verification": "Verification report",
                "acceptance": "Acceptance report",
                "outcome": "Outcome report",
            }
            evidence_headers = (
                "id",
                "title",
                "definition_revision",
                "status",
                "claim",
                "applicable",
            )
            assessment_headers = (
                "id",
                "definition_revision",
                "criterion_id",
                "result",
                "applicable",
            )
            acceptance_headers = (
                "id",
                "definition_revision",
                "decision",
                "decided_by",
                "decided_at",
                "reason",
            )
            sections = [
                (
                    "Definition baseline",
                    f"Work definition revision `{baseline.definition_revision}`",
                )
            ]
            if report in {"traceability", "verification", "outcome"}:
                sections.append(("Criteria", _table(_CSV_HEADERS[2:], criteria)))
            if report in {"evidence", "traceability", "outcome"}:
                sections.append(
                    ("Recorded evidence", _table(evidence_headers, evidence_rows))
                )
            if report in {"verification", "traceability", "outcome"}:
                sections.extend(
                    (
                        ("Verification", state.verification.status.value),
                        (
                            "Diagnostics",
                            "\n".join(
                                f"- `{value.kind.value}`"
                                for value in state.verification.diagnostics
                            ),
                        ),
                        ("Assessments", _table(assessment_headers, assessment_rows)),
                    )
                )
            if report in {"acceptance", "verification", "outcome"}:
                sections.extend(
                    (
                        (
                            "Current acceptance applicability",
                            state.acceptance.state.value,
                        ),
                        ("Recorded acceptance", _table(acceptance_headers, recorded)),
                        (
                            "Acceptance exception",
                            str(state.acceptance.record.exception.status)
                            if state.acceptance.record
                            and state.acceptance.record.exception
                            else "",
                        ),
                    )
                )
            if report == "outcome":
                sections.append(
                    (
                        "Work results",
                        _table(
                            ("id", "definition_revision", "summary", "reported_at"),
                            result_rows,
                        ),
                    )
                )
            csv_headers, csv_rows = {
                "traceability": (_CSV_HEADERS, criteria),
                "evidence": (evidence_headers, evidence_rows),
                "verification": (assessment_headers, assessment_rows),
                "acceptance": (acceptance_headers, recorded),
            }.get(report, ((), list[JsonObject]()))
            return markdown_export(
                f"{headings[report]} — {item.title.value}",
                target,
                data,
                sections,
                truncated=(
                    len(baseline.criteria) > size
                    or state.verification.diagnostics_truncated
                    or any(
                        page.has_more
                        for page in (assessments, evidence, acceptances, result)
                    )
                ),
                csv=_csv(csv_headers, csv_rows) if csv_headers else None,
            )

    def export_traceability_matrix(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int = 50,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._evaluation_document(
            workspace_id, work_item_id, "traceability", limit, visibility, context
        )

    def export_evidence_register(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int = 50,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._evaluation_document(
            workspace_id, work_item_id, "evidence", limit, visibility, context
        )

    def export_verification_report(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int = 50,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._evaluation_document(
            workspace_id, work_item_id, "verification", limit, visibility, context
        )

    def export_acceptance_report(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int = 50,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._evaluation_document(
            workspace_id, work_item_id, "acceptance", limit, visibility, context
        )

    def render_outcome_markdown(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int = 50,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._evaluation_document(
            workspace_id, work_item_id, "outcome", limit, visibility, context
        )
