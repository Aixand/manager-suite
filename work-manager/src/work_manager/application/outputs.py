from collections.abc import Callable
from dataclasses import asdict
from typing import TypeVar

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.assignments.results import (
    ActorContext,
    ActorRetirementImpact,
    AssignmentContext,
    WorkAccountabilityContext,
    WorkloadSummary,
)
from work_manager.application.queries import (
    CollectionTree,
    CollectionTreeNode,
    OrganizationContext,
    Page,
    WorkTree,
    WorkTreeNode,
)
from work_manager.application.validation import validate
from work_manager.core.accountability import (
    AccountabilityIssue,
    AccountableWork,
    AncestorResponsibility,
    Assignment,
    AssignmentParticipant,
    ExternalIdentity,
)
from work_manager.core.coordination import DependencyInfo, DependencyReadiness
from work_manager.core.dependency_graph import DependencyNode
from work_manager.core.documents import (
    actor_document,
    assignment_document,
    collection_document,
    external_identity_document,
    lifecycle_defaults_document,
    membership_document,
    relationship_document,
    status_document,
    timestamp,
    transition_document,
    work_blocker_document,
    work_item_document,
    workspace_document,
)
from work_manager.core.history import activity_history_document
from work_manager.core.lifecycle import LifecycleConfiguration, StatusTransition
from work_manager.core.organization import Collection, MemberEntry, Membership
from work_manager.core.outcome_documents import structured_document
from work_manager.core.relationships import Relationship, WorkBlocker
from work_manager.core.shared import ActivityEvent, Actor, JsonObject, Workspace
from work_manager.core.work import StatusDefinition, WorkItem, WorkType
from work_manager.core.workload import ActorWorkload

_WORKSPACE = TypeAdapter(schema.Workspace)
_WORK_ITEM = TypeAdapter(schema.WorkItem)
_WORK_PAGE = TypeAdapter(schema.WorkItemPage)
_MEMBER_PAGE = TypeAdapter(schema.MemberPage)
_ACTIVITY = TypeAdapter(schema.ActivityEvent)
_COLLECTION = TypeAdapter(schema.Collection)
_MEMBERSHIP = TypeAdapter(schema.Membership)
_RELATIONSHIP = TypeAdapter(schema.Relationship)
_WORK_BLOCKER = TypeAdapter(schema.WorkBlocker)
_DEPENDENCY_INFO = TypeAdapter(schema.DependencyInfo)
_READINESS = TypeAdapter(schema.DependencyReadiness)
_STATUS = TypeAdapter(schema.StatusDefinition)
_TRANSITION = TypeAdapter(schema.StatusTransition)
_LIFECYCLE_CONFIG = TypeAdapter(schema.LifecycleConfiguration)
_ACTOR = TypeAdapter(schema.Actor)
_ASSIGNMENT = TypeAdapter(schema.Assignment)
_EXTERNAL_IDENTITY = TypeAdapter(schema.ExternalIdentity)
_ACTOR_WORKLOAD = TypeAdapter(schema.ActorWorkload)
_WORKLOAD_SUMMARY = TypeAdapter(schema.WorkloadSummary)
_ACTOR_CONTEXT = TypeAdapter(schema.ActorContext)
_ASSIGNMENT_CONTEXT = TypeAdapter(schema.AssignmentContext)
_WORK_ACCOUNTABILITY_CONTEXT = TypeAdapter(schema.WorkAccountabilityContext)
_RETIREMENT_IMPACT = TypeAdapter(schema.ActorRetirementImpact)
_ACCOUNTABLE_WORK = TypeAdapter(schema.AccountableWork)
_ACCOUNTABILITY_ISSUE = TypeAdapter(schema.AccountabilityIssue)
T = TypeVar("T")


def export_workspace(workspace: Workspace) -> schema.Workspace:
    return validate(_WORKSPACE, workspace_document(workspace))


def export_work_item(item: WorkItem) -> schema.WorkItem:
    return validate(_WORK_ITEM, work_item_document(item))


def export_dependency_node(value: DependencyNode) -> schema.DependencyNode:
    return {"work_item": export_work_item(value.work_item), "depth": value.depth}


def export_dependency_info(value: DependencyInfo) -> schema.DependencyInfo:
    return _DEPENDENCY_INFO.validate_python(
        {
            **structured_document(value),
            "relationship": export_relationship(value.relationship),
            "satisfied": value.satisfied,
            "inconsistent_completion": value.inconsistent_completion,
        }
    )


def export_dependency_readiness(
    value: DependencyReadiness,
) -> schema.DependencyReadiness:
    return _READINESS.validate_python(
        {
            **structured_document(value),
            "satisfied_count": value.satisfied_count,
            "total_blockers": value.total_blockers,
            "ready": value.ready,
            "truncated": value.truncated,
            "blockers": [
                {
                    **structured_document(blocker),
                    "integrity_error": blocker.integrity_error,
                }
                for blocker in value.blockers
            ],
        }
    )


def export_work_type(value: WorkType) -> schema.WorkType:
    return {
        "id": str(value.id),
        "workspace_id": str(value.workspace_id),
        "key": value.key,
        "name": value.name,
        "active": value.active,
    }


def export_member_entry(value: MemberEntry) -> schema.MemberEntry:
    return {
        "membership": export_membership(value.membership),
        "item": export_work_item(value.item),
        "collection": export_collection(value.collection),
    }


def export_work_tree_node(node: WorkTreeNode) -> schema.WorkTreeNode:
    return {
        "item": export_work_item(node.item),
        "children": [export_work_tree_node(child) for child in node.children],
        "has_more_children": node.has_more_children,
    }


def export_work_tree(tree: WorkTree) -> schema.WorkTree:
    return {
        "roots": [export_work_tree_node(root) for root in tree.roots],
        "truncated": tree.truncated,
    }


def _collection_tree_node(node: CollectionTreeNode) -> schema.CollectionTreeNode:
    return {
        "collection": export_collection(node.collection),
        "children": [_collection_tree_node(child) for child in node.children],
        "has_more_children": node.has_more_children,
    }


def export_collection_tree(tree: CollectionTree) -> schema.CollectionTree:
    return {
        "roots": [_collection_tree_node(root) for root in tree.roots],
        "truncated": tree.truncated,
    }


def export_work_item_page(page: Page[WorkItem]) -> schema.WorkItemPage:
    return validate(_WORK_PAGE, page_document(page, export_work_item))


def export_organization_context(
    value: OrganizationContext,
) -> schema.OrganizationContext:
    return {
        "workspace": export_workspace(value.workspace),
        "item": export_work_item(value.item),
        "parent": export_work_item(value.parent) if value.parent else None,
        "ancestors": export_work_item_page(value.ancestors),
        "children": export_work_item_page(value.children),
        "memberships": validate(
            _MEMBER_PAGE, page_document(value.memberships, export_member_entry)
        ),
    }


def activity_document(event: ActivityEvent) -> JsonObject:
    document: JsonObject = {
        "id": str(event.id),
        "workspace_id": str(event.workspace_id),
        "target": {"kind": event.target.kind.value, "id": str(event.target.id)},
        "event_type": event.event_type.value,
        "actor_id": str(event.actor_id),
        "occurred_at": timestamp(event.occurred_at),
        "changes": event.changes,
    }
    if event.reason is not None:
        document["reason"] = event.reason
    if event.correlation_id is not None:
        document["correlation_id"] = event.correlation_id
    if event.operation_id is not None:
        document["operation_id"] = str(event.operation_id)
        document.update(activity_history_document(event))
    if event.operation_index is not None:
        document["operation_index"] = event.operation_index
    if event.recorded_at is not None:
        document["recorded_at"] = timestamp(event.recorded_at)
    if event.source_actor_id is not None:
        document["source_actor_id"] = str(event.source_actor_id)
    if event.restored_from_revision_id is not None:
        document["restored_from_revision_id"] = str(event.restored_from_revision_id)
    if event.correction:
        document["correction"] = True
    return document


def export_activity(event: ActivityEvent) -> schema.ActivityEvent:
    return validate(_ACTIVITY, activity_document(event))


def export_collection(collection: Collection) -> schema.Collection:
    return validate(_COLLECTION, collection_document(collection))


def export_membership(membership: Membership) -> schema.Membership:
    return validate(_MEMBERSHIP, membership_document(membership))


def export_status_definition(status: StatusDefinition) -> schema.StatusDefinition:
    return validate(_STATUS, status_document(status))


def export_status_transition(rule: StatusTransition) -> schema.StatusTransition:
    return validate(_TRANSITION, transition_document(rule))


def export_lifecycle_configuration(
    config: LifecycleConfiguration,
) -> schema.LifecycleConfiguration:
    return validate(
        _LIFECYCLE_CONFIG,
        {
            "workspace_id": str(config.workspace_id),
            "transition_mode": config.mode.value,
            "version": config.version,
            "defaults": lifecycle_defaults_document(config.defaults),
        },
    )


def export_relationship(relation: Relationship) -> schema.Relationship:
    document = relationship_document(relation)
    if relation.reason is None:
        document.pop("reason")
    if not relation.description:
        document.pop("description")
    if not relation.metadata:
        document.pop("metadata")
    return validate(_RELATIONSHIP, document)


export_intake_relationship = export_relationship


def export_work_blocker(blocker: WorkBlocker) -> schema.WorkBlocker:
    return validate(_WORK_BLOCKER, work_blocker_document(blocker))


def export_actor(actor: Actor) -> schema.Actor:
    return validate(_ACTOR, actor_document(actor))


def export_assignment(assignment: Assignment) -> schema.Assignment:
    return validate(_ASSIGNMENT, assignment_document(assignment))


def export_external_identity(identity: ExternalIdentity) -> schema.ExternalIdentity:
    return validate(
        _EXTERNAL_IDENTITY,
        {
            **external_identity_document(identity),
            "workspace_id": str(identity.workspace_id),
            "actor_id": str(identity.actor_id),
        },
    )


def page_document(page: Page[T], item: Callable[[T], object]) -> dict[str, object]:
    return {
        "items": [item(value) for value in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
        "has_more": page.has_more,
    }


def export_actor_workload(value: ActorWorkload) -> schema.ActorWorkload:
    return validate(
        _ACTOR_WORKLOAD,
        {
            **asdict(value),
            "actor_id": str(value.actor_id),
            "as_of": timestamp(value.as_of),
            "due_soon_until": timestamp(value.due_soon_until),
            "by_role": {role.value: count for role, count in value.by_role.items()},
        },
    )


def export_workload_summary(value: WorkloadSummary) -> schema.WorkloadSummary:
    totals = value.totals
    return validate(
        _WORKLOAD_SUMMARY,
        {
            "scope": value.scope.value,
            "scope_id": str(value.scope_id),
            "as_of": timestamp(value.as_of),
            "due_soon_until": timestamp(value.due_soon_until),
            "totals": {
                **asdict(totals),
                "by_role": {
                    role.value: count for role, count in totals.by_role.items()
                },
            },
            "actors": page_document(value.actors, export_actor_workload),
        },
    )


def export_accountability_issue(
    value: AccountabilityIssue,
) -> schema.AccountabilityIssue:
    return validate(
        _ACCOUNTABILITY_ISSUE,
        {
            "work_item_id": str(value.work_item_id),
            "kind": value.kind.value,
            "role": value.role.value,
            "actor_id": str(value.actor_id) if value.actor_id is not None else None,
            "assignment_id": str(value.assignment_id)
            if value.assignment_id is not None
            else None,
        },
    )


def export_assignment_participant(
    value: AssignmentParticipant,
) -> schema.AssignmentParticipant:
    return {
        "actor": export_actor(value.actor),
        "assignment": export_assignment(value.assignment),
    }


def _ancestor_document(value: AncestorResponsibility) -> schema.AncestorResponsibility:
    return {
        "participant": export_assignment_participant(value.participant),
        "depth": value.depth,
        "ancestor_id": str(value.ancestor_id),
    }


def export_work_accountability(value: AccountableWork) -> schema.AccountableWork:
    return validate(
        _ACCOUNTABLE_WORK,
        {
            "work_item": export_work_item(value.work_item),
            "owner": export_assignment_participant(value.owner)
            if value.owner is not None
            else None,
            "participants": [
                export_assignment_participant(person) for person in value.participants
            ],
            "issues": [export_accountability_issue(issue) for issue in value.issues],
            "truncated": value.truncated,
        },
    )


def export_actor_context(value: ActorContext) -> schema.ActorContext:
    return validate(
        _ACTOR_CONTEXT,
        {
            "actor": export_actor(value.actor),
            "external_identities": page_document(
                value.external_identities, export_external_identity
            ),
            "active_assignments": page_document(
                value.active_assignments, export_assignment
            ),
            "workload": export_actor_workload(value.workload),
            "recent_activity": page_document(value.recent_activity, export_activity),
            "accountability_issues": page_document(
                value.accountability_issues, export_accountability_issue
            ),
            "truncated": value.truncated,
        },
    )


def export_work_accountability_context(
    value: WorkAccountabilityContext,
) -> schema.WorkAccountabilityContext:
    return validate(
        _WORK_ACCOUNTABILITY_CONTEXT,
        {
            "accountability": export_work_accountability(value.accountability),
            "assignments": page_document(value.assignments, export_assignment),
            "ancestor_responsibilities": page_document(
                value.ancestor_responsibilities, _ancestor_document
            ),
            "accountability_issues": page_document(
                value.accountability_issues, export_accountability_issue
            ),
            "ancestor_depth_truncated": value.ancestor_depth_truncated,
            "truncated": value.truncated,
        },
    )


def export_assignment_context(value: AssignmentContext) -> schema.AssignmentContext:
    return validate(
        _ASSIGNMENT_CONTEXT,
        {
            "assignment": export_assignment(value.assignment),
            "work_item": export_work_item(value.work_item),
            "actor": export_actor(value.actor),
            "created_by": export_actor(value.created_by),
            "ended_by": export_actor(value.ended_by)
            if value.ended_by is not None
            else None,
            "delegated_from": export_assignment(value.delegated_from)
            if value.delegated_from is not None
            else None,
            "recent_activity": page_document(value.recent_activity, export_activity),
            "truncated": value.truncated,
        },
    )


def export_actor_retirement_impact(
    value: ActorRetirementImpact,
) -> schema.ActorRetirementImpact:
    return validate(
        _RETIREMENT_IMPACT,
        {
            "actor": export_actor(value.actor),
            "outstanding_owned_work": page_document(
                value.outstanding_owned_work, export_work_item
            ),
            "outstanding_assigned_work": page_document(
                value.outstanding_assigned_work, export_work_item
            ),
            "other_active_responsibilities": page_document(
                value.other_active_responsibilities, export_assignment
            ),
            "required_default_references": list(value.required_default_references),
            "affected_projects": page_document(value.affected_projects, str),
            "affected_collections": page_document(value.affected_collections, str),
            "truncated": value.truncated,
        },
    )
