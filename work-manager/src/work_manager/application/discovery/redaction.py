from dataclasses import replace

from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.core.history import FieldChange
from work_manager.core.history_links import ref_for, typed_ref
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind

_REFERENCES = {
    "work_item_id": ResourceKind.WORK_ITEM,
    "parent_id": ResourceKind.WORK_ITEM,
    "prerequisite_id": ResourceKind.WORK_ITEM,
    "dependent_id": ResourceKind.WORK_ITEM,
    "source_work_item_id": ResourceKind.WORK_ITEM,
    "collection_id": ResourceKind.COLLECTION,
    "parent_collection_id": ResourceKind.COLLECTION,
    "source_knowledge_record_id": ResourceKind.KNOWLEDGE_RECORD,
    "criterion_id": ResourceKind.ACCEPTANCE_CRITERION,
    "evidence_id": ResourceKind.EVIDENCE,
    "replaces_evidence_id": ResourceKind.EVIDENCE,
    "work_result_id": ResourceKind.WORK_RESULT,
    "explicit_blocker_id": ResourceKind.WORK_BLOCKER,
    "relationship_id": ResourceKind.RELATIONSHIP,
    "outcome_assessment_id": ResourceKind.OUTCOME_ASSESSMENT,
    "previous_acceptance_id": ResourceKind.OUTCOME_ACCEPTANCE,
    "actor_id": ResourceKind.ACTOR,
    "source_actor_id": ResourceKind.ACTOR,
    "source_template_id": ResourceKind.WORK_TEMPLATE,
    "recurrence_id": ResourceKind.RECURRENCE,
    "recurrence_occurrence_id": ResourceKind.RECURRENCE_OCCURRENCE,
    "restored_from_revision_id": ResourceKind.REVISION,
}
_LIST_REFERENCES = {
    "criterion_ids": ResourceKind.ACCEPTANCE_CRITERION,
    "criterion_assessment_ids": ResourceKind.CRITERION_ASSESSMENT,
    "evidence_ids": ResourceKind.EVIDENCE,
    "supporting_evidence_ids": ResourceKind.EVIDENCE,
    "supporting_result_ids": ResourceKind.WORK_RESULT,
    "relationship_ids": ResourceKind.RELATIONSHIP,
}
_UNTYPED = frozenset({"metadata", "external_references", "references", "reference"})


def redact_context(view: DiscoveryView, document: JsonObject) -> JsonObject:
    def visit(value: JsonValue) -> JsonValue:
        if isinstance(value, list):
            return [visit(entry) for entry in value]
        if not isinstance(value, dict):
            return value
        ref = typed_ref(value)
        if ref is not None and not view.visible(ref):
            return None
        result: JsonObject = {}
        for key, entry in value.items():
            if key in {"previous_value", "new_value"} and isinstance(
                path := value.get("path"), str
            ):
                path_parts = path.split("/")[1:]
                if path_parts and path_parts[0] in _UNTYPED:
                    result[key] = entry
                else:
                    name = path_parts[-1] if path_parts else ""
                    cleaned = visit({name: entry})
                    result[key] = (
                        cleaned.get(name) if isinstance(cleaned, dict) else None
                    )
                continue
            if key in _UNTYPED:
                result[key] = entry
                continue
            if (
                key == "assessment_id"
                and isinstance(entry, str)
                and not view.repo.allows_history
            ):
                visible = any(
                    target is not None and view.visible(target)
                    for target in (
                        ref_for(ResourceKind.OUTCOME_ASSESSMENT, entry),
                        ref_for(ResourceKind.CRITERION_ASSESSMENT, entry),
                    )
                )
                result[key] = entry if visible else None
                continue
            kind = _REFERENCES.get(key)
            if kind is not None and isinstance(entry, str):
                target = ref_for(kind, entry)
                result[key] = (
                    entry if target is not None and view.visible(target) else None
                )
                continue
            family = _LIST_REFERENCES.get(key)
            if family is not None and isinstance(entry, list):
                result[key] = [
                    item
                    for item in entry
                    if (target := ref_for(family, item)) is not None
                    and view.visible(target)
                ]
                continue
            result[key] = visit(entry)
        return result

    cleaned = visit(document)
    return cleaned if isinstance(cleaned, dict) else {}


def redact_history_changes(
    view: DiscoveryView,
    changes: tuple[FieldChange, ...],
) -> tuple[FieldChange, ...]:
    result: list[FieldChange] = []
    for value in changes:
        clean = redact_context(
            view,
            {
                "path": value.path,
                "previous_value": value.previous_value,
                "new_value": value.new_value,
            },
        )
        result.append(
            replace(
                value,
                previous_value=clean.get("previous_value"),
                new_value=clean.get("new_value"),
            )
        )
    return tuple(result)
