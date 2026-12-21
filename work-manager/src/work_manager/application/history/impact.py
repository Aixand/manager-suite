from dataclasses import dataclass, replace
from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.actors import require_participant
from work_manager.application.assignments.queries import page_query
from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.restoration import (
    WorkRestoration,
    restoration_stale_targets,
)
from work_manager.application.history.revisions import Target, require_history_target
from work_manager.application.history.validation import ID, history_target
from work_manager.application.intake.mutations import refine_item_content
from work_manager.application.intake.validation import RefinementPatch
from work_manager.application.knowledge.queries import KnowledgeQuery
from work_manager.application.knowledge.records import propose_knowledge_update
from work_manager.application.knowledge.results import ApplicabilityOptions
from work_manager.application.knowledge.rules import (
    require_knowledge,
    validate_knowledge_content_change,
)
from work_manager.application.knowledge.validation import KnowledgePatch
from work_manager.application.organization.rules import require_active
from work_manager.application.outcomes.definitions import require_criterion
from work_manager.application.outcomes.records import require_evidence, require_result
from work_manager.application.outcomes.validation import CriterionPatch
from work_manager.application.ports import KnowledgeLinkStore, Storage, WorkRepository
from work_manager.application.queries import AssignmentQuery, PageQuery, WorkItemQuery
from work_manager.application.relationships.dependency_impact import (
    dependency_edge_impact,
    prerequisite_change_impact,
)
from work_manager.application.relationships.rules import require_relationship
from work_manager.application.validation import Pagination, WorkspacePatch, validate
from work_manager.application.work.mutations import category, validate_definition
from work_manager.core.coordination import DependencyChangeKind, PrerequisiteOverride
from work_manager.core.dependency_graph import GraphLimits
from work_manager.core.documents import work_item_document, workspace_document
from work_manager.core.history import FieldChange, diff_documents
from work_manager.core.history_documents import definition_fields
from work_manager.core.history_links import HistoryRelation
from work_manager.core.knowledge_documents import knowledge_document
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import CriterionAssessment, OutcomeAssessment
from work_manager.core.shared import ResourceKind, ResourceRef, Title
from work_manager.core.work import StatusCategory

ChangeCategory = Literal[
    "work_definition",
    "acceptance_criterion",
    "knowledge_content",
    "decision_supersession",
    "assumption_contradiction",
    "dependency",
    "prerequisite_reopening",
    "actor_deactivation",
    "evidence_invalidation",
    "assessment_replacement",
    "result_supersession",
    "revision_restoration",
]
PreviewPatch = RefinementPatch | WorkspacePatch | CriterionPatch | KnowledgePatch
_CATEGORY = TypeAdapter(ChangeCategory)
_WORK = TypeAdapter(RefinementPatch)
_CRITERION = TypeAdapter(CriterionPatch)
_KNOWLEDGE = TypeAdapter(KnowledgePatch)
_WORKSPACE = TypeAdapter(WorkspacePatch)


@dataclass(frozen=True, slots=True)
class ImpactEntry:
    target: ResourceRef
    reason: str


@dataclass(frozen=True, slots=True)
class ChangeImpact:
    target: ResourceRef
    observed_version: int | None
    proposed_changes: tuple[FieldChange, ...]
    directly_affected: tuple[ImpactEntry, ...]
    potentially_affected: tuple[ImpactEntry, ...]
    diagnostics: tuple[str, ...]
    truncated: bool


def _assessment_kind(value: CriterionAssessment | OutcomeAssessment) -> ResourceKind:
    return (
        ResourceKind.CRITERION_ASSESSMENT
        if isinstance(value, CriterionAssessment)
        else ResourceKind.OUTCOME_ASSESSMENT
    )


def _knowledge_dependents(
    repo: KnowledgeLinkStore, scope: UUID, target: ResourceRef, page: PageQuery
) -> tuple[list[ImpactEntry], bool]:
    candidates = repo.list_work_items(
        scope, WorkItemQuery(limit=page.limit, offset=page.offset)
    )
    potential: list[ImpactEntry] = []
    for item in candidates.items:
        found = repo.applicable_knowledge(
            scope,
            item,
            KnowledgeQuery(limit=1),
            ApplicabilityOptions(exclude_historical_decisions=False),
            record_id=target.id,
        )
        if found.total:
            potential.append(
                ImpactEntry(
                    ResourceRef(ResourceKind.WORK_ITEM, item.id),
                    "knowledge_applicability",
                )
            )
    return potential, candidates.has_more


def _dependency_effects(
    repo: WorkRepository,
    scope: UUID,
    target: ResourceRef,
    kind: ChangeCategory,
    limit: int,
) -> tuple[list[ImpactEntry], list[ImpactEntry], bool]:
    limits = GraphLimits(max_nodes=limit + 1)
    if target.kind is ResourceKind.RELATIONSHIP:
        relation = require_relationship(repo, scope, target.id, dependencies_only=True)
        affected = dependency_edge_impact(
            repo,
            scope,
            relation.source.id,
            relation.target.id,
            limits,
            adding=False,
            relationship_id=relation.id,
        )
    else:
        reopening = kind == "prerequisite_reopening"
        if reopening:
            current = require_work_item(repo, scope, target.id)
            if category(repo, current) is not StatusCategory.COMPLETED:
                raise WorkManagerError(
                    ErrorCode.INVALID_SOURCE_STATUS,
                    "The prerequisite must be completed",
                )
        affected = prerequisite_change_impact(
            repo,
            scope,
            target.id,
            limits,
            DependencyChangeKind.REOPEN_PREREQUISITE if reopening else None,
            PrerequisiteOverride(category=StatusCategory.PENDING)
            if reopening
            else None,
        )
    direct = [
        ImpactEntry(
            ResourceRef(ResourceKind.WORK_ITEM, entry.dependent_id),
            "dependency_becomes_unsatisfied"
            if entry.became_unsatisfied
            else "direct_dependency",
        )
        for entry in affected.direct_dependents
    ]
    potential = [
        ImpactEntry(
            ResourceRef(ResourceKind.WORK_ITEM, value.work_item.id),
            "transitive_dependency",
        )
        for value in affected.transitive_dependents
    ]
    return direct, potential, affected.truncated


def _related_impacts(
    repo: WorkRepository,
    scope: UUID,
    target: ResourceRef,
    kind: ChangeCategory,
    page: PageQuery,
) -> tuple[list[ImpactEntry], list[ImpactEntry], bool]:
    direct: list[ImpactEntry] = []
    potential: list[ImpactEntry] = []
    truncated = False
    if kind in {
        "work_definition",
        "acceptance_criterion",
        "revision_restoration",
    } and target.kind in {ResourceKind.WORK_ITEM, ResourceKind.ACCEPTANCE_CRITERION}:
        work_id = (
            require_criterion(repo, scope, target.id, include_removed=True).work_item_id
            if target.kind is ResourceKind.ACCEPTANCE_CRITERION
            else target.id
        )
        item = require_work_item(repo, scope, work_id)
        direct = [
            ImpactEntry(ref, "definition_revision_would_change")
            for ref in restoration_stale_targets(
                repo, WorkRestoration(item, item, (), True)
            )
        ]
        links = repo.history_neighbors(
            scope, ResourceRef(ResourceKind.WORK_ITEM, item.id), None, page.limit + 1
        )
        truncated = len(links) > page.limit
        potential = [
            ImpactEntry(link.target, link.relation.value)
            for link in links
            if link.relation
            in {
                HistoryRelation.RELATED_KNOWLEDGE,
                HistoryRelation.DERIVED_WORK,
                HistoryRelation.RELATIONSHIP,
            }
        ]
    elif kind in {"dependency", "prerequisite_reopening"}:
        direct, potential, truncated = _dependency_effects(
            repo, scope, target, kind, page.limit
        )
    elif kind == "actor_deactivation":
        require_participant(repo, scope, target.id)
        assignments = repo.list_assignments(
            scope,
            AssignmentQuery(
                actor_id=target.id,
                limit=page.limit,
                offset=page.offset,
            ),
        )
        direct = [
            ImpactEntry(
                ResourceRef(ResourceKind.ASSIGNMENT, assignment.id),
                "active_responsibility",
            )
            for assignment in assignments.items
        ]
        projects, collections = repo.affected_resources(
            scope, WorkItemQuery(actor_id=target.id, include_terminal=False), page
        )
        potential = [
            *(
                ImpactEntry(
                    ResourceRef(ResourceKind.WORK_ITEM, value), "affected_project"
                )
                for value in projects.items
            ),
            *(
                ImpactEntry(
                    ResourceRef(ResourceKind.COLLECTION, value),
                    "affected_collection",
                )
                for value in collections.items
            ),
        ]
        truncated = assignments.has_more or projects.has_more or collections.has_more
    elif kind == "evidence_invalidation":
        require_evidence(repo, scope, target.id)
        assessed = repo.assessment_evidence_impact(scope, target.id, page)
        accepted = repo.acceptance_evidence_impact(scope, target.id, page)
        direct = [
            *(
                ImpactEntry(
                    ResourceRef(_assessment_kind(value), value.id),
                    "assessment_uses_evidence",
                )
                for value in assessed.items
            ),
            *(
                ImpactEntry(
                    ResourceRef(ResourceKind.OUTCOME_ACCEPTANCE, value.id),
                    "acceptance_uses_evidence",
                )
                for value in accepted.items
            ),
        ]
        truncated = assessed.has_more or accepted.has_more
    elif kind == "assessment_replacement":
        assessment = repo.get_assessment(scope, target.id)
        if assessment is None:
            raise WorkManagerError(
                ErrorCode.ASSESSMENT_NOT_FOUND, "Assessment was not found"
            )
        if isinstance(assessment, CriterionAssessment):
            latest = repo.latest_assessment(
                scope, assessment.work_item_id, assessment.definition_revision, None
            )
            if (
                isinstance(latest, OutcomeAssessment)
                and assessment.id in latest.criterion_assessment_ids
            ):
                direct.append(
                    ImpactEntry(
                        ResourceRef(ResourceKind.OUTCOME_ASSESSMENT, latest.id),
                        "outcome_uses_criterion_assessment",
                    )
                )
        else:
            acceptance = repo.latest_acceptance(scope, assessment.work_item_id)
            if (
                acceptance is not None
                and acceptance.outcome_assessment_id == assessment.id
            ):
                direct.append(
                    ImpactEntry(
                        ResourceRef(ResourceKind.OUTCOME_ACCEPTANCE, acceptance.id),
                        "acceptance_uses_outcome_assessment",
                    )
                )
    elif kind == "result_supersession":
        require_result(repo, scope, target.id)
        evidence, assessments, decisions = repo.work_result_impact(
            scope, target.id, page
        )
        direct = [
            *(
                ImpactEntry(
                    ResourceRef(ResourceKind.EVIDENCE, value.id),
                    "evidence_uses_work_result",
                )
                for value in evidence.items
            ),
            *(
                ImpactEntry(
                    ResourceRef(_assessment_kind(value), value.id),
                    "assessment_uses_work_result",
                )
                for value in assessments.items
            ),
            *(
                ImpactEntry(
                    ResourceRef(ResourceKind.OUTCOME_ACCEPTANCE, value.id),
                    "acceptance_uses_work_result",
                )
                for value in decisions.items
            ),
        ]
        truncated = evidence.has_more or assessments.has_more or decisions.has_more
    elif target.kind is ResourceKind.KNOWLEDGE_RECORD:
        require_knowledge(repo, scope, target.id)
        potential, truncated = _knowledge_dependents(repo, scope, target, page)
    return direct, potential, truncated


def _impact(
    repo: WorkRepository,
    scope: UUID,
    target: ResourceRef,
    kind: ChangeCategory,
    page: PageQuery,
    changes: tuple[FieldChange, ...] = (),
) -> ChangeImpact:
    current = repo.history_current(scope, target)
    direct, potential, truncated = _related_impacts(repo, scope, target, kind, page)
    return ChangeImpact(
        target,
        current.version if current else None,
        changes,
        tuple(dict.fromkeys(direct))[: page.limit],
        tuple(dict.fromkeys(potential))[: page.limit],
        (),
        truncated
        or len(direct) > page.limit
        or len(potential) > page.limit
        or page.offset > 0,
    )


@dataclass(slots=True)
class HistoryImpactOperations:
    _storage: Storage

    def get_change_impact(
        self,
        workspace_id: UUID,
        target: Target,
        category: ChangeCategory,
        query: Pagination | None = None,
    ) -> ChangeImpact:
        scope, ref, kind = (
            validate(ID, workspace_id),
            history_target(target),
            validate(_CATEGORY, category),
        )
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            return _impact(repo, scope, ref, kind, page)

    def preview_definition_change(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        patch: RefinementPatch,
        query: Pagination | None = None,
    ) -> ChangeImpact:
        return self.preview_resource_change(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, work_item_id),
            patch,
            query,
        )

    def preview_resource_change(
        self,
        workspace_id: UUID,
        target: Target,
        patch: PreviewPatch,
        query: Pagination | None = None,
    ) -> ChangeImpact:
        scope, ref = validate(ID, workspace_id), history_target(target)
        page = page_query(query)
        with self._storage.transaction() as repo:
            workspace = require_workspace(repo, scope)
            require_history_target(repo, scope, ref)
            material = False
            change_kind: ChangeCategory = "revision_restoration"
            if ref.kind is ResourceKind.WORK_ITEM:
                work = require_work_item(repo, scope, ref.id)
                require_active(repo, ResourceKind.WORK_ITEM, work)
                changed = refine_item_content(work, validate(_WORK, patch))
                material = validate_definition(repo, work, changed)
                before, after = work_item_document(work), work_item_document(changed)
                change_kind = "work_definition"
            elif ref.kind is ResourceKind.ACCEPTANCE_CRITERION:
                criterion = require_criterion(repo, scope, ref.id)
                data = validate(_CRITERION, patch)
                updated = replace(criterion, **data)
                work = require_work_item(repo, scope, criterion.work_item_id)
                require_active(repo, ResourceKind.WORK_ITEM, work)
                before, after = outcome_document(criterion), outcome_document(updated)
                material = any(
                    before[key] != after[key]
                    for key in ("title", "description", "required")
                )
                if material and category(repo, work).terminal:
                    raise WorkManagerError(
                        ErrorCode.TERMINAL_WORK_ITEM,
                        "Reopen terminal work before changing criteria",
                    )
                change_kind = "acceptance_criterion"
            elif ref.kind is ResourceKind.KNOWLEDGE_RECORD:
                record = require_knowledge(repo, scope, ref.id)
                changed_knowledge = propose_knowledge_update(
                    record, validate(_KNOWLEDGE, patch)
                )
                material = validate_knowledge_content_change(record, changed_knowledge)
                before, after = (
                    knowledge_document(record),
                    knowledge_document(changed_knowledge),
                )
                change_kind = "knowledge_content"
            elif ref.kind is ResourceKind.WORKSPACE:
                workspace_data = validate(_WORKSPACE, patch)
                current = replace(
                    workspace,
                    name=Title(workspace_data["name"])
                    if "name" in workspace_data
                    else workspace.name,
                    description=workspace_data.get(
                        "description", workspace.description
                    ),
                    metadata=workspace_data.get("metadata", workspace.metadata),
                )
                before, after = (
                    workspace_document(workspace),
                    workspace_document(current),
                )
            else:
                raise WorkManagerError(
                    ErrorCode.RESTORATION_NOT_SUPPORTED,
                    "This resource has no supported preview patch",
                )
            changes = diff_documents(
                before, after, definition_fields=definition_fields(ref.kind)
            )
            if material:
                return _impact(repo, scope, ref, change_kind, page, changes)
            current_state = repo.history_current(scope, ref)
            return ChangeImpact(
                ref,
                current_state.version if current_state else None,
                changes,
                (),
                (),
                (),
                False,
            )
