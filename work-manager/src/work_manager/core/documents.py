from datetime import UTC, datetime

from work_manager.core.accountability import Assignment, ExternalIdentity
from work_manager.core.lifecycle import LifecycleDefaults, StatusTransition
from work_manager.core.organization import Collection, Membership
from work_manager.core.planning import Planning, Progress
from work_manager.core.relationships import Relationship, WorkBlocker
from work_manager.core.shared import Actor, JsonObject, JsonValue, Workspace
from work_manager.core.work import (
    ExternalReference,
    Provenance,
    StatusDefinition,
    WorkItem,
)


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def provenance_document(value: Provenance) -> JsonObject:
    data: JsonObject = {"origin": value.origin.value}
    if value.source_work_item_id is not None:
        data["source_work_item_id"] = str(value.source_work_item_id)
    if value.source_actor_id is not None:
        data["source_actor_id"] = str(value.source_actor_id)
    if value.source_knowledge_record_id is not None:
        data["source_knowledge_record_id"] = str(value.source_knowledge_record_id)
    if value.original_content is not None:
        data["original_content"] = value.original_content
    if value.reason is not None:
        data["reason"] = value.reason
    if value.references:
        data["references"] = reference_documents(value.references)
    for key, identifier in (
        ("source_template_id", value.source_template_id),
        ("recurrence_id", value.recurrence_id),
        ("recurrence_occurrence_id", value.recurrence_occurrence_id),
    ):
        if identifier is not None:
            data[key] = str(identifier)
    if value.template_content_revision is not None:
        data["template_content_revision"] = value.template_content_revision
    if value.template_node_key is not None:
        data["template_node_key"] = value.template_node_key
    if value.scheduled_for is not None:
        data["scheduled_for"] = timestamp(value.scheduled_for)
    return data


def reference_documents(references: tuple[ExternalReference, ...]) -> list[JsonValue]:
    refs: list[JsonValue] = []
    for ref in references:
        document: JsonObject = {"uri": ref.uri}
        if ref.title is not None:
            document["title"] = ref.title
        if ref.kind is not None:
            document["kind"] = ref.kind.value
        if ref.revision is not None:
            document["revision"] = ref.revision
        if ref.anchor is not None:
            document["anchor"] = ref.anchor
        if ref.description is not None:
            document["description"] = ref.description
        if ref.content_hash is not None:
            document["content_hash"] = ref.content_hash
        if ref.metadata:
            document["metadata"] = ref.metadata
        refs.append(document)
    return refs


def workspace_document(workspace: Workspace) -> JsonObject:
    return {
        "id": str(workspace.id),
        "name": workspace.name.value,
        "description": workspace.description,
        "created_at": timestamp(workspace.created_at),
        "updated_at": timestamp(workspace.updated_at),
        "created_by": str(workspace.created_by),
        "archived_at": timestamp(workspace.archived_at)
        if workspace.archived_at
        else None,
        "version": workspace.version,
        "metadata": workspace.metadata,
    }


def work_item_document(item: WorkItem) -> JsonObject:
    document: JsonObject = {
        "id": str(item.id),
        "workspace_id": str(item.workspace_id),
        "title": item.title.value,
        "description": item.description,
        "created_at": timestamp(item.created_at),
        "updated_at": timestamp(item.updated_at),
        "created_by": str(item.created_by),
        "type_id": str(item.type_id),
        "status_id": str(item.status_id),
        "parent_id": str(item.parent_id) if item.parent_id else None,
        "position": item.position,
        "archived_at": timestamp(item.archived_at) if item.archived_at else None,
        "deleted_at": timestamp(item.deleted_at) if item.deleted_at else None,
        "version": item.version,
        "definition_revision": item.definition_revision,
        "maturity": item.maturity.value,
        "disposition": item.disposition.value,
        "metadata": item.metadata,
        "provenance": provenance_document(item.provenance),
    }
    if item.intent is not None:
        document["intent"] = item.intent
    if item.expected_outcome is not None:
        document["expected_outcome"] = item.expected_outcome
    document["references"] = reference_documents(item.references)
    if (deferral := item.deferral) is not None:
        document["deferral"] = {
            "deferred_at": timestamp(deferral.deferred_at),
            "deferred_by": str(deferral.deferred_by),
            "review_at": timestamp(deferral.review_at) if deferral.review_at else None,
            "reason": deferral.reason,
        }
    for name, value in (
        ("started_at", item.started_at),
        ("status_changed_at", item.status_changed_at),
        ("completed_at", item.completed_at),
        ("cancelled_at", item.cancelled_at),
    ):
        if value is not None:
            document[name] = timestamp(value)
    if item.planning is not None:
        document["planning"] = planning_document(item.planning)
    if item.progress is not None:
        document["progress"] = progress_document(item.progress)
    return document


def planning_document(value: Planning) -> JsonObject:
    return {
        "priority": value.priority.value,
        "planned_start_at": timestamp(value.planned_start_at)
        if value.planned_start_at
        else None,
        "planned_end_at": timestamp(value.planned_end_at)
        if value.planned_end_at
        else None,
        "due_at": timestamp(value.due_at) if value.due_at else None,
        "estimated_minutes": value.estimated_minutes,
        "actual_minutes": value.actual_minutes,
    }


def progress_document(value: Progress) -> JsonObject:
    return {
        "percent": value.percent,
        "reported_at": timestamp(value.reported_at),
        "reported_by": str(value.reported_by),
        "note": value.note,
    }


def collection_document(collection: Collection) -> JsonObject:
    return {
        "id": str(collection.id),
        "workspace_id": str(collection.workspace_id),
        "name": collection.name.value,
        "description": collection.description,
        "kind": collection.kind.value,
        "created_by": str(collection.created_by),
        "created_at": timestamp(collection.created_at),
        "updated_at": timestamp(collection.updated_at),
        "parent_collection_id": str(collection.parent_collection_id)
        if collection.parent_collection_id
        else None,
        "start_at": timestamp(collection.start_at) if collection.start_at else None,
        "end_at": timestamp(collection.end_at) if collection.end_at else None,
        "archived_at": timestamp(collection.archived_at)
        if collection.archived_at
        else None,
        "deleted_at": timestamp(collection.deleted_at)
        if collection.deleted_at
        else None,
        "version": collection.version,
        "metadata": collection.metadata,
    }


def membership_document(membership: Membership) -> JsonObject:
    return {
        "id": str(membership.id),
        "workspace_id": str(membership.workspace_id),
        "collection_id": str(membership.collection_id),
        "work_item_id": str(membership.work_item_id),
        "created_by": str(membership.created_by),
        "created_at": timestamp(membership.created_at),
        "updated_at": timestamp(membership.updated_at),
        "position": membership.position,
        "archived_at": timestamp(membership.archived_at)
        if membership.archived_at
        else None,
        "deleted_at": timestamp(membership.deleted_at)
        if membership.deleted_at
        else None,
        "version": membership.version,
        "metadata": membership.metadata,
    }


def status_document(status: StatusDefinition) -> JsonObject:
    document: JsonObject = {
        "id": str(status.id),
        "workspace_id": str(status.workspace_id),
        "key": status.key,
        "name": status.name,
        "category": status.category.value,
        "active": status.active,
        "description": status.description,
        "position": status.position,
        "color": status.color,
        "metadata": status.metadata,
        "version": status.version,
    }
    if status.created_at is not None:
        document["created_at"] = timestamp(status.created_at)
    if status.updated_at is not None:
        document["updated_at"] = timestamp(status.updated_at)
    return document


def transition_document(rule: StatusTransition) -> JsonObject:
    return {
        "id": str(rule.id),
        "workspace_id": str(rule.workspace_id),
        "from_status_id": str(rule.from_status_id),
        "to_status_id": str(rule.to_status_id),
        "name": rule.name,
        "description": rule.description,
        "active": rule.active,
        "reason_required": rule.reason_required,
        "version": rule.version,
        "created_at": timestamp(rule.created_at),
        "updated_at": timestamp(rule.updated_at),
        "removed_at": timestamp(rule.removed_at)
        if rule.removed_at is not None
        else None,
    }


def lifecycle_defaults_document(defaults: LifecycleDefaults) -> JsonObject:
    return {
        "initial_status_id": str(defaults.initial_status_id),
        "start_status_id": str(defaults.start_status_id),
        "pause_status_id": str(defaults.pause_status_id),
        "resume_status_id": str(defaults.resume_status_id),
        "completion_status_id": str(defaults.completion_status_id),
        "cancellation_status_id": str(defaults.cancellation_status_id),
        "reopen_status_id": str(defaults.reopen_status_id),
    }


def status_snapshot_document(status: StatusDefinition) -> JsonObject:
    return {
        "id": str(status.id),
        "key": status.key,
        "name": status.name,
        "category": status.category.value,
    }


def relationship_document(relation: Relationship) -> JsonObject:
    return {
        "id": str(relation.id),
        "workspace_id": str(relation.workspace_id),
        "source": {"kind": relation.source.kind.value, "id": str(relation.source.id)},
        "target": {"kind": relation.target.kind.value, "id": str(relation.target.id)},
        "kind": relation.kind.value,
        "created_by": str(relation.created_by),
        "created_at": timestamp(relation.created_at),
        "updated_at": timestamp(relation.updated_at),
        "version": relation.version,
        "description": relation.description,
        "metadata": relation.metadata,
        "reason": relation.reason,
        "deleted_at": timestamp(relation.deleted_at) if relation.deleted_at else None,
    }


def work_blocker_document(blocker: WorkBlocker) -> JsonObject:
    return {
        "id": str(blocker.id),
        "workspace_id": str(blocker.workspace_id),
        "work_item_id": str(blocker.work_item_id),
        "title": blocker.title.value,
        "description": blocker.description,
        "references": reference_documents(blocker.references),
        "created_by": str(blocker.created_by),
        "created_at": timestamp(blocker.created_at),
        "updated_at": timestamp(blocker.updated_at),
        "resolved_at": timestamp(blocker.resolved_at) if blocker.resolved_at else None,
        "resolved_by": str(blocker.resolved_by) if blocker.resolved_by else None,
        "resolution_reason": blocker.resolution_reason,
        "version": blocker.version,
    }


def actor_document(actor: Actor) -> JsonObject:
    result: JsonObject = {
        "id": str(actor.id),
        "workspace_id": str(actor.workspace_id),
        "key": actor.key,
        "name": actor.name.value,
        "kind": actor.kind.value,
        "description": actor.description,
        "active": actor.active,
        "metadata": actor.metadata,
        "version": actor.version,
        "created_at": timestamp(actor.created_at),
        "updated_at": timestamp(actor.updated_at),
    }
    if actor.external_ref is not None:
        result["external_ref"] = actor.external_ref
    return result


def external_identity_document(value: ExternalIdentity) -> JsonObject:
    return {"namespace": value.namespace, "external_id": value.external_id}


def assignment_document(value: Assignment) -> JsonObject:
    return {
        "id": str(value.id),
        "workspace_id": str(value.workspace_id),
        "work_item_id": str(value.work_item_id),
        "actor_id": str(value.actor_id),
        "role": value.role.value,
        "created_by": str(value.created_by),
        "created_at": timestamp(value.created_at),
        "updated_at": timestamp(value.updated_at),
        "ended_at": timestamp(value.ended_at) if value.ended_at else None,
        "ended_by": str(value.ended_by) if value.ended_by else None,
        "end_reason": value.end_reason,
        "delegated_from_assignment_id": str(value.delegated_from_assignment_id)
        if value.delegated_from_assignment_id
        else None,
        "metadata": value.metadata,
        "version": value.version,
    }
