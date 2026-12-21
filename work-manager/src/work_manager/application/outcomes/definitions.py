from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.queries import page_query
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
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.organization.navigation import historical_view
from work_manager.application.organization.rules import (
    reordered_position,
    require_active,
    visible_work_item,
)
from work_manager.application.outcomes.baseline import (
    capture_baseline,
    check_definition,
    require_baseline,
)
from work_manager.application.outcomes.queries import CriterionQuery
from work_manager.application.outcomes.validation import (
    CreateCriterion,
    CriterionPatch,
    CriterionQueryInput,
)
from work_manager.application.ports import (
    ItemMutationStore,
    LifecycleStore,
    OutcomeStore,
    Storage,
)
from work_manager.application.queries import Page
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Pagination,
    Text,
    Version,
    validate,
)
from work_manager.application.work.mutations import category, save_item
from work_manager.core.organization import RankedResource, position_between
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import (
    AcceptanceCriterion,
    WorkDefinition,
    WorkDefinitionBaseline,
)
from work_manager.core.shared import (
    ActivityType,
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)
from work_manager.core.work import WorkItem

ID = TypeAdapter(Identifier)
VERSION = TypeAdapter(Version)
OPTIONAL_ID = TypeAdapter(Identifier | None)
OPTIONAL_VERSION = TypeAdapter(Version | None)
_BOOL = TypeAdapter(bool)
_OUTCOME = TypeAdapter(Text | None)
_CREATE = TypeAdapter(CreateCriterion)
_PATCH = TypeAdapter(CriterionPatch)
_QUERY = TypeAdapter(CriterionQueryInput)
_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "work_item_id",
        "created_at",
        "created_by",
        "updated_at",
        "removed_at",
        "position",
        "version",
        "criterion_revision",
        "definition_revision",
    }
)


@dataclass(frozen=True, slots=True)
class WorkDefinitionView:
    work_item_id: UUID
    definition_revision: int
    definition: WorkDefinition
    criteria: Page[AcceptanceCriterion]


def require_criterion(
    repo: OutcomeStore,
    scope: UUID,
    identifier: UUID,
    *,
    include_removed: bool = False,
) -> AcceptanceCriterion:
    value = repo.get_criterion(scope, identifier)
    if value is None or (value.removed_at is not None and not include_removed):
        raise WorkManagerError(
            ErrorCode.ACCEPTANCE_CRITERION_NOT_FOUND,
            "Acceptance criterion was not found",
            {"criterion_id": str(identifier)},
        )
    return value


def criterion_query(query: CriterionQueryInput | None) -> CriterionQuery:
    data = validate(_QUERY, {} if query is None else query)
    state = data.get("removal_state", "active")
    return CriterionQuery(
        required=data.get("required"),
        include_removed=state != "active",
        removed_only=state == "only",
        limit=data.get("limit", 50),
        offset=data.get("offset", 0),
    )


def _check_material_criterion(repo: LifecycleStore, item: WorkItem) -> None:
    if category(repo, item).terminal:
        raise WorkManagerError(
            ErrorCode.TERMINAL_WORK_ITEM,
            "Reopen terminal work before changing acceptance criteria",
        )


def _record_criterion(
    repo: ItemMutationStore,
    item: WorkItem,
    before: AcceptanceCriterion | None,
    after: AcceptanceCriterion,
    actor: UUID,
    action: ActivityType,
    ctx: CallerContext,
    *,
    material: bool,
) -> None:
    target = ResourceRef(ResourceKind.ACCEPTANCE_CRITERION, after.id)
    old, new = (
        outcome_document(before) if before is not None else {},
        outcome_document(after),
    )
    if material:
        save_item(
            repo,
            item,
            item,
            actor,
            action,
            ctx,
            after.updated_at,
            changed_criteria=True,
            target=target,
            extra={"criterion": {"before": old or None, "after": new}},
        )
    else:
        record_activity(
            repo,
            item.workspace_id,
            actor,
            target,
            action,
            old,
            new,
            ctx,
            occurred_at=after.updated_at,
        )


@dataclass(slots=True)
class OutcomeDefinitions:
    _storage: Storage

    def set_expected_outcome(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_outcome: str,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        return self._change_expected_outcome(
            workspace_id, work_item_id, expected_outcome, expected_version, context
        )

    def clear_expected_outcome(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        return self._change_expected_outcome(
            workspace_id, work_item_id, None, expected_version, context
        )

    def _change_expected_outcome(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        text: str | None,
        expected_version: int,
        context: CallerContext | None,
    ) -> WorkItem:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        outcome = validate(_OUTCOME, text)
        if outcome is not None and not outcome.strip():
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "An expected outcome must contain text"
            )
        version, ctx = validate(VERSION, expected_version), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            item = require_work_item(repo, scope, identifier)
            check_version(version, item.version)
            require_active(repo, ResourceKind.WORK_ITEM, item)
            return save_item(
                repo,
                item,
                replace(item, expected_outcome=outcome),
                actor,
                ActivityType.WORK_ITEM_EXPECTED_OUTCOME_CHANGED,
                ctx,
                utc_now(),
            )

    def get_work_definition(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: CriterionQueryInput | None = None,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> WorkDefinitionView:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        visibility = historical_view(include_archived, include_deleted)
        page = criterion_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, identifier, visibility)
            return WorkDefinitionView(
                identifier,
                item.definition_revision,
                WorkDefinition.from_item(item),
                repo.list_criteria(scope, identifier, page),
            )

    def get_work_definition_baseline(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        definition_revision: int | None = None,
    ) -> WorkDefinitionBaseline:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        revision = validate(OPTIONAL_VERSION, definition_revision)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            return require_baseline(repo, item, revision or item.definition_revision)

    def list_work_definition_baselines(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
    ) -> Page[WorkDefinitionBaseline]:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.list_baselines(scope, identifier, page)

    def capture_work_definition_baseline(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_definition_revision: int | None = None,
        context: CallerContext | None = None,
    ) -> WorkDefinitionBaseline:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        expected = validate(OPTIONAL_VERSION, expected_definition_revision)
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            item = require_work_item(repo, scope, identifier)
            if expected is not None:
                check_definition(item, expected)
            existing = repo.get_baseline(scope, identifier, item.definition_revision)
            if existing is not None:
                return existing
            require_writable_workspace(workspace)
            actor = resolve_caller(repo, scope, ctx)
            baseline = capture_baseline(repo, item, actor, utc_now())
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.WORK_ITEM, identifier),
                ActivityType.BASELINE_CAPTURED,
                {},
                outcome_document(baseline),
                ctx,
                occurred_at=baseline.captured_at,
            )
            return baseline

    def create_acceptance_criterion(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: CreateCriterion,
        expected_definition_revision: int,
        context: CallerContext | None = None,
    ) -> AcceptanceCriterion:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        data, expected = (
            validate(_CREATE, command),
            validate(VERSION, expected_definition_revision),
        )
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            item = require_work_item(repo, scope, identifier)
            actor = resolve_caller(repo, scope, ctx)
            require_active(repo, ResourceKind.WORK_ITEM, item)
            check_definition(item, expected)
            _check_material_criterion(repo, item)
            now = utc_now()
            capture_baseline(repo, item, actor, now)
            siblings = repo.active_criteria(scope, identifier)
            record = AcceptanceCriterion(
                id=new_id(),
                workspace_id=scope,
                work_item_id=identifier,
                title=data["title"],
                description=data.get("description", ""),
                required=data.get("required", True),
                position=position_between(
                    siblings[-1].position if siblings else None, None
                ),
                created_at=now,
                updated_at=now,
                created_by=actor,
                metadata=data.get("metadata", {}),
            )
            repo.add_criterion(record)
            _record_criterion(
                repo,
                item,
                None,
                record,
                actor,
                ActivityType.CRITERION_CREATED,
                ctx,
                material=True,
            )
            return record

    def get_acceptance_criterion(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
        *,
        include_removed: bool = False,
    ) -> AcceptanceCriterion:
        scope, identifier = validate(ID, workspace_id), validate(ID, criterion_id)
        visible = validate(_BOOL, include_removed)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_criterion(repo, scope, identifier, include_removed=visible)

    def list_acceptance_criteria(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: CriterionQueryInput | None = None,
    ) -> Page[AcceptanceCriterion]:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        page = criterion_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.list_criteria(scope, identifier, page)

    def update_acceptance_criterion(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
        patch: CriterionPatch,
        expected_version: int,
        expected_definition_revision: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> AcceptanceCriterion:
        data = validate(_PATCH, patch, immutable=_IMMUTABLE)
        return self._mutate_criterion(
            workspace_id,
            criterion_id,
            expected_version,
            expected_definition_revision,
            context_reason(caller_context(context), reason),
            ActivityType.CRITERION_UPDATED,
            patch=data,
        )

    def remove_acceptance_criterion(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
        expected_version: int,
        expected_definition_revision: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> AcceptanceCriterion:
        return self._mutate_criterion(
            workspace_id,
            criterion_id,
            expected_version,
            expected_definition_revision,
            context_reason(caller_context(context), reason),
            ActivityType.CRITERION_REMOVED,
        )

    def restore_acceptance_criterion(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
        expected_version: int,
        expected_definition_revision: int,
        context: CallerContext | None = None,
    ) -> AcceptanceCriterion:
        return self._mutate_criterion(
            workspace_id,
            criterion_id,
            expected_version,
            expected_definition_revision,
            caller_context(context),
            ActivityType.CRITERION_RESTORED,
        )

    def reorder_acceptance_criterion(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
        expected_version: int,
        expected_definition_revision: int,
        context: CallerContext | None = None,
        *,
        before_id: UUID | None = None,
        after_id: UUID | None = None,
    ) -> AcceptanceCriterion:
        return self._mutate_criterion(
            workspace_id,
            criterion_id,
            expected_version,
            expected_definition_revision,
            caller_context(context),
            ActivityType.CRITERION_REORDERED,
            before_id=validate(OPTIONAL_ID, before_id),
            after_id=validate(OPTIONAL_ID, after_id),
        )

    def _mutate_criterion(
        self,
        workspace_id: UUID,
        criterion_id: UUID,
        expected_version: int,
        expected_definition_revision: int,
        ctx: CallerContext,
        action: ActivityType,
        *,
        patch: CriterionPatch | None = None,
        before_id: UUID | None = None,
        after_id: UUID | None = None,
    ) -> AcceptanceCriterion:
        scope, identifier = validate(ID, workspace_id), validate(ID, criterion_id)
        version, definition = (
            validate(VERSION, expected_version),
            validate(VERSION, expected_definition_revision),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_criterion(
                repo,
                scope,
                identifier,
                include_removed=action
                in {
                    ActivityType.CRITERION_REMOVED,
                    ActivityType.CRITERION_RESTORED,
                },
            )
            item = require_work_item(repo, scope, current.work_item_id)
            require_active(repo, ResourceKind.WORK_ITEM, item)
            check_definition(item, definition)
            check_version(version, current.version)
            now = utc_now()
            proposed = current
            if patch is not None:
                proposed = replace(current, **patch)
            elif action is ActivityType.CRITERION_REMOVED:
                proposed = replace(current, removed_at=current.removed_at or now)
            elif action is ActivityType.CRITERION_RESTORED:
                proposed = replace(current, removed_at=None)
            elif action is ActivityType.CRITERION_REORDERED:
                order = [
                    RankedResource(value.id, value.position)
                    for value in repo.active_criteria(scope, item.id)
                ]
                position = reordered_position(order, identifier, before_id, after_id)
                if position is not None:
                    proposed = replace(current, position=position)
            if proposed == current:
                return current
            material = (
                current.title,
                current.description,
                current.required,
                current.removed_at,
            ) != (
                proposed.title,
                proposed.description,
                proposed.required,
                proposed.removed_at,
            )
            if material:
                _check_material_criterion(repo, item)
                capture_baseline(repo, item, actor, now)
            result = replace(
                proposed,
                version=version + 1,
                criterion_revision=current.criterion_revision + int(material),
                updated_at=now,
            )
            if not repo.save_criterion(result, version):
                raise write_conflict(version)
            _record_criterion(
                repo, item, current, result, actor, action, ctx, material=material
            )
            return result
