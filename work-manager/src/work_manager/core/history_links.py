from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from work_manager.core.shared import JsonObject, JsonValue, ResourceKind, ResourceRef


class HistoryRelation(StrEnum):
    DIRECT = "direct"
    STRUCTURAL_CHILD = "structural_child"
    STRUCTURAL_PARENT = "structural_parent"
    PROVENANCE = "provenance"
    DERIVED_WORK = "derived_work"
    MEMBERSHIP = "membership"
    COLLECTION_MEMBER = "collection_member"
    KNOWLEDGE_SCOPE = "knowledge_scope"
    RELATED_KNOWLEDGE = "related_knowledge"
    RELATIONSHIP = "relationship"
    RELATIONSHIP_ENDPOINT = "relationship_endpoint"
    ASSIGNMENT = "assignment"
    CRITERION = "criterion"
    RESULT = "result"
    EVIDENCE = "evidence"
    ASSESSMENT = "assessment"
    ACCEPTANCE = "acceptance"
    BLOCKER = "blocker"
    ACTOR = "actor"
    ASSOCIATED_WORK = "associated_work"
    SUPERSEDES = "supersedes"
    AFFECTED_RESOURCE = "affected_resource"


@dataclass(frozen=True, slots=True)
class HistoryLink:
    target: ResourceRef
    relation: HistoryRelation


@dataclass(frozen=True, slots=True)
class RecordedDocument:
    target: ResourceRef
    recorded_at: datetime
    snapshot: JsonObject


def ref_for(kind: ResourceKind, value: JsonValue) -> ResourceRef | None:
    if not isinstance(value, str):
        return None
    try:
        return ResourceRef(kind, UUID(value))
    except ValueError:
        return None


def typed_ref(value: JsonValue) -> ResourceRef | None:
    if not isinstance(value, dict):
        return None
    try:
        return ref_for(ResourceKind(str(value.get("kind"))), value.get("id"))
    except ValueError:
        return None


def document_links(
    target: ResourceRef, snapshot: JsonObject
) -> tuple[HistoryLink, ...]:
    related: list[HistoryLink] = []

    def add(field: str, kind: ResourceKind, relation: HistoryRelation) -> None:
        if (ref := ref_for(kind, snapshot.get(field))) is not None:
            related.append(HistoryLink(ref, relation))

    origin = snapshot.get("provenance")
    if isinstance(origin, dict):
        for kind, field in (
            (ResourceKind.WORK_ITEM, "source_work_item_id"),
            (ResourceKind.KNOWLEDGE_RECORD, "source_knowledge_record_id"),
            (ResourceKind.ACTOR, "source_actor_id"),
            (ResourceKind.WORK_TEMPLATE, "source_template_id"),
            (ResourceKind.RECURRENCE, "recurrence_id"),
            (ResourceKind.RECURRENCE_OCCURRENCE, "recurrence_occurrence_id"),
        ):
            if (ref := ref_for(kind, origin.get(field))) is not None:
                related.append(HistoryLink(ref, HistoryRelation.PROVENANCE))
    add("parent_id", ResourceKind.WORK_ITEM, HistoryRelation.STRUCTURAL_PARENT)
    add(
        "parent_collection_id",
        ResourceKind.COLLECTION,
        HistoryRelation.STRUCTURAL_PARENT,
    )
    add("work_item_id", ResourceKind.WORK_ITEM, HistoryRelation.ASSOCIATED_WORK)
    add("collection_id", ResourceKind.COLLECTION, HistoryRelation.MEMBERSHIP)
    add("actor_id", ResourceKind.ACTOR, HistoryRelation.ACTOR)
    add("source_actor_id", ResourceKind.ACTOR, HistoryRelation.PROVENANCE)
    add("work_result_id", ResourceKind.WORK_RESULT, HistoryRelation.RESULT)
    add("criterion_id", ResourceKind.ACCEPTANCE_CRITERION, HistoryRelation.CRITERION)
    add(
        "outcome_assessment_id",
        ResourceKind.OUTCOME_ASSESSMENT,
        HistoryRelation.ASSESSMENT,
    )
    add(
        "previous_acceptance_id",
        ResourceKind.OUTCOME_ACCEPTANCE,
        HistoryRelation.ACCEPTANCE,
    )
    add("supersedes_id", ResourceKind.WORK_RESULT, HistoryRelation.SUPERSEDES)
    add("replaces_evidence_id", ResourceKind.EVIDENCE, HistoryRelation.SUPERSEDES)
    add(
        "delegated_from_assignment_id",
        ResourceKind.ASSIGNMENT,
        HistoryRelation.ASSIGNMENT,
    )
    for field, kind, relation in (
        ("evidence_ids", ResourceKind.EVIDENCE, HistoryRelation.EVIDENCE),
        ("supporting_evidence_ids", ResourceKind.EVIDENCE, HistoryRelation.EVIDENCE),
        ("supporting_result_ids", ResourceKind.WORK_RESULT, HistoryRelation.RESULT),
        (
            "criterion_assessment_ids",
            ResourceKind.CRITERION_ASSESSMENT,
            HistoryRelation.ASSESSMENT,
        ),
        ("criterion_ids", ResourceKind.ACCEPTANCE_CRITERION, HistoryRelation.CRITERION),
    ):
        values = snapshot.get(field)
        if isinstance(values, list):
            for value in values:
                if (ref := ref_for(kind, value)) is not None:
                    related.append(HistoryLink(ref, relation))
    for field in ("source", "target"):
        if (ref := typed_ref(snapshot.get(field))) is not None:
            related.append(HistoryLink(ref, HistoryRelation.RELATIONSHIP_ENDPOINT))
    scope = snapshot.get("scope")
    if isinstance(scope, dict) and scope.get("kind") in ("work_item", "collection"):
        if (
            ref := ref_for(ResourceKind(str(scope["kind"])), scope.get("resource_id"))
        ) is not None:
            related.append(HistoryLink(ref, HistoryRelation.KNOWLEDGE_SCOPE))
    return tuple(dict.fromkeys(link for link in related if link.target != target))
