from dataclasses import replace
from datetime import datetime
from uuid import UUID

from work_manager.application.common import canonical, record_activity, write_conflict
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.knowledge.rules import (
    require_available,
    require_knowledge,
)
from work_manager.application.organization.rules import require_active
from work_manager.application.ports import (
    ActivityStore,
    HierarchyStore,
    KnowledgeContextStore,
    RelationshipStore,
    WorkRepository,
)
from work_manager.application.relationships.validation import RelationshipFields
from work_manager.application.validation import CallerContext
from work_manager.core.dependency_graph import (
    RelationshipEdge,
    endpoint_adjacency,
    find_cycle,
    find_path,
)
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.documents import relationship_document
from work_manager.core.knowledge import KnowledgeKind, ScopeKind
from work_manager.core.relationships import (
    RELATIONSHIP_SEMANTICS,
    Relationship,
    RelationshipKind,
)
from work_manager.core.shared import (
    ActivityType,
    JsonValue,
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)

_CYCLE_ERRORS = {
    RelationshipKind.DEPENDS_ON: ErrorCode.DEPENDENCY_CYCLE,
    RelationshipKind.DUPLICATES: ErrorCode.DUPLICATE_CYCLE,
    RelationshipKind.SUPERSEDES: ErrorCode.SUPERSESSION_CYCLE,
}


def canonical_endpoints(
    kind: RelationshipKind, source: UUID, target: UUID
) -> tuple[UUID, UUID]:
    if RELATIONSHIP_SEMANTICS[kind].symmetric and target < source:
        return target, source
    return source, target


def require_relationship(
    repo: WorkRepository,
    scope: UUID,
    identifier: UUID,
    *,
    include_removed: bool = False,
    dependencies_only: bool = False,
    available_only: bool = False,
) -> Relationship:
    value = repo.get_relationship(scope, identifier)
    if (
        value is None
        or (not include_removed and value.deleted_at is not None)
        or (dependencies_only and value.kind is not RelationshipKind.DEPENDS_ON)
        or (
            available_only
            and not DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE).visible(
                ResourceRef(ResourceKind.RELATIONSHIP, identifier)
            )
        )
    ):
        code = (
            ErrorCode.DEPENDENCY_NOT_FOUND
            if dependencies_only
            else ErrorCode.RELATIONSHIP_NOT_FOUND
        )
        raise WorkManagerError(
            code,
            "Relationship was not found in this workspace",
            {"relationship_id": str(identifier)},
        )
    return value


def validated_edges(
    repo: RelationshipStore, scope: UUID, kind: RelationshipKind
) -> list[RelationshipEdge]:
    edges = repo.relationship_edges(scope, kind)
    cycle = find_cycle(endpoint_adjacency(edges))
    if cycle:
        raise WorkManagerError(
            ErrorCode.DEPENDENCY_GRAPH_CORRUPTED,
            "The persisted relationship graph contains a cycle",
            {"kind": kind.value, "cycle": [str(node) for node in cycle]},
        )
    return edges


def validate_relationship_endpoints(
    repo: HierarchyStore,
    scope: UUID,
    kind: RelationshipKind,
    source: UUID,
    target: UUID,
    *,
    legacy: bool = False,
) -> None:
    endpoint_error = (
        ErrorCode.INVALID_DUPLICATE_TARGET
        if legacy and kind is RelationshipKind.DUPLICATES
        else ErrorCode.INVALID_SUPERSESSION
        if legacy
        else ErrorCode.INVALID_RELATIONSHIP_ENDPOINT
    )
    if source == target:
        code = endpoint_error if legacy else ErrorCode.SELF_RELATIONSHIP
        raise WorkManagerError(code, "A relationship requires two distinct work items")
    for identifier in (source, target):
        endpoint = repo.get_work_item(scope, identifier)
        if endpoint is None:
            raise WorkManagerError(
                endpoint_error,
                "Relationship endpoint was not found in this workspace",
                {"work_item_id": str(identifier)},
            )
        require_active(repo, ResourceKind.WORK_ITEM, endpoint)


def validate_new_link(
    repo: RelationshipStore,
    scope: UUID,
    kind: RelationshipKind,
    source: UUID,
    target: UUID,
) -> None:
    semantics = RELATIONSHIP_SEMANTICS[kind]
    if (
        semantics.unique_source
        and repo.intake_relationship(scope, source, kind) is not None
    ):
        raise WorkManagerError(
            ErrorCode.DUPLICATE_TARGET_CONFLICT,
            "Work already has a canonical duplicate target",
        )
    if (
        semantics.unique_target
        and repo.intake_relationship(scope, target, kind, incoming=True) is not None
    ):
        raise WorkManagerError(
            ErrorCode.SUPERSESSION_CONFLICT, "Work already has an active replacement"
        )
    if semantics.acyclic:
        adjacency = endpoint_adjacency(validated_edges(repo, scope, kind))
        path = find_path(adjacency, target, source)
        if path:
            cycle: list[JsonValue] = [str(source), *(str(node) for node in path)]
            raise WorkManagerError(
                _CYCLE_ERRORS[kind],
                "Relationship would form a cycle",
                {"kind": kind.value, "cycle": cycle},
            )


def revise_relationship(
    repo: RelationshipStore,
    current: Relationship,
    proposed: Relationship,
    at: datetime,
) -> Relationship:
    if canonical(relationship_document(current)) == canonical(
        relationship_document(proposed)
    ):
        return current
    result = replace(proposed, updated_at=at, version=current.version + 1)
    if not repo.save_relationship(result, current.version):
        raise write_conflict(current.version)
    return result


def create_relationship_record(
    repo: KnowledgeContextStore,
    scope: UUID,
    actor: UUID,
    kind: RelationshipKind,
    source: UUID,
    target: UUID,
    fields: RelationshipFields,
    ctx: CallerContext,
    *,
    legacy: bool = False,
) -> tuple[Relationship | None, Relationship]:
    return create_typed_relationship_record(
        repo,
        scope,
        actor,
        kind,
        ResourceRef(ResourceKind.WORK_ITEM, source),
        ResourceRef(ResourceKind.WORK_ITEM, target),
        fields,
        ctx,
        legacy=legacy,
    )


def ordered_resource_endpoints(
    kind: RelationshipKind, source: ResourceRef, target: ResourceRef
) -> tuple[ResourceRef, ResourceRef]:
    if RELATIONSHIP_SEMANTICS[kind].symmetric and (
        (target.kind.value, target.id) < (source.kind.value, source.id)
    ):
        return target, source
    return source, target


def is_decision_supersession(relationship: Relationship) -> bool:
    return (
        relationship.kind is RelationshipKind.SUPERSEDES
        and relationship.source.kind is ResourceKind.KNOWLEDGE_RECORD
    )


def validate_typed_link(
    repo: KnowledgeContextStore,
    scope: UUID,
    kind: RelationshipKind,
    source: ResourceRef,
    target: ResourceRef,
    *,
    legacy: bool = False,
    decision_supersession: bool = False,
) -> bool:
    if source.kind is target.kind is ResourceKind.WORK_ITEM:
        if kind in {
            RelationshipKind.DOCUMENTS,
            RelationshipKind.INFORMS,
            RelationshipKind.PRODUCED_BY,
            RelationshipKind.APPLIES_TO,
        }:
            raise WorkManagerError(
                ErrorCode.INVALID_RELATIONSHIP_ENDPOINT,
                "This relationship requires a knowledge source",
            )
        validate_relationship_endpoints(
            repo, scope, kind, source.id, target.id, legacy=legacy
        )
        return True
    if source == target:
        raise WorkManagerError(
            ErrorCode.SELF_RELATIONSHIP, "A relationship requires distinct endpoints"
        )
    work_link = (
        source.kind is ResourceKind.KNOWLEDGE_RECORD
        and target.kind is ResourceKind.WORK_ITEM
        and kind
        in {
            RelationshipKind.RELATES_TO,
            RelationshipKind.DOCUMENTS,
            RelationshipKind.INFORMS,
            RelationshipKind.PRODUCED_BY,
            RelationshipKind.APPLIES_TO,
        }
    )
    knowledge_link = source.kind is target.kind is ResourceKind.KNOWLEDGE_RECORD and (
        kind is RelationshipKind.RELATES_TO
        or (decision_supersession and kind is RelationshipKind.SUPERSEDES)
    )
    if not (work_link or knowledge_link):
        raise WorkManagerError(
            ErrorCode.INVALID_KNOWLEDGE_RELATIONSHIP,
            "Unsupported knowledge relationship endpoints",
        )
    record = require_knowledge(repo, scope, source.id)
    if decision_supersession:
        require_knowledge(repo, scope, target.id, KnowledgeKind.DECISION)
        return False
    require_available(record)
    if knowledge_link:
        require_available(require_knowledge(repo, scope, target.id))
        return False
    item = repo.get_work_item(scope, target.id)
    if item is None:
        raise WorkManagerError(
            ErrorCode.INVALID_RELATIONSHIP_ENDPOINT,
            "Relationship endpoint is unavailable in this workspace",
        )
    require_active(repo, ResourceKind.WORK_ITEM, item)
    if kind is RelationshipKind.DOCUMENTS and record.kind is not KnowledgeKind.DOCUMENT:
        raise WorkManagerError(
            ErrorCode.INVALID_KNOWLEDGE_RELATIONSHIP,
            "Documents requires a document source",
        )
    if kind is RelationshipKind.INFORMS and record.kind not in {
        KnowledgeKind.DECISION,
        KnowledgeKind.FINDING,
    }:
        raise WorkManagerError(
            ErrorCode.INVALID_KNOWLEDGE_RELATIONSHIP,
            "Informs requires a decision or finding source",
        )
    if (
        kind is RelationshipKind.PRODUCED_BY
        and record.provenance.source_work_item_id == item.id
        or kind is RelationshipKind.APPLIES_TO
        and record.scope.kind is ScopeKind.WORK_ITEM
        and record.scope.resource_id == item.id
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_KNOWLEDGE_RELATIONSHIP,
            "The same association is already recorded by provenance or scope",
        )
    return False


def create_typed_relationship_record(
    repo: KnowledgeContextStore,
    scope: UUID,
    actor: UUID,
    kind: RelationshipKind,
    source: ResourceRef,
    target: ResourceRef,
    fields: RelationshipFields,
    ctx: CallerContext,
    *,
    legacy: bool = False,
    decision_supersession: bool = False,
) -> tuple[Relationship | None, Relationship]:
    source, target = ordered_resource_endpoints(kind, source, target)
    work_pair = validate_typed_link(
        repo,
        scope,
        kind,
        source,
        target,
        legacy=legacy,
        decision_supersession=decision_supersession,
    )
    existing = repo.relationship_pair(
        scope,
        kind,
        source.id,
        target.id,
        source_kind=source.kind,
        target_kind=target.kind,
    )
    if existing is not None:
        proposed = replace(
            existing,
            deleted_at=None,
            description=fields.get("description", existing.description),
            reason=fields.get("reason", existing.reason),
            metadata=fields.get("metadata", existing.metadata),
        )
        if existing.deleted_at is None:
            if canonical(relationship_document(existing)) != canonical(
                relationship_document(proposed)
            ):
                raise WorkManagerError(
                    ErrorCode.RELATIONSHIP_ALREADY_EXISTS,
                    "Use an update to change the active relationship",
                    {"relationship_id": str(existing.id)},
                )
            return existing, existing
        if not work_pair:
            raise WorkManagerError(
                ErrorCode.RESOURCE_DELETED,
                "Restore the removed knowledge relationship with its expected version",
                {"relationship_id": str(existing.id)},
            )
        validate_new_link(repo, scope, kind, source.id, target.id)
        return existing, revise_relationship(repo, existing, proposed, utc_now())
    if work_pair:
        validate_new_link(repo, scope, kind, source.id, target.id)
    now = utc_now()
    result = Relationship(
        id=new_id(),
        workspace_id=scope,
        kind=kind,
        source=source,
        target=target,
        created_by=actor,
        created_at=now,
        updated_at=now,
        description=fields.get("description", ""),
        reason=fields.get("reason", ctx.get("reason")),
        metadata=fields.get("metadata", {}),
    )
    repo.add_relationship(result)
    return None, result


def relationship_event(
    kind: RelationshipKind, *, activating: bool, restored: bool = False
) -> ActivityType:
    match kind:
        case RelationshipKind.DUPLICATES:
            return (
                ActivityType.WORK_ITEM_DUPLICATE_MARKED
                if activating
                else ActivityType.WORK_ITEM_DUPLICATE_UNMARKED
            )
        case RelationshipKind.SUPERSEDES:
            return (
                ActivityType.WORK_ITEM_SUPERSEDED
                if activating
                else ActivityType.WORK_ITEM_SUPERSESSION_REMOVED
            )
        case RelationshipKind.DEPENDS_ON:
            if restored:
                return ActivityType.RELATIONSHIP_RESTORED
            return (
                ActivityType.DEPENDENCY_ADDED
                if activating
                else ActivityType.DEPENDENCY_REMOVED
            )
        case _:
            if restored:
                return ActivityType.RELATIONSHIP_RESTORED
            return (
                ActivityType.RELATIONSHIP_CREATED
                if activating
                else ActivityType.RELATIONSHIP_REMOVED
            )


def record_relationship(
    repo: ActivityStore,
    actor: UUID,
    result: Relationship,
    previous: Relationship | None,
    event: ActivityType,
    ctx: CallerContext,
) -> None:
    if previous == result:
        return
    record_activity(
        repo,
        result.workspace_id,
        actor,
        ResourceRef(ResourceKind.RELATIONSHIP, result.id),
        event,
        relationship_document(previous) if previous else {},
        relationship_document(result),
        ctx,
        include_unchanged=("kind", "source", "target"),
        occurred_at=result.updated_at,
    )
