from collections import defaultdict
from datetime import datetime
from uuid import UUID

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.portability.codec import resource_groups
from work_manager.application.portability.references import (
    CatalogEntry,
    Key,
    catalog_index,
    compatible_record,
    remap_references,
)
from work_manager.application.portability.validation import ImportPlan
from work_manager.core.documents import timestamp
from work_manager.core.history_links import typed_ref
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind

_DEFINITION_FAMILIES = frozenset(
    {
        "workspaces",
        "work_types",
        "actors",
        "statuses",
        "status_transitions",
        "workspace_defaults",
        "lifecycle_configurations",
        "work_items",
        "collections",
        "memberships",
        "relationships",
        "acceptance_criteria",
        "labels",
        "label_links",
        "knowledge_records",
        "productivity_records",
    }
)


def _scope_definition(
    entry: CatalogEntry,
    row: JsonObject,
    source: UUID,
    target: UUID,
    actor: UUID,
    initial_status: UUID,
    at: datetime,
) -> None:
    family = entry.key[0]
    if "workspace_id" in row:
        row["workspace_id"] = str(target)
    at_text = timestamp(at)
    for field in ("created_at", "updated_at"):
        if field in row:
            row[field] = at_text
    for field in ("archived_at", "deleted_at", "detached_at", "removed_at"):
        if field in row:
            row[field] = None
    if "version" in row:
        row["version"] = 1
    if "created_by" in row and family not in {"workspaces"}:
        row["created_by"] = str(actor)
    if family == "work_items":
        row.update(
            status_id=str(initial_status), definition_revision=1, disposition="backlog"
        )
        previous = row.get("provenance")
        references: list[JsonValue] = []
        if isinstance(previous, dict) and isinstance(
            original := previous.get("references"), list
        ):
            references.extend(original)
        references.append(
            {
                "kind": "other",
                "uri": f"work-manager://{source}/work-items/{entry.key[1]}",
                "title": "Source work definition",
            }
        )
        row["provenance"] = {"origin": "imported", "references": references}
        for field in (
            "progress",
            "deferral",
            "started_at",
            "status_changed_at",
            "completed_at",
            "cancelled_at",
        ):
            row.pop(field, None)
        if isinstance(planning := row.get("planning"), dict):
            planning["actual_minutes"] = None
    elif family == "acceptance_criteria":
        row["criterion_revision"] = 1
    elif family == "knowledge_records":
        row["content_revision"] = 1
        row["provenance"] = {
            "origin": "imported",
            "references": [
                {
                    "kind": "other",
                    "uri": f"work-manager://{source}/knowledge-records/{entry.key[1]}",
                    "title": "Source knowledge definition",
                }
            ],
        }
        if row.get("kind") == "decision" and isinstance(
            details := row.get("details"), dict
        ):
            details.update(
                status="proposed",
                accepted_by=None,
                accepted_at=None,
                accepted_content_revision=None,
                rejected_by=None,
                rejected_at=None,
                rejection_reason=None,
            )
    elif family == "relationships" and row.get("kind") == "relates_to":
        origin, destination = typed_ref(row.get("source")), typed_ref(row.get("target"))
        if (
            origin is not None
            and destination is not None
            and (origin.kind, origin.id) > (destination.kind, destination.id)
        ):
            row["source"], row["target"] = row["target"], row["source"]
    elif (
        family == "productivity_records"
        and row.get("kind") == ResourceKind.WORK_TEMPLATE
    ):
        row["content_revision"] = 1
        if isinstance(payload := row.get("payload"), dict):
            original_payload = entry.record.get("payload")
            original_source = (
                original_payload.get("source_work_item_id")
                if isinstance(original_payload, dict)
                else None
            )
            if payload.get("source_work_item_id") == original_source:
                payload["source_work_item_id"] = None


def independent_resources(
    plan: ImportPlan,
    at: datetime,
    *,
    target_actor: UUID | None = None,
    target_status: UUID | None = None,
) -> dict[str, list[JsonObject]]:
    source = UUID(plan.package["manifest"]["scope"]["workspace_id"])
    catalog = catalog_index(resource_groups(plan.package["resources"]))
    mapping: dict[Key, str] = {
        (value.family, value.source_identity): value.target_identity
        for value in plan.identity_mapping
    }
    reused = {
        (value.family, value.source_identity)
        for value in plan.identity_mapping
        if value.reused
    }
    defaults = catalog.get(("workspace_defaults", str(source)))
    if defaults is None:
        raise WorkManagerError(
            ErrorCode.INVALID_IMPORT_CONFIGURATION,
            "Definition package has no workspace configuration",
        )
    active_actor = target_actor or UUID(
        mapping[("actors", str(defaults.record["system_actor_id"]))]
    )
    initial_status = target_status or UUID(
        mapping[("statuses", str(defaults.record["status_id"]))]
    )
    result: dict[str, list[JsonObject]] = defaultdict(list)
    for key, entry in catalog.items():
        if key in reused:
            continue
        if (
            key[0] not in _DEFINITION_FAMILIES
            or key[0] == "productivity_records"
            and entry.record["kind"] not in {"saved_view", "work_template"}
        ):
            raise WorkManagerError(
                ErrorCode.IMPORT_MODE_UNSUPPORTED,
                "Definition package includes historical or unsupported resources",
            )
        row = remap_references(entry, mapping)
        if "id" in row:
            row["id"] = mapping[key]
        _scope_definition(
            entry,
            row,
            source,
            plan.target_workspace_id,
            active_actor,
            initial_status,
            at,
        )
        result[key[0]].append(row)
    return dict(result)


def compatible_resources(plan: ImportPlan) -> dict[str, list[JsonObject]]:
    catalog = catalog_index(resource_groups(plan.package["resources"]))
    mapping = {
        (value.family, value.source_identity): value.target_identity
        for value in plan.identity_mapping
    }
    reused = {
        (value.family, value.source_identity)
        for value in plan.identity_mapping
        if value.reused
    }
    result: dict[str, list[JsonObject]] = defaultdict(list)
    shared_history = {"domain_baseline", "work_definition"}
    for key, entry in catalog.items():
        if key in reused or key[0] == "activity_events":
            continue
        if (
            key[0] == "revisions"
            and entry.record.get("revision_kind") not in shared_history
        ):
            continue
        row = compatible_record(entry, mapping, plan.target_workspace_id)
        result[key[0]].append(row)
    return dict(result)
