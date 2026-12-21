from datetime import datetime
from uuid import UUID

from work_manager.application.common import require_work_item
from work_manager.application.discovery.fields import MAX_CANDIDATES
from work_manager.application.discovery.visibility import Availability, DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.outcomes.queries import EvidenceQuery
from work_manager.application.outcomes.views import work_outcome_state
from work_manager.application.planning.queries import temporal_state
from work_manager.application.planning.time import evaluate_at
from work_manager.application.queries import (
    AssignmentQuery,
    HierarchyPage,
    PageQuery,
    Visibility,
    WorkItemQuery,
)
from work_manager.application.work.mutations import category
from work_manager.core.accountability import AssignmentRole
from work_manager.core.discovery import (
    DiscoveryRecord,
    DiscoveryVisibility,
    ResourceFamily,
)
from work_manager.core.documents import timestamp
from work_manager.core.history_links import typed_ref
from work_manager.core.planning import Planning
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind, ResourceRef

_PLANNING = frozenset(
    {
        "priority",
        "planned_start_at",
        "planned_end_at",
        "due_at",
        "estimated_effort_minutes",
        "actual_effort_minutes",
        "reported_progress",
    }
)
_STATUS = frozenset({"lifecycle_category", "terminal", "overdue", "due_soon"})
_DEPENDENCIES = frozenset(
    {"ready", "has_explicit_blocker", "unsatisfied_prerequisite_count"}
)
_RESPONSIBILITIES = frozenset(
    {
        "owner_id",
        "assignee_ids",
        "assignment_roles",
        "unassigned",
        "unowned",
        "inactive_responsibility",
    }
)
_OUTCOME = frozenset(
    {
        "verification_status",
        "acceptance_state",
        "stale_evaluation",
        "required_criterion_failed",
    }
)
_WORK_FIELDS = (
    _PLANNING
    | _STATUS
    | _DEPENDENCIES
    | _RESPONSIBILITIES
    | _OUTCOME
    | frozenset(
        {
            "type_key",
            "origin",
            "source_work_item_id",
            "deferred",
            "root",
            "structural_leaf",
            "ancestor_ids",
            "collection_ids",
            "has_collection",
            "has_acceptance_criteria",
            "has_evidence",
            "prerequisite_ids",
            "dependent_ids",
        }
    )
)


def _bounded(total: int) -> None:
    if total > MAX_CANDIDATES:
        raise WorkManagerError(
            ErrorCode.QUERY_EVALUATION_LIMIT,
            "A related population exceeds the exact evaluation limit",
        )


def _visible_id(view: DiscoveryView, kind: ResourceKind, value: UUID) -> str | None:
    return str(value) if view.visible(ResourceRef(kind, value)) else None


def _work_values(
    view: DiscoveryView,
    record: DiscoveryRecord,
    fields: frozenset[str],
    at: datetime,
) -> JsonObject:
    repo, scope, ref = view.repo, view.scope, record.target
    item = require_work_item(repo, scope, ref.id)
    available_only = view.visibility is DiscoveryVisibility.AVAILABLE
    planning = item.planning or Planning()
    data: JsonObject = {}
    if "type_key" in fields:
        work_type = repo.get_work_type(scope, item.type_id)
        data["type_key"] = work_type.key if work_type else None
    if fields & _PLANNING:
        data.update(
            priority=planning.priority.value,
            planned_start_at=timestamp(planning.planned_start_at)
            if planning.planned_start_at
            else None,
            planned_end_at=timestamp(planning.planned_end_at)
            if planning.planned_end_at
            else None,
            due_at=timestamp(planning.due_at) if planning.due_at else None,
            estimated_effort_minutes=planning.estimated_minutes,
            actual_effort_minutes=planning.actual_minutes,
            reported_progress=item.progress.percent
            if item.progress is not None
            else None,
        )
    if fields & _STATUS:
        status = category(repo, item)
        data.update(lifecycle_category=status.value, terminal=status.terminal)
        if fields & {"overdue", "due_soon"}:
            temporal = temporal_state(repo, item, status, evaluate_at(at))
            data.update(overdue=temporal.overdue, due_soon=temporal.due_soon)
    if fields & _DEPENDENCIES:
        counts = repo.dependency_counts(scope, item.id, available_only=available_only)
        data.update(
            ready=counts.ready,
            has_explicit_blocker=counts.explicit_blocker_count > 0,
        )
        if "unsatisfied_prerequisite_count" in fields:
            unresolved = repo.list_dependency_details(
                scope,
                item.id,
                PageQuery(limit=MAX_CANDIDATES),
                unsatisfied_only=True,
                available_only=available_only,
            )
            _bounded(unresolved.total)
            data["unsatisfied_prerequisite_count"] = sum(
                view.visible(
                    ResourceRef(ResourceKind.RELATIONSHIP, value.relationship.id)
                )
                for value in unresolved.items
            )
    for name, incoming in (("prerequisite_ids", False), ("dependent_ids", True)):
        if name in fields:
            edges = repo.list_dependency_details(
                scope,
                item.id,
                PageQuery(limit=MAX_CANDIDATES),
                incoming=incoming,
                available_only=available_only,
            )
            _bounded(edges.total)
            data[name] = [
                visible
                for edge in edges.items
                if (
                    visible := _visible_id(
                        view,
                        ResourceKind.WORK_ITEM,
                        edge.dependent_id if incoming else edge.prerequisite_id,
                    )
                )
                is not None
            ]
    if fields & _RESPONSIBILITIES:
        page = repo.list_assignments(
            scope,
            AssignmentQuery(
                work_item_id=item.id,
                limit=MAX_CANDIDATES,
                available_only=not repo.allows_history,
            ),
        )
        _bounded(page.total)
        owner = next(
            (
                value.actor_id
                for value in page.items
                if value.role is AssignmentRole.OWNER
            ),
            None,
        )
        assignees = [
            value.actor_id
            for value in page.items
            if value.role is AssignmentRole.ASSIGNEE
        ]
        inactive = any(
            not actor.active
            for assignment in page.items
            if (actor := repo.get_actor(assignment.actor_id)) is not None
        )
        data.update(
            owner_id=_visible_id(view, ResourceKind.ACTOR, owner) if owner else None,
            assignee_ids=[
                identifier
                for actor_id in assignees
                if (identifier := _visible_id(view, ResourceKind.ACTOR, actor_id))
                is not None
            ],
            assignment_roles=list[JsonValue](
                sorted({value.role.value for value in page.items})
            ),
            unassigned=not assignees,
            unowned=owner is None,
            inactive_responsibility=inactive,
        )
    if fields & _OUTCOME:
        state = work_outcome_state(repo, item)
        data.update(
            verification_status=state.verification.status.value,
            acceptance_state=state.acceptance.state.value,
            stale_evaluation=state.stale,
            required_criterion_failed=state.verification.unsatisfied_required_count > 0,
        )
    if "has_acceptance_criteria" in fields:
        data["has_acceptance_criteria"] = bool(repo.active_criteria(scope, item.id))
    if "has_evidence" in fields:
        evidence = repo.list_evidence_for_baseline(
            scope,
            item.id,
            item.definition_revision,
            EvidenceQuery(limit=1, current_availability=True),
        )
        data["has_evidence"] = bool(evidence.total)
    if "ancestor_ids" in fields:
        ancestors = repo.work_navigation(
            scope,
            item.id,
            HierarchyPage(
                limit=MAX_CANDIDATES,
                archive_state=Visibility.ACTIVE if available_only else Visibility.ANY,
                deletion_state=Visibility.ANY
                if view.visibility is DiscoveryVisibility.HISTORICAL
                else Visibility.ACTIVE,
            ),
            ancestors=True,
        )
        _bounded(ancestors.total)
        data["ancestor_ids"] = [
            identifier
            for ancestor in ancestors.items
            if (identifier := _visible_id(view, ResourceKind.WORK_ITEM, ancestor.id))
            is not None
        ]
    if fields & {"collection_ids", "has_collection"}:
        records = repo.list_members(
            scope,
            HierarchyPage(
                limit=MAX_CANDIDATES,
                archive_state=Visibility.ACTIVE if available_only else Visibility.ANY,
            ),
            work_item_id=item.id,
        )
        _bounded(records.total)
        identifiers: list[JsonValue] = [
            identifier
            for value in records.items
            if view.visible(ResourceRef(ResourceKind.MEMBERSHIP, value.membership.id))
            and (
                identifier := _visible_id(
                    view, ResourceKind.COLLECTION, value.collection.id
                )
            )
            is not None
        ]
        data.update(collection_ids=identifiers, has_collection=bool(identifiers))
    if "structural_leaf" in fields:
        child = repo.list_work_items(
            scope,
            WorkItemQuery(
                parent_id=item.id,
                parent_filtered=True,
                limit=1,
                archive_state=Visibility.ANY,
                include_terminal=True,
            ),
        )
        data["structural_leaf"] = not child.items
    data.update(
        origin=item.provenance.origin.value,
        source_work_item_id=_visible_id(
            view, ResourceKind.WORK_ITEM, item.provenance.source_work_item_id
        )
        if item.provenance.source_work_item_id is not None
        else None,
        deferred=item.deferral is not None,
        root=item.parent_id is None,
    )
    return data


def snapshot_text(document: JsonObject) -> str | None:
    source = document.get("snapshot")
    if not isinstance(source, dict):
        return None
    core = source.get("definition")
    if isinstance(core, dict):
        source = core
    fields = (
        "title",
        "name",
        "description",
        "intent",
        "summary",
        "content",
        "expected_outcome",
    )
    parts = [value for field in fields if isinstance(value := source.get(field), str)]
    details = source.get("details")
    if isinstance(details, dict):
        parts.extend(
            value
            for name in ("decision", "rationale", "observation", "statement")
            if isinstance(value := details.get(name), str)
        )
    return "\n".join(parts) if parts else None


def query_values(
    view: DiscoveryView,
    record: DiscoveryRecord,
    fields: frozenset[str],
    at: datetime,
) -> JsonObject:
    doc, kind = record.document, record.family
    values = {name: doc.get(name) for name in fields}
    visibility = view.availability(record.target) or Availability(False, True)
    values.update(
        archived=visibility.archived,
        deleted=visibility.deleted,
        available=visibility.available,
    )
    if "labels" in fields:
        values["labels"] = [
            str(identifier)
            for identifier in view.repo.discovery_active_labels(
                view.scope, record.target
            )
        ]
    if kind is ResourceFamily.WORK_ITEM and fields & _WORK_FIELDS:
        values.update(_work_values(view, record, fields, at))
    if kind is ResourceFamily.KNOWLEDGE_RECORD:
        scope = doc.get("scope")
        details = doc.get("details")
        values.update(
            scope_kind=scope.get("kind") if isinstance(scope, dict) else None,
            scope_id=scope.get("resource_id") if isinstance(scope, dict) else None,
            decision_status=details.get("status")
            if doc.get("kind") == "decision" and isinstance(details, dict)
            else None,
        )
    if kind is ResourceFamily.ASSIGNMENT:
        values["state"] = "ended" if doc.get("ended_at") is not None else "active"
    if kind in {
        ResourceFamily.RELATIONSHIP,
        ResourceFamily.REVISION,
        ResourceFamily.ACTIVITY_EVENT,
    }:
        for name in ("source", "target"):
            value = typed_ref(doc.get(name))
            if value is not None and view.visible(value):
                values[f"{name}_id"] = str(value.id)
                values[f"{name}_kind"] = value.kind.value
    if kind in {ResourceFamily.REVISION, ResourceFamily.ACTIVITY_EVENT}:
        changes = doc.get(
            "changes" if kind is ResourceFamily.REVISION else "field_changes"
        )
        values["changed_paths"] = (
            [
                change["path"]
                for change in changes
                if isinstance(change, dict) and isinstance(change.get("path"), str)
            ]
            if isinstance(changes, list)
            else []
        )
        if kind is ResourceFamily.REVISION and "snapshot_text" in fields:
            values["snapshot_text"] = snapshot_text(doc)
    return values
