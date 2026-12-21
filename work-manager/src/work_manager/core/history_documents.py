from typing import TypeAlias

from work_manager.core.accountability import Assignment
from work_manager.core.documents import (
    actor_document,
    assignment_document,
    collection_document,
    membership_document,
    relationship_document,
    status_document,
    transition_document,
    work_blocker_document,
    work_item_document,
    workspace_document,
)
from work_manager.core.history import Snapshot
from work_manager.core.knowledge import KnowledgeRecord
from work_manager.core.knowledge_documents import knowledge_document
from work_manager.core.lifecycle import StatusTransition
from work_manager.core.organization import Collection, Membership
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import AcceptanceCriterion, Evidence
from work_manager.core.relationships import Relationship, WorkBlocker
from work_manager.core.shared import Actor, ResourceKind, ResourceRef, Workspace
from work_manager.core.work import StatusDefinition, WorkItem

SnapshotResource: TypeAlias = (
    Workspace
    | WorkItem
    | Collection
    | Membership
    | Actor
    | Assignment
    | Relationship
    | StatusDefinition
    | StatusTransition
    | KnowledgeRecord
    | AcceptanceCriterion
    | WorkBlocker
    | Evidence
)

WORK_DEFINITION_FIELDS = frozenset(
    {
        "title",
        "description",
        "intent",
        "expected_outcome",
        "type_id",
        "references",
        "criteria",
    }
)
CRITERION_DEFINITION_FIELDS = frozenset(
    {"title", "description", "required", "removed_at", "criterion", "criteria"}
)


def definition_fields(kind: ResourceKind) -> frozenset[str]:
    if kind is ResourceKind.WORK_ITEM:
        return WORK_DEFINITION_FIELDS
    if kind is ResourceKind.ACCEPTANCE_CRITERION:
        return CRITERION_DEFINITION_FIELDS
    return frozenset()


def snapshot_for(resource: SnapshotResource) -> Snapshot:
    definition = content = None
    if isinstance(resource, Workspace):
        return Snapshot(
            resource.id,
            ResourceRef(ResourceKind.WORKSPACE, resource.id),
            resource.version,
            workspace_document(resource),
        )
    if isinstance(resource, WorkItem):
        kind, data = ResourceKind.WORK_ITEM, work_item_document(resource)
        definition = resource.definition_revision
    elif isinstance(resource, Collection):
        kind, data = ResourceKind.COLLECTION, collection_document(resource)
    elif isinstance(resource, Membership):
        kind, data = ResourceKind.MEMBERSHIP, membership_document(resource)
    elif isinstance(resource, Actor):
        kind, data = ResourceKind.ACTOR, actor_document(resource)
    elif isinstance(resource, Assignment):
        kind, data = ResourceKind.ASSIGNMENT, assignment_document(resource)
    elif isinstance(resource, Relationship):
        kind, data = ResourceKind.RELATIONSHIP, relationship_document(resource)
    elif isinstance(resource, StatusDefinition):
        kind, data = ResourceKind.STATUS_DEFINITION, status_document(resource)
    elif isinstance(resource, StatusTransition):
        kind, data = ResourceKind.STATUS_TRANSITION, transition_document(resource)
    elif isinstance(resource, KnowledgeRecord):
        kind, data = ResourceKind.KNOWLEDGE_RECORD, knowledge_document(resource)
        content = resource.content_revision
    elif isinstance(resource, AcceptanceCriterion):
        kind, data = ResourceKind.ACCEPTANCE_CRITERION, outcome_document(resource)
    elif isinstance(resource, WorkBlocker):
        kind, data = ResourceKind.WORK_BLOCKER, work_blocker_document(resource)
    else:
        kind = ResourceKind.EVIDENCE
        # Only availability is versioned. The immutable evidence row owns the claim.
        full = outcome_document(resource)
        data = {
            key: full[key]
            for key in (
                "id",
                "workspace_id",
                "work_item_id",
                "definition_revision",
                "version",
                "recorded_at",
                "status",
                "state_changed_at",
                "state_changed_by",
                "state_reason",
            )
        }
    return Snapshot(
        resource.workspace_id,
        ResourceRef(kind, resource.id),
        resource.version,
        data,
        definition,
        content,
    )
