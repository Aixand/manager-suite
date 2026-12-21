from collections.abc import Iterable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from work_manager.core.history_links import ref_for, typed_ref
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind, ResourceRef

FAMILIES = {
    ResourceKind.WORKSPACE: "workspaces",
    ResourceKind.ACTOR: "actors",
    ResourceKind.STATUS_DEFINITION: "statuses",
    ResourceKind.STATUS_TRANSITION: "status_transitions",
    ResourceKind.WORK_ITEM: "work_items",
    ResourceKind.COLLECTION: "collections",
    ResourceKind.MEMBERSHIP: "memberships",
    ResourceKind.RELATIONSHIP: "relationships",
    ResourceKind.WORK_BLOCKER: "work_blockers",
    ResourceKind.ASSIGNMENT: "assignments",
    ResourceKind.LABEL: "labels",
    ResourceKind.LABEL_LINK: "label_links",
    ResourceKind.KNOWLEDGE_RECORD: "knowledge_records",
    ResourceKind.ACCEPTANCE_CRITERION: "acceptance_criteria",
    ResourceKind.WORK_RESULT: "work_results",
    ResourceKind.EVIDENCE: "evidence",
    ResourceKind.CRITERION_ASSESSMENT: "criterion_assessments",
    ResourceKind.OUTCOME_ASSESSMENT: "outcome_assessments",
    ResourceKind.OUTCOME_ACCEPTANCE: "outcome_acceptances",
    ResourceKind.WORK_TEMPLATE: "productivity_records",
    ResourceKind.WORK_INSTANTIATION: "productivity_records",
    ResourceKind.RECURRENCE: "productivity_records",
    ResourceKind.RECURRENCE_OCCURRENCE: "productivity_records",
    ResourceKind.SAVED_VIEW: "productivity_records",
    ResourceKind.BULK_OPERATION: "productivity_records",
    ResourceKind.ACTIVITY_EVENT: "activity_events",
    ResourceKind.REVISION: "revisions",
}
_KINDS = {
    family: kind
    for kind, family in FAMILIES.items()
    if family != "productivity_records"
}
Key = tuple[str, str]
ReferenceClass = Literal["required", "optional", "historical", "external"]

_ACTORS = frozenset(
    {
        "created_by",
        "recorded_by",
        "captured_by",
        "updated_by",
        "actor_id",
        "assigned_by",
        "ended_by",
        "reported_by",
        "decided_by",
        "state_changed_by",
        "resolved_by",
        "associated_by",
        "assessed_by",
        "accepted_by",
        "rejected_by",
        "source_actor_id",
        "system_actor_id",
        "deferred_by",
    }
)
_DIRECT = {
    "parent_id": "work_items",
    "work_item_id": "work_items",
    "parent_collection_id": "collections",
    "collection_id": "collections",
    "type_id": "work_types",
    "work_type_id": "work_types",
    "status_id": "statuses",
    "from_status_id": "statuses",
    "to_status_id": "statuses",
    "initial_status_id": "statuses",
    "start_status_id": "statuses",
    "pause_status_id": "statuses",
    "resume_status_id": "statuses",
    "completion_status_id": "statuses",
    "cancellation_status_id": "statuses",
    "reopen_status_id": "statuses",
    "criterion_id": "acceptance_criteria",
    "work_result_id": "work_results",
    "evidence_id": "evidence",
    "replaces_evidence_id": "evidence",
    "label_id": "labels",
    "outcome_assessment_id": "outcome_assessments",
    "previous_acceptance_id": "outcome_acceptances",
    "operation_id": "history_operations",
    "delegated_from_assignment_id": "assignments",
    "restored_from_revision_id": "revisions",
}
_LISTS = {
    "criterion_ids": "acceptance_criteria",
    "supporting_evidence_ids": "evidence",
    "evidence_ids": "evidence",
    "evidence_association_ids": "evidence_associations",
    "supporting_result_ids": "work_results",
    "criterion_assessment_ids": "criterion_assessments",
}
_PROVENANCE = {
    "source_work_item_id": "work_items",
    "source_actor_id": "actors",
    "source_knowledge_record_id": "knowledge_records",
    "source_template_id": "productivity_records",
    "recurrence_id": "productivity_records",
    "recurrence_occurrence_id": "productivity_records",
}
_PRODUCTIVITY = {
    "work_template": {"source_work_item_id": "work_items"},
    "saved_view": {},
    "recurrence": {"parent_id": "work_items", "collection_id": "collections"},
    "recurrence_occurrence": {
        "created_work_item_ids": "work_items",
        "instantiation_id": "productivity_records",
        "template_id": "productivity_records",
    },
    "work_instantiation": {
        "work_item_ids": "work_items",
        "relationship_ids": "relationships",
        "template_id": "productivity_records",
    },
    "bulk_operation": {},
}


@dataclass(frozen=True, slots=True)
class PortableReference:
    key: Key
    property: str
    classification: ReferenceClass = "required"


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    key: Key
    record: JsonObject
    target: ResourceRef | None


def row_identity(family: str, row: JsonObject) -> str:
    if family == "actor_external_identities":
        return f"{row['namespace']}:{row['external_id']}"
    if family == "work_definition_baselines":
        return f"{row['work_item_id']}:{row['definition_revision']}"
    if family == "decision_revisions":
        return f"{row['record_id']}:{row['content_revision']}"
    return str(row.get("id") or row["workspace_id"])


def catalog_index(
    groups: Iterable[tuple[str, list[JsonObject]]],
) -> dict[Key, CatalogEntry]:
    result: dict[Key, CatalogEntry] = {}
    for family, rows in groups:
        for row in rows:
            key = (family, row_identity(family, row))
            kind = _KINDS.get(family)
            if family == "productivity_records":
                kind = ResourceKind(str(row["kind"]))
            target = ref_for(kind, row.get("id")) if kind is not None else None
            if family in {"work_definition_baselines", "evidence_associations"}:
                target = ref_for(ResourceKind.WORK_ITEM, row.get("work_item_id"))
            if family == "decision_revisions":
                target = ref_for(ResourceKind.KNOWLEDGE_RECORD, row.get("record_id"))
            if family == "actor_external_identities":
                target = ref_for(ResourceKind.ACTOR, row.get("actor_id"))
            result[key] = CatalogEntry(key, row, target)
    return result


def key_for(target: ResourceRef) -> Key:
    return (FAMILIES[target.kind], str(target.id))


def remap_references(entry: CatalogEntry, mapping: dict[Key, str]) -> JsonObject:
    record = deepcopy(entry.record)
    for reference in references_for(entry, include_history=False):
        replacement = mapping.get(reference.key)
        if replacement is None or replacement == reference.key[1]:
            continue
        parts = reference.property.split(".")
        parent = record
        for part in parts[:-1]:
            value = parent.get(part)
            if isinstance(value, dict):
                parent = value
            else:
                break
        else:
            leaf = parts[-1]
            current = parent.get(leaf)
            if isinstance(current, str) and current == reference.key[1]:
                parent[leaf] = replacement
            elif isinstance(current, list):
                parent[leaf] = [
                    replacement if item == reference.key[1] else item
                    for item in current
                ]
            elif isinstance(current, dict) and current.get("id") == reference.key[1]:
                current["id"] = replacement
    return record


def visible_optional_references(
    entry: CatalogEntry, visible: dict[Key, CatalogEntry]
) -> JsonObject:
    missing = [
        reference
        for reference in references_for(entry)
        if reference.classification == "optional" and reference.key not in visible
    ]
    if not missing:
        return entry.record
    record = deepcopy(entry.record)
    for reference in missing:
        contents, _, key = reference.property.partition(".")
        if isinstance(nested := record.get(contents), dict) and key in nested:
            nested.pop(key)
    return record


def _properties(
    row: JsonObject,
    mapping: dict[str, str],
    *,
    prefix: str = "",
    classification: ReferenceClass = "required",
) -> Iterator[PortableReference]:
    for name, family in mapping.items():
        raw = row.get(name)
        if isinstance(raw, str):
            yield PortableReference((family, raw), prefix + name, classification)
        if isinstance(raw, list):
            for value in raw:
                if isinstance(value, str):
                    yield PortableReference(
                        (family, value), prefix + name, classification
                    )


def _typed(row: JsonObject, names: Iterable[str]) -> Iterator[PortableReference]:
    for name in names:
        if (target := typed_ref(row.get(name))) is not None:
            yield PortableReference(key_for(target), name)


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def references_for(
    entry: CatalogEntry, *, include_history: bool = True
) -> Iterator[PortableReference]:
    family, _ = entry.key
    row = entry.record
    yield from _properties(row, dict.fromkeys(_ACTORS, "actors"))
    yield from _properties(row, _DIRECT)
    yield from _properties(row, _LISTS)
    yield from _typed(row, ("source", "target", "parent"))
    for prop in ("definition", "defaults", "details", "deferral", "progress"):
        nested = _object(row.get(prop))
        yield from _properties(nested, _DIRECT, prefix=prop + ".")
        yield from _properties(
            nested, dict.fromkeys(_ACTORS, "actors"), prefix=prop + "."
        )
    for name, destination in (
        ("supersedes_id", "work_results"),
        ("previous_assessment_id", family),
        ("record_id", "knowledge_records"),
    ):
        yield from _properties(row, {name: destination})
    yield from _properties(
        _object(row.get("provenance")),
        _PROVENANCE,
        prefix="provenance.",
        classification="optional",
    )
    scope = _object(row.get("scope"))
    if isinstance(value := scope.get("resource_id"), str):
        if scope.get("kind") in ("work_item", "collection"):
            yield PortableReference((f"{scope['kind']}s", value), "scope.resource_id")
    if family == "productivity_records":
        payload = _object(row.get("payload"))
        yield from _properties(
            payload,
            _PRODUCTIVITY.get(str(row["kind"]), {}),
            prefix="payload.",
            classification="optional" if row["kind"] == "work_template" else "required",
        )
        if row["kind"] == "recurrence" and isinstance(
            epochs := payload.get("epochs"), list
        ):
            for epoch in epochs:
                yield from _properties(
                    _object(epoch),
                    {"template_id": "productivity_records"},
                    prefix="payload.epochs.",
                )
    if family == "work_definition_baselines":
        raw = row.get("criteria")
        if isinstance(raw, list):
            for value in raw:
                yield from _properties(
                    _object(value),
                    {"criterion_id": "acceptance_criteria"},
                    prefix="criteria.",
                    classification="historical",
                )
    if include_history and family in {
        "evidence",
        "evidence_associations",
        "work_results",
        "criterion_assessments",
        "outcome_assessments",
        "outcome_acceptances",
    }:
        identity = f"{row['work_item_id']}:{row['definition_revision']}"
        yield PortableReference(
            ("work_definition_baselines", identity), "definition_revision", "historical"
        )
    if include_history and family == "work_items":
        identity = f"{row['id']}:{row['definition_revision']}"
        yield PortableReference(
            ("work_definition_baselines", identity), "definition_revision", "historical"
        )
    if (
        include_history
        and family == "knowledge_records"
        and (revision := _object(row.get("details")).get("accepted_content_revision"))
        is not None
    ):
        yield PortableReference(
            ("decision_revisions", f"{row['id']}:{revision}"),
            "details.accepted_content_revision",
            "historical",
        )


def compatible_record(
    entry: CatalogEntry, mapping: dict[Key, str], scope: UUID
) -> JsonObject:
    key = entry.key
    row = remap_references(entry, mapping)
    if "workspace_id" in row:
        row["workspace_id"] = str(scope)
    if "id" in row:
        row["id"] = mapping.get(key, key[1])
    if key[0] == "revisions":
        row["restored_from_revision_id"] = None
        row["backfilled"] = True
        if (
            isinstance(snapshot := row.get("snapshot"), dict)
            and row.get("revision_kind") == "work_definition"
        ):
            snapshot["workspace_id"] = str(scope)
            if isinstance(actor := snapshot.get("captured_by"), str):
                snapshot["captured_by"] = mapping.get(("actors", actor), actor)
            if isinstance(
                definition := snapshot.get("definition"), dict
            ) and isinstance(work_type := definition.get("type_id"), str):
                definition["type_id"] = mapping.get(
                    ("work_types", work_type), work_type
                )
    return row
