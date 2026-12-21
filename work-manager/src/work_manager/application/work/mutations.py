from dataclasses import dataclass, field, replace
from datetime import datetime
from uuid import UUID

from work_manager.application.common import (
    canonical,
    invalid_reference,
    record_activity,
    require_defaults,
    write_conflict,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.organization.rules import validate_parent
from work_manager.application.outcomes.baseline import capture_baseline
from work_manager.application.outcomes.validation import CreateCriterion
from work_manager.application.ports import (
    ItemMutationStore,
    LifecycleStore,
    WorkRepository,
)
from work_manager.application.reference_validation import checked_references
from work_manager.application.validation import CallerContext
from work_manager.core.documents import (
    planning_document,
    provenance_document,
    reference_documents,
    work_item_document,
)
from work_manager.core.organization import position_between
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import AcceptanceCriterion
from work_manager.core.planning import Planning
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
    Title,
    empty_metadata,
    new_id,
)
from work_manager.core.work import (
    ExternalReference,
    Provenance,
    StatusCategory,
    WorkItem,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkDraft:
    title: str
    type_id: UUID
    description: str = ""
    parent_id: UUID | None = None
    metadata: JsonObject = field(default_factory=empty_metadata)
    provenance: Provenance = field(default_factory=Provenance)
    references: tuple[ExternalReference, ...] = ()

    planning: Planning | None = None
    intent: str | None = None
    expected_outcome: str | None = None
    criteria: tuple[CreateCriterion, ...] = ()

    def document(self) -> JsonObject:
        # Retain the fingerprint of successful Milestone 01/02 creation requests.
        data: JsonObject = {
            "title": self.title,
            "description": self.description,
            "type_id": str(self.type_id),
            "metadata": self.metadata,
            "provenance": provenance_document(self.provenance),
        }
        if self.parent_id is not None:
            data["parent_id"] = str(self.parent_id)
        if self.references:
            data["references"] = reference_documents(self.references)
        if self.planning is not None:
            data["planning"] = planning_document(self.planning)
        return data


def validate_provenance(
    repo: WorkRepository, workspace_id: UUID, provenance: Provenance
) -> None:
    if provenance.source_actor_id is not None:
        source_actor = repo.get_actor(provenance.source_actor_id)
        if source_actor is None or source_actor.workspace_id != workspace_id:
            raise invalid_reference("provenance.source_actor_id")
    if (
        provenance.source_work_item_id is not None
        and repo.get_work_item(workspace_id, provenance.source_work_item_id) is None
    ):
        raise invalid_reference("provenance.source_work_item_id")
    if (
        provenance.source_knowledge_record_id is not None
        and repo.get_knowledge(workspace_id, provenance.source_knowledge_record_id)
        is None
    ):
        raise invalid_reference("provenance.source_knowledge_record_id")


def create_item(
    repo: WorkRepository,
    workspace_id: UUID,
    actor: UUID,
    draft: WorkDraft,
    event: ActivityType,
    ctx: CallerContext,
    now: datetime,
) -> WorkItem:
    validate_parent(repo, ResourceKind.WORK_ITEM, workspace_id, draft.parent_id)
    work_type = repo.get_work_type(workspace_id, draft.type_id)
    if work_type is None or not work_type.active:
        raise invalid_reference("type_id")
    status = repo.get_status(
        workspace_id, require_defaults(repo, workspace_id).status_id
    )
    if status is None or not status.active:
        raise invalid_reference("status_id")
    provenance = replace(
        draft.provenance, references=checked_references(draft.provenance.references)
    )
    validate_provenance(repo, workspace_id, provenance)
    position = position_between(
        repo.last_position(ResourceKind.WORK_ITEM, workspace_id, draft.parent_id), None
    )
    item = WorkItem(
        id=new_id(),
        workspace_id=workspace_id,
        title=Title(draft.title),
        description=draft.description,
        intent=draft.intent,
        expected_outcome=draft.expected_outcome,
        type_id=work_type.id,
        status_id=status.id,
        created_by=actor,
        created_at=now,
        updated_at=now,
        provenance=provenance,
        references=checked_references(draft.references),
        parent_id=draft.parent_id,
        position=position,
        metadata=draft.metadata,
        planning=draft.planning,
    )
    repo.add_work_item(item)
    criteria: list[AcceptanceCriterion] = []
    for definition in draft.criteria:
        criterion = AcceptanceCriterion(
            id=new_id(),
            workspace_id=workspace_id,
            work_item_id=item.id,
            title=definition["title"],
            description=definition.get("description", ""),
            required=definition.get("required", True),
            position=position_between(
                criteria[-1].position if criteria else None, None
            ),
            created_at=now,
            updated_at=now,
            created_by=actor,
            metadata=definition.get("metadata", {}),
        )
        repo.add_criterion(criterion)
        criteria.append(criterion)
    capture_baseline(repo, item, actor, now)
    initial_estimate = item.planning.estimated_minutes if item.planning else None
    creation_changes: JsonObject | None = (
        {"estimated_minutes": {"before": None, "after": initial_estimate}}
        if initial_estimate is not None
        else None
    )
    record_activity(
        repo,
        workspace_id,
        actor,
        ResourceRef(ResourceKind.WORK_ITEM, item.id),
        event,
        {},
        work_item_document(item),
        ctx,
        extra_changes=creation_changes,
    )
    for criterion in criteria:
        record_activity(
            repo,
            workspace_id,
            actor,
            ResourceRef(ResourceKind.ACCEPTANCE_CRITERION, criterion.id),
            ActivityType.CRITERION_CREATED,
            {},
            outcome_document(criterion),
            ctx,
            occurred_at=now,
        )
    return item


def category(repo: LifecycleStore, item: WorkItem) -> StatusCategory:
    status = repo.get_status(item.workspace_id, item.status_id)
    if status is None:
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_ERROR,
            "The work item's lifecycle status is unavailable",
        )
    return status.category


def definition_changed(before: WorkItem, after: WorkItem) -> bool:
    return (
        before.title,
        before.description,
        before.intent,
        before.expected_outcome,
        before.type_id,
        before.references,
    ) != (
        after.title,
        after.description,
        after.intent,
        after.expected_outcome,
        after.type_id,
        after.references,
    )


def validate_definition(
    repo: LifecycleStore, before: WorkItem, after: WorkItem
) -> bool:
    changed = definition_changed(before, after)
    if (changed or before.maturity != after.maturity) and category(
        repo, before
    ).terminal:
        raise WorkManagerError(
            ErrorCode.TERMINAL_WORK_ITEM,
            "Reopen terminal work before changing its definition or maturity",
        )
    return changed


def save_item(
    repo: ItemMutationStore,
    current: WorkItem,
    proposed: WorkItem,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
    now: datetime,
    *,
    extra: JsonObject | None = None,
    occurred_at: datetime | None = None,
    changed_criteria: bool = False,
    target: ResourceRef | None = None,
    restored_from_revision_id: UUID | None = None,
) -> WorkItem:
    before, after = work_item_document(current), work_item_document(proposed)
    if not extra and not changed_criteria and canonical(before) == canonical(after):
        return current
    definition = validate_definition(repo, current, proposed)
    if changed_criteria and category(repo, current).terminal:
        raise WorkManagerError(
            ErrorCode.TERMINAL_WORK_ITEM,
            "Reopen terminal work before changing acceptance criteria",
        )
    definition = definition or changed_criteria
    if definition:
        capture_baseline(repo, current, actor, now)
    updated = replace(
        proposed,
        version=current.version + 1,
        updated_at=now,
        definition_revision=current.definition_revision + int(definition),
    )
    if not repo.save_work_item(updated, current.version):
        raise write_conflict(current.version)
    if definition:
        capture_baseline(repo, updated, actor, now)
    record_activity(
        repo,
        current.workspace_id,
        actor,
        target or ResourceRef(ResourceKind.WORK_ITEM, current.id),
        event,
        before,
        work_item_document(updated),
        ctx,
        extra_changes=extra,
        occurred_at=occurred_at,
        restored_from_revision_id=restored_from_revision_id,
        include_unchanged=("position",)
        if event is ActivityType.WORK_ITEM_MOVED
        else (),
    )
    return updated
