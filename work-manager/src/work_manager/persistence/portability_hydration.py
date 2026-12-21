from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import DateTime, Table, Uuid, insert, select, update
from sqlalchemy.orm import Session

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.history_links import typed_ref
from work_manager.core.productivity import PRODUCTIVITY_KINDS
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind
from work_manager.persistence.discovery_models import LabelLinkRow, LabelRow
from work_manager.persistence.history_models import HistoryOperationRow, RevisionRow
from work_manager.persistence.knowledge_models import DecisionRevisionRow, KnowledgeRow
from work_manager.persistence.models import (
    ActivityRow,
    ActorRow,
    AssignmentRow,
    Base,
    CollectionRow,
    DefaultsRow,
    ExternalIdentityRow,
    MembershipRow,
    RelationshipRow,
    StatusRow,
    StatusTransitionRow,
    WorkBlockerRow,
    WorkItemRow,
    WorkspaceLifecycleRow,
    WorkspaceRow,
    WorkTypeRow,
)
from work_manager.persistence.outcome_models import (
    AcceptanceRow,
    AssessmentCriterionRow,
    AssessmentEvidenceRow,
    AssessmentRow,
    BaselineCriterionRow,
    BaselineRow,
    CriterionRow,
    EvidenceAssociationRow,
    EvidenceCriterionRow,
    EvidenceRow,
    WorkResultRow,
)
from work_manager.persistence.productivity_models import ProductivityRow

_ORDER: dict[str, type[Base]] = {
    "workspaces": WorkspaceRow,
    "actors": ActorRow,
    "actor_external_identities": ExternalIdentityRow,
    "work_types": WorkTypeRow,
    "statuses": StatusRow,
    "status_transitions": StatusTransitionRow,
    "workspace_defaults": DefaultsRow,
    "lifecycle_configurations": WorkspaceLifecycleRow,
    "work_items": WorkItemRow,
    "collections": CollectionRow,
    "memberships": MembershipRow,
    "knowledge_records": KnowledgeRow,
    "decision_revisions": DecisionRevisionRow,
    "relationships": RelationshipRow,
    "work_blockers": WorkBlockerRow,
    "assignments": AssignmentRow,
    "labels": LabelRow,
    "label_links": LabelLinkRow,
    "acceptance_criteria": CriterionRow,
    "work_definition_baselines": BaselineRow,
    "work_results": WorkResultRow,
    "evidence": EvidenceRow,
    "evidence_associations": EvidenceAssociationRow,
    "criterion_assessments": AssessmentRow,
    "outcome_assessments": AssessmentRow,
    "outcome_acceptances": AcceptanceRow,
    "productivity_records": ProductivityRow,
    "history_operations": HistoryOperationRow,
    "revisions": RevisionRow,
    "activity_events": ActivityRow,
}


def scoped_identity_collisions(
    session: Session, scope: UUID, identities: dict[str, tuple[UUID, ...]]
) -> frozenset[tuple[str, str]]:
    conflicts: set[tuple[str, str]] = set()
    for family, identifiers in identities.items():
        model = _ORDER.get(family)
        if model is None:
            continue
        table = cast(Table, model.__table__)
        identifier, workspace = (
            table.columns.get("id"),
            table.columns.get("workspace_id"),
        )
        if identifier is None or workspace is None:
            continue
        for offset in range(0, len(identifiers), 500):
            found = session.scalars(
                select(identifier).where(
                    identifier.in_(identifiers[offset : offset + 500]),
                    workspace != scope,
                )
            )
            conflicts.update((family, str(value)) for value in found)
    return frozenset(conflicts)


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _array(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _write(session: Session, model: type[Base], record: JsonObject) -> None:
    table = cast(Table, model.__table__)
    params: dict[str, object] = {}
    for key, value in record.items():
        column = table.columns.get(key)
        if column is None or column.computed is not None:
            continue
        if isinstance(value, str) and isinstance(column.type, Uuid):
            params[key] = UUID(value)
        elif isinstance(value, str) and isinstance(column.type, DateTime):
            at = datetime.fromisoformat(value)
            if at.utcoffset() is None:
                raise ValueError("Portable timestamps must specify a timezone")
            params[key] = at.astimezone(UTC)
        else:
            params[key] = value
    session.execute(insert(table).values(params))


_DECISION_FIELDS = {
    "accepted_by",
    "accepted_at",
    "accepted_content_revision",
    "rejected_by",
    "rejected_at",
    "rejection_reason",
    "decision_type",
}
_ASSUMPTION_FIELDS = {
    "assessment",
    "assessed_by",
    "assessed_at",
    "assessment_reason",
    "review_at",
}


def _knowledge(row: JsonObject) -> JsonObject:
    scope, details = _object(row.get("scope")), _object(row.get("details"))
    knowledge_kind = row["kind"]
    scope_kind = scope["kind"]
    record: JsonObject = {
        **row,
        "body": row.get("content", ""),
        "scope_kind": scope_kind,
        "work_item_id": scope.get("resource_id") if scope_kind == "work_item" else None,
        "collection_id": scope.get("resource_id")
        if scope_kind == "collection"
        else None,
        "external_scope": scope.get("reference"),
        "details": {
            key: value
            for key, value in details.items()
            if key not in _DECISION_FIELDS | _ASSUMPTION_FIELDS | {"status"}
        },
        "decision_status": details.get("status")
        if knowledge_kind == "decision"
        else None,
        "risk_status": details.get("status") if knowledge_kind == "risk" else None,
    }
    record.update(
        {key: details.get(key) for key in _DECISION_FIELDS | _ASSUMPTION_FIELDS}
    )
    provenance = _object(row.get("provenance"))
    for key in ("source_work_item_id", "source_actor_id", "source_knowledge_record_id"):
        record[key] = provenance.get(key)
    return record


def _work(row: JsonObject) -> JsonObject:
    provenance = _object(row.get("provenance"))
    deferral = _object(row.get("deferral"))
    progress = _object(row.get("progress"))
    return {
        **row,
        **_object(row.get("planning")),
        "origin": provenance.get("origin", "manual"),
        "source_work_item_id": provenance.get("source_work_item_id"),
        "source_actor_id": provenance.get("source_actor_id"),
        "work_references": row.get("references", []),
        "deferred_at": deferral.get("deferred_at"),
        "deferred_by": deferral.get("deferred_by"),
        "deferral_reason": deferral.get("reason"),
        "deferral_review_at": deferral.get("review_at"),
        "progress_percent": progress.get("percent"),
        "progress_reported_at": progress.get("reported_at"),
        "progress_reported_by": progress.get("reported_by"),
        "progress_note": progress.get("note"),
    }


def _reference(row: JsonObject, key: str = "target") -> JsonObject:
    reference = typed_ref(row.get(key))
    if reference is None:
        raise ValueError("Expected a typed resource reference")
    return {f"{key}_id": str(reference.id), f"{key}_kind": reference.kind.value}


def _activity(row: JsonObject) -> JsonObject:
    target = typed_ref(row.get("target"))
    if target is None:
        raise ValueError("Expected an activity target")
    resource_key = (
        "productivity" if target.kind in PRODUCTIVITY_KINDS else target.kind.value
    )
    fields: JsonObject = (
        {}
        if target.kind is ResourceKind.WORKSPACE
        else {f"target_{resource_key}_id": str(target.id)}
    )
    return {
        **row,
        **_reference(row),
        **fields,
        "history_details": {
            "field_changes": row.get("field_changes", []),
            "revisions": row.get("revisions", []),
        }
        if row.get("operation_id") is not None
        else None,
        "history_correction": row.get("correction", False),
    }


def _normalize(family: str, row: JsonObject) -> JsonObject:
    if family == "work_items":
        return _work(row)
    if family == "knowledge_records":
        return _knowledge(row)
    if family == "lifecycle_configurations":
        return {**row, **_object(row.get("defaults")), "mode": row["transition_mode"]}
    if family == "relationships":
        return {**row, **_reference(row, "source"), **_reference(row)}
    if family == "label_links":
        target = _reference(row)
        column = (
            "target_work_item_id"
            if target["target_kind"] == "work_item"
            else "target_knowledge_id"
        )
        return {**row, **target, column: target["target_id"]}
    if family == "work_definition_baselines":
        definition = _object(row.get("definition"))
        return {
            **row,
            **definition,
            "reference_data": definition.get("references", []),
            "criteria_count": len(_array(row.get("criteria"))),
        }
    if family in {"work_results", "evidence"}:
        return {**row, "reference_data": row.get("references", [])}
    if family == "evidence_associations":
        return {**row, "criteria_count": len(_array(row.get("criterion_ids")))}
    if family in {"criterion_assessments", "outcome_assessments"}:
        return {
            **row,
            "kind": "criterion" if family == "criterion_assessments" else "outcome",
            "summary": row.get("summary", ""),
            "criteria_count": len(_array(row.get("criterion_assessment_ids"))),
            "evidence_count": len(_array(row.get("evidence_association_ids"))),
        }
    if family == "productivity_records":
        parent = _object(row.get("parent"))
        return {
            **row,
            "parent_kind": parent.get("kind"),
            "parent_id": parent.get("id"),
            "parent_revision_kind": "domain_baseline"
            if row.get("parent_revision") is not None
            else None,
        }
    if family == "revisions":
        return {**row, **_reference(row), "snapshot_source": "inline"}
    if family == "activity_events":
        return _activity(row)
    return row


def _write_links(session: Session, family: str, row: JsonObject) -> None:
    if family not in {
        "work_definition_baselines",
        "evidence_associations",
        "criterion_assessments",
        "outcome_assessments",
    }:
        return
    scope: JsonObject = {
        name: row[name]
        for name in ("workspace_id", "work_item_id", "definition_revision")
    }
    if family == "work_definition_baselines":
        for criterion in _array(row.get("criteria")):
            _write(session, BaselineCriterionRow, {**scope, **_object(criterion)})
    elif family == "evidence_associations":
        for criterion in _array(row.get("criterion_ids")):
            _write(
                session,
                EvidenceCriterionRow,
                {**scope, "association_id": row["id"], "criterion_id": criterion},
            )
    else:
        for association in _array(row.get("evidence_association_ids")):
            _write(
                session,
                AssessmentEvidenceRow,
                {**scope, "assessment_id": row["id"], "association_id": association},
            )
        for assessment in _array(row.get("criterion_assessment_ids")):
            _write(
                session,
                AssessmentCriterionRow,
                {
                    **scope,
                    "assessment_id": row["id"],
                    "criterion_assessment_id": assessment,
                },
            )


def hydrate_workspace(session: Session, resources: dict[str, list[JsonObject]]) -> None:
    unknown = resources.keys() - _ORDER.keys()
    if any(resources[name] for name in unknown):
        raise WorkManagerError(
            ErrorCode.IMPORT_MODE_UNSUPPORTED,
            "Package contains a family without a hydration adapter",
        )
    session.connection().exec_driver_sql("PRAGMA defer_foreign_keys = ON")
    staged_work = {
        (str(row["workspace_id"]), str(row["id"])): row["definition_revision"]
        for row in resources.get("work_items", [])
    }
    superseded: list[tuple[UUID, UUID]] = []
    for family, model in _ORDER.items():
        rows = resources.get(family, [])
        if family == "work_results":
            rows = sorted(
                rows,
                key=lambda row: (str(row["work_item_id"]), int(str(row["sequence"]))),
            )
        for row in rows:
            record = _normalize(family, row)
            if family == "work_definition_baselines":
                identity = (str(row["workspace_id"]), str(row["work_item_id"]))
                if identity in staged_work:
                    _stage_work_revision(
                        session, identity, int(str(row["definition_revision"]))
                    )
            if (
                family == "knowledge_records"
                and record.get("decision_status") == "superseded"
            ):
                superseded.append(
                    (UUID(str(row["workspace_id"])), UUID(str(row["id"])))
                )
                record["decision_status"] = "accepted"
            _write(session, model, record)
            _write_links(session, family, row)
        if family == "work_definition_baselines":
            for identity, revision in staged_work.items():
                _stage_work_revision(session, identity, int(str(revision)))
        if family == "relationships":
            for scope, identifier in superseded:
                session.execute(
                    update(KnowledgeRow)
                    .where(
                        KnowledgeRow.workspace_id == scope,
                        KnowledgeRow.id == identifier,
                    )
                    .values(decision_status="superseded")
                )
    check = session.connection().exec_driver_sql("PRAGMA foreign_key_check").first()
    if check is not None:
        raise WorkManagerError(
            ErrorCode.IMPORT_TRANSACTION_FAILED,
            "Hydrated resources contain an invalid reference",
        )


def _stage_work_revision(
    session: Session, identity: tuple[str, str], revision: int
) -> None:
    scope, identifier = map(UUID, identity)
    session.execute(
        update(WorkItemRow)
        .where(
            WorkItemRow.workspace_id == scope,
            WorkItemRow.id == identifier,
            WorkItemRow.definition_revision != revision,
        )
        .values(definition_revision=revision)
    )
