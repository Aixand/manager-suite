from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import (
    check_version,
    record_activity,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    write_conflict,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.revisions import (
    Target,
    numbered_revision,
    require_revision,
)
from work_manager.application.history.validation import (
    ID,
    RESTORE,
    RestorationInput,
    history_target,
)
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.knowledge.rules import (
    merged_details,
    require_available,
    require_knowledge,
    save_knowledge,
    validate_knowledge_content_change,
    validate_scope,
)
from work_manager.application.knowledge.validation import KnowledgeScopeInput, to_scope
from work_manager.application.organization.rules import require_active
from work_manager.application.outcomes.baseline import (
    capture_baseline,
    require_baseline,
)
from work_manager.application.outcomes.definitions import require_criterion
from work_manager.application.ports import OutcomeStore, Storage, WorkRepository
from work_manager.application.reference_validation import checked_references
from work_manager.application.validation import (
    CallerContext,
    ExternalReferenceInput,
    to_references,
    validate,
)
from work_manager.application.work.mutations import (
    category,
    save_item,
    validate_definition,
)
from work_manager.core.documents import work_item_document, workspace_document
from work_manager.core.history import (
    FieldChange,
    Revision,
    RevisionKind,
    diff_documents,
)
from work_manager.core.history_documents import WORK_DEFINITION_FIELDS
from work_manager.core.history_links import HistoryLink, HistoryRelation
from work_manager.core.knowledge import KnowledgeRecord
from work_manager.core.knowledge_documents import knowledge_content, knowledge_document
from work_manager.core.outcomes import AcceptanceCriterion, CriterionAssessment
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
    Title,
    Workspace,
    utc_now,
)
from work_manager.core.work import WorkItem

_SCOPE = TypeAdapter(KnowledgeScopeInput)
_REFERENCES = TypeAdapter(list[ExternalReferenceInput])
_SPECIAL = (
    "/status_id",
    "/planning",
    "/progress",
    "/parent_id",
    "/position",
    "/archived_at",
    "/deleted_at",
    "/provenance",
    "/transition_mode",
    "/lifecycle_defaults",
    "/defaults",
    "/ownership",
    "/assignments",
    "/relationships",
    "/verification",
    "/acceptance",
    "/evidence",
)


@dataclass(frozen=True, slots=True)
class RestorationPreview:
    source: Revision
    current_version: int | None
    expected_version: int | None
    definition_revision: int | None
    content_revision: int | None
    eligible_paths: tuple[str, ...]
    unchanged_paths: tuple[str, ...]
    specialized_paths: tuple[str, ...]
    changes: tuple[FieldChange, ...]
    stale_targets: tuple[ResourceRef, ...]
    validation_errors: tuple[ErrorCode, ...]
    truncated: bool = False
    related_records: tuple[HistoryLink, ...] = ()


@dataclass(frozen=True, slots=True)
class CriterionChange:
    before: AcceptanceCriterion
    after: AcceptanceCriterion


@dataclass(frozen=True, slots=True)
class WorkRestoration:
    before: WorkItem
    after: WorkItem
    criteria: tuple[CriterionChange, ...]
    material: bool


@dataclass(frozen=True, slots=True)
class KnowledgeRestoration:
    before: KnowledgeRecord
    after: KnowledgeRecord
    material: bool


@dataclass(frozen=True, slots=True)
class WorkspaceRestoration:
    before: Workspace
    after: Workspace


Plan = WorkRestoration | KnowledgeRestoration | WorkspaceRestoration


def _snapshot_field(data: JsonObject, field: str) -> str:
    value = data.get(field)
    if not isinstance(value, str):
        raise WorkManagerError(
            ErrorCode.HISTORY_INTEGRITY_ERROR,
            "Snapshot text is missing",
            {"field": field},
        )
    return value


def _metadata(data: JsonObject, current: JsonObject) -> JsonObject:
    value = data.get("metadata", current)
    if not isinstance(value, dict):
        raise WorkManagerError(
            ErrorCode.HISTORY_INTEGRITY_ERROR, "Invalid historical metadata"
        )
    return value


def _work_plan(repo: WorkRepository, source: Revision, at: datetime) -> WorkRestoration:
    scope = source.workspace_id
    current = require_work_item(repo, scope, source.target.id)
    require_active(repo, ResourceKind.WORK_ITEM, current)
    if source.definition_revision is None:
        raise WorkManagerError(
            ErrorCode.RESTORATION_NOT_SUPPORTED, "A work definition is required"
        )
    baseline = require_baseline(repo, current, source.definition_revision)
    definition = baseline.definition
    if definition.type_id != current.type_id:
        restored_type = repo.get_work_type(scope, definition.type_id)
        if restored_type is None or not restored_type.active:
            raise WorkManagerError(
                ErrorCode.INVALID_REFERENCE, "The historical work type is unavailable"
            )
    proposed = replace(
        current,
        title=Title(definition.title),
        description=definition.description,
        intent=definition.intent,
        expected_outcome=definition.expected_outcome,
        type_id=definition.type_id,
        references=checked_references(definition.references),
        metadata=_metadata(source.snapshot, current.metadata)
        if source.revision_kind is RevisionKind.RESOURCE_STATE
        else current.metadata,
    )
    differences: list[CriterionChange] = []
    originals = {entry.criterion_id: entry for entry in baseline.criteria}
    active = {entry.id: entry for entry in repo.active_criteria(scope, current.id)}
    for identifier in sorted(active.keys() | originals.keys()):
        before = active.get(identifier) or require_criterion(
            repo, scope, identifier, include_removed=True
        )
        if before.work_item_id != current.id:
            raise WorkManagerError(
                ErrorCode.HISTORY_INTEGRITY_ERROR,
                "Baseline criterion refers to different work",
            )
        old = originals.get(identifier)
        after = (
            replace(
                before,
                title=old.title,
                description=old.description,
                required=old.required,
                removed_at=None,
            )
            if old is not None
            else replace(before, removed_at=at)
        )
        if before != after:
            differences.append(
                CriterionChange(
                    before,
                    replace(
                        after,
                        version=before.version + 1,
                        criterion_revision=before.criterion_revision + 1,
                        updated_at=at,
                    ),
                )
            )
    material = validate_definition(repo, current, proposed)
    if differences and category(repo, current).terminal:
        raise WorkManagerError(
            ErrorCode.TERMINAL_WORK_ITEM,
            "Reopen terminal work before restoring criteria",
        )
    return WorkRestoration(
        current, proposed, tuple(differences), material or bool(differences)
    )


def _knowledge_plan(repo: WorkRepository, source: Revision) -> KnowledgeRestoration:
    scope = source.workspace_id
    current = require_knowledge(repo, scope, source.target.id)
    require_available(current)
    number = source.content_revision
    if number is None:
        raise WorkManagerError(
            ErrorCode.RESTORATION_NOT_SUPPORTED,
            "A knowledge content revision is required",
        )
    content = (
        source.snapshot
        if source.revision_kind is RevisionKind.KNOWLEDGE_CONTENT
        else numbered_revision(
            repo, scope, source.target, RevisionKind.KNOWLEDGE_CONTENT, number
        ).snapshot
    )
    raw_details = content.get("details")
    details = (
        merged_details(current, dict(raw_details))
        if isinstance(raw_details, dict)
        else current.details
    )
    raw_scope = to_scope(validate(_SCOPE, content.get("scope")))
    proposed = replace(
        current,
        title=Title(_snapshot_field(content, "title")),
        summary=_snapshot_field(content, "summary"),
        content=_snapshot_field(content, "content"),
        scope=validate_scope(repo, scope, raw_scope)
        if raw_scope != current.scope
        else current.scope,
        details=details,
        references=checked_references(
            to_references(validate(_REFERENCES, content.get("references", [])))
        ),
        metadata=_metadata(source.snapshot, current.metadata)
        if source.revision_kind is RevisionKind.RESOURCE_STATE
        else current.metadata,
    )
    return KnowledgeRestoration(
        current, proposed, validate_knowledge_content_change(current, proposed)
    )


def _plan(repo: WorkRepository, source: Revision, at: datetime) -> Plan:
    require_writable_workspace(require_workspace(repo, source.workspace_id))
    if source.revision_kind is RevisionKind.DOMAIN_BASELINE:
        raise WorkManagerError(
            ErrorCode.RESTORATION_NOT_SUPPORTED,
            "Use decision replacement for an accepted baseline",
        )
    if source.target.kind is ResourceKind.WORK_ITEM:
        return _work_plan(repo, source, at)
    if source.target.kind is ResourceKind.KNOWLEDGE_RECORD:
        return _knowledge_plan(repo, source)
    if source.target.kind is ResourceKind.WORKSPACE:
        current = require_workspace(repo, source.workspace_id)
        proposed = replace(
            current,
            name=Title(_snapshot_field(source.snapshot, "name")),
            description=_snapshot_field(source.snapshot, "description"),
            metadata=_metadata(source.snapshot, current.metadata),
        )
        return WorkspaceRestoration(current, proposed)
    raise WorkManagerError(
        ErrorCode.RESTORATION_NOT_SUPPORTED,
        "This resource has no eligible restoration fields",
    )


def _criteria_document(
    criteria: tuple[CriterionChange, ...], *, after: bool
) -> JsonObject:
    return {
        str(value.id): {
            "title": value.title,
            "description": value.description,
            "required": value.required,
            "removed": value.removed_at is not None,
        }
        for change in criteria
        for value in (change.after if after else change.before,)
    }


def _differences(plan: Plan) -> tuple[tuple[str, ...], tuple[FieldChange, ...]]:
    classification: frozenset[str]
    if isinstance(plan, WorkRestoration):
        fields = WORK_DEFINITION_FIELDS | {"metadata"}
        old, new = work_item_document(plan.before), work_item_document(plan.after)
        old["criteria"] = _criteria_document(plan.criteria, after=False)
        new["criteria"] = _criteria_document(plan.criteria, after=True)
        classification = WORK_DEFINITION_FIELDS
    elif isinstance(plan, KnowledgeRestoration):
        fields = frozenset(knowledge_content(plan.before)) | {"metadata"}
        old, new = knowledge_document(plan.before), knowledge_document(plan.after)
        classification = frozenset()
    else:
        fields = frozenset({"name", "description", "metadata"})
        old, new = workspace_document(plan.before), workspace_document(plan.after)
        classification = frozenset()
    paths = tuple("/" + key for key in sorted(fields))
    return paths, diff_documents(
        old, new, include=paths, definition_fields=classification
    )


def restoration_stale_targets(
    repo: OutcomeStore, plan: Plan
) -> tuple[ResourceRef, ...]:
    if not isinstance(plan, WorkRestoration) or not plan.material:
        return ()
    item = plan.before
    relevant = [
        ResourceRef(
            ResourceKind.CRITERION_ASSESSMENT
            if isinstance(assessment, CriterionAssessment)
            else ResourceKind.OUTCOME_ASSESSMENT,
            assessment.id,
        )
        for assessment in repo.latest_work_assessments(
            item.workspace_id, item.id, item.definition_revision
        )
        if assessment.definition_revision == item.definition_revision
    ]
    acceptance = repo.latest_acceptance(item.workspace_id, item.id)
    if (
        acceptance is not None
        and acceptance.definition_revision == item.definition_revision
    ):
        relevant.append(ResourceRef(ResourceKind.OUTCOME_ACCEPTANCE, acceptance.id))
    return tuple(relevant)


def _apply(
    repo: WorkRepository,
    plan: Plan,
    source: Revision,
    actor: UUID,
    context: CallerContext,
    at: datetime,
) -> int:
    if isinstance(plan, WorkRestoration):
        before, after = plan.before, plan.after
        if plan.criteria:
            capture_baseline(repo, before, actor, at)
            for change in plan.criteria:
                if not repo.save_criterion(change.after, change.before.version):
                    raise write_conflict(change.before.version)
        extra: JsonObject | None = (
            {
                "criteria": {
                    "before": _criteria_document(plan.criteria, after=False),
                    "after": _criteria_document(plan.criteria, after=True),
                }
            }
            if plan.criteria
            else None
        )
        return save_item(
            repo,
            before,
            after,
            actor,
            ActivityType.WORK_DEFINITION_RESTORED,
            context,
            at,
            extra=extra,
            changed_criteria=bool(plan.criteria),
            restored_from_revision_id=source.id,
        ).version
    if isinstance(plan, KnowledgeRestoration):
        return save_knowledge(
            repo,
            plan.before,
            plan.after,
            actor,
            ActivityType.KNOWLEDGE_CONTENT_RESTORED,
            context,
            at,
            restored_from_revision_id=source.id,
        ).version
    if plan.before == plan.after:
        return plan.before.version
    updated = replace(plan.after, version=plan.before.version + 1, updated_at=at)
    if not repo.save_workspace(updated, plan.before.version):
        raise write_conflict(plan.before.version)
    record_activity(
        repo,
        source.workspace_id,
        actor,
        source.target,
        ActivityType.RESOURCE_REVISION_RESTORED,
        workspace_document(plan.before),
        workspace_document(updated),
        context,
        occurred_at=at,
        restored_from_revision_id=source.id,
    )
    return updated.version


@dataclass(slots=True)
class HistoryRestoration:
    _storage: Storage

    def preview_revision_restoration(
        self,
        workspace_id: UUID,
        revision_id: UUID,
    ) -> RestorationPreview:
        scope, identifier = validate(ID, workspace_id), validate(ID, revision_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            source = require_revision(repo, scope, identifier)
            current = repo.history_current(scope, source.target)
            try:
                plan = _plan(repo, source, utc_now())
            except WorkManagerError as exc:
                return RestorationPreview(
                    source,
                    current.version if current else None,
                    None,
                    None,
                    None,
                    (),
                    (),
                    _SPECIAL,
                    (),
                    (),
                    (exc.code,),
                )
            eligible, changes = _differences(plan)
            unchanged = tuple(
                path
                for path in eligible
                if not any(
                    value.path == path or value.path.startswith(path + "/")
                    for value in changes
                )
            )
            stale = restoration_stale_targets(repo, plan)
            links = (
                repo.history_neighbors(scope, source.target, None, 201)
                if changes
                else ()
            )
            related = tuple(
                link
                for link in links
                if link.relation
                in {
                    HistoryRelation.RELATED_KNOWLEDGE,
                    HistoryRelation.DERIVED_WORK,
                    HistoryRelation.RELATIONSHIP,
                    HistoryRelation.KNOWLEDGE_SCOPE,
                }
            )
            return RestorationPreview(
                source,
                plan.before.version,
                plan.before.version + int(bool(changes)),
                plan.before.definition_revision + int(plan.material)
                if isinstance(plan, WorkRestoration)
                else None,
                plan.before.content_revision + int(plan.material)
                if isinstance(plan, KnowledgeRestoration)
                else None,
                eligible,
                unchanged,
                _SPECIAL,
                changes,
                stale[:200],
                (),
                len(stale) > 200 or len(links) > 200,
                related[:200],
            )

    def restore_resource_revision(
        self,
        workspace_id: UUID,
        target: Target,
        command: RestorationInput,
        context: CallerContext | None = None,
    ) -> Revision:
        return self._restore_revision(
            workspace_id,
            history_target(target),
            command,
            context,
            None,
        )

    def restore_work_definition_revision(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: RestorationInput,
        context: CallerContext | None = None,
    ) -> Revision:
        return self._restore_revision(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, validate(ID, work_item_id)),
            command,
            context,
            RevisionKind.WORK_DEFINITION,
        )

    def restore_knowledge_content_revision(
        self,
        workspace_id: UUID,
        record_id: UUID,
        command: RestorationInput,
        context: CallerContext | None = None,
    ) -> Revision:
        return self._restore_revision(
            workspace_id,
            ResourceRef(ResourceKind.KNOWLEDGE_RECORD, validate(ID, record_id)),
            command,
            context,
            RevisionKind.KNOWLEDGE_CONTENT,
        )

    def _restore_revision(
        self,
        workspace_id: UUID,
        target: ResourceRef,
        command: RestorationInput,
        context: CallerContext | None,
        kind: RevisionKind | None,
    ) -> Revision:
        scope, data = validate(ID, workspace_id), validate(RESTORE, command)
        ctx = context_reason(caller_context(context), data["reason"])
        if not data["reason"].strip():
            raise WorkManagerError(
                ErrorCode.RESTORATION_REASON_REQUIRED,
                "Provide a reason for restoration",
            )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            source = require_revision(repo, scope, data["source_revision_id"])
            if source.target != target:
                raise WorkManagerError(
                    ErrorCode.REVISION_TARGET_MISMATCH,
                    "Source revision refers to another resource",
                )
            if kind is not None and source.revision_kind is not kind:
                raise WorkManagerError(
                    ErrorCode.REVISION_KIND_MISMATCH,
                    "Source revision has a different kind",
                )
            snapshot = repo.history_current(scope, target)
            if snapshot is not None:
                check_version(data["expected_version"], snapshot.version)
            actor = resolve_caller(repo, scope, ctx)
            at = utc_now()
            plan = _plan(repo, source, at)
            version = _apply(repo, plan, source, actor, ctx, at)
            return numbered_revision(
                repo, scope, target, RevisionKind.RESOURCE_STATE, version
            )
