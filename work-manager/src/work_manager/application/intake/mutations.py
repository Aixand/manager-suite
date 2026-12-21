from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.batching import (
    batch_command,
    check_batch_size,
)
from work_manager.application.common import (
    check_version,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import (
    caller_context,
    chosen_type,
)
from work_manager.application.intake.validation import (
    BulkDispositionEntry,
    BulkTriageEntry,
    RefinementPatch,
    ResumeDisposition,
    TriageCommand,
    UnselectDisposition,
)
from work_manager.application.organization.operations import add_member, remove_member
from work_manager.application.organization.rules import (
    require_active,
    require_collection,
    validate_parent,
)
from work_manager.application.ports import (
    ItemMutationStore,
    LifecycleStore,
    Storage,
    WorkRepository,
)
from work_manager.application.reference_validation import checked_references
from work_manager.application.validation import (
    CallerContext,
    DispositionInput,
    Identifier,
    MaturityInput,
    Text,
    Timestamp,
    Version,
    to_references,
    validate,
)
from work_manager.application.work.mutations import (
    category,
    save_item,
    validate_definition,
)
from work_manager.core.intake import BulkResult
from work_manager.core.organization import position_between
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    JsonValue,
    ResourceKind,
    Title,
    utc_now,
)
from work_manager.core.work import (
    Deferral,
    Disposition,
    Maturity,
    StatusCategory,
    WorkItem,
)

_ID = TypeAdapter(Identifier)
_VERSION = TypeAdapter(Version)
_REASON = TypeAdapter(Text)
_TIME = TypeAdapter(Timestamp)
_MATURITY = TypeAdapter(MaturityInput)
_DISPOSITION = TypeAdapter(DispositionInput)
_RESUME = TypeAdapter(ResumeDisposition)
_UNSELECT = TypeAdapter(UnselectDisposition)
_REFINE = TypeAdapter(RefinementPatch)
_TRIAGE = TypeAdapter(TriageCommand)
_BULK_TRIAGE = TypeAdapter(BulkTriageEntry)
_BULK_DISPOSITION = TypeAdapter(BulkDispositionEntry)
_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "status_id",
        "status",
        "position",
        "provenance",
        "original_content",
        "version",
        "created_by",
        "created_at",
        "updated_at",
        "definition_revision",
        "archived_at",
        "deleted_at",
        "deferral",
    }
)


def context_reason(ctx: CallerContext, reason: str | None) -> CallerContext:
    return {**ctx, "reason": validate(_REASON, reason)} if reason is not None else ctx


def mutation_target(
    repo: WorkRepository, scope: UUID, item_id: UUID, expected: int, ctx: CallerContext
) -> tuple[WorkItem, UUID]:
    require_writable_workspace(require_workspace(repo, scope))
    actor = resolve_caller(repo, scope, ctx)
    item = require_work_item(repo, scope, item_id)
    check_version(expected, item.version)
    require_active(repo, ResourceKind.WORK_ITEM, item)
    return item, actor


def refine_item_content(
    current: WorkItem, patch: RefinementPatch, *, append_references: bool = False
) -> WorkItem:
    references = current.references
    if "references" in patch:
        supplied = checked_references(to_references(patch["references"]))
        references = (
            tuple(dict.fromkeys((*references, *supplied)))
            if append_references
            else supplied
        )
    return replace(
        current,
        title=Title(patch["title"]) if "title" in patch else current.title,
        description=patch.get("description", current.description),
        intent=patch.get("intent", current.intent),
        expected_outcome=patch.get("expected_outcome", current.expected_outcome),
        metadata=patch.get("metadata", current.metadata),
        references=references,
    )


def _with_disposition(
    repo: LifecycleStore,
    current: WorkItem,
    desired: Disposition,
    actor: UUID,
    ctx: CallerContext,
    when: datetime,
    *,
    review_at: datetime | None = None,
    explicit_deferral: bool = False,
) -> WorkItem:
    deferral = current.deferral if desired is Disposition.DEFERRED else None
    if desired is Disposition.DEFERRED:
        reason = ctx.get("reason")
        if deferral is None or (
            explicit_deferral
            and (deferral.reason, deferral.review_at) != (reason, review_at)
        ):
            deferral = Deferral(
                deferred_at=when, deferred_by=actor, reason=reason, review_at=review_at
            )
    if (current.disposition, current.deferral) != (desired, deferral) and category(
        repo, current
    ) in {StatusCategory.COMPLETED, StatusCategory.CANCELLED}:
        raise WorkManagerError(
            ErrorCode.TERMINAL_WORK_ITEM,
            "Terminal work cannot change intake disposition",
        )
    return replace(current, disposition=desired, deferral=deferral)


def _change_disposition(
    repo: ItemMutationStore,
    current: WorkItem,
    actor: UUID,
    desired: Disposition,
    event: ActivityType,
    ctx: CallerContext,
    *,
    review_at: datetime | None = None,
    from_disposition: Disposition | None = None,
) -> WorkItem:
    if from_disposition is not None and current.disposition not in {
        from_disposition,
        desired,
    }:
        code = (
            ErrorCode.INVALID_DEFERRAL
            if from_disposition is Disposition.DEFERRED
            else ErrorCode.VALIDATION_ERROR
        )
        raise WorkManagerError(code, f"Work item is not {from_disposition.value}")
    now = utc_now()
    proposed = _with_disposition(
        repo,
        current,
        desired,
        actor,
        ctx,
        now,
        review_at=review_at,
        explicit_deferral=event is ActivityType.WORK_ITEM_DEFERRED,
    )
    return save_item(repo, current, proposed, actor, event, ctx, now)


def _triage(
    repo: WorkRepository,
    current: WorkItem,
    actor: UUID,
    command: TriageCommand,
    ctx: CallerContext,
) -> WorkItem:
    now = utc_now()
    scope = current.workspace_id
    ctx = context_reason(ctx, command.get("reason"))
    proposed = refine_item_content(current, command, append_references=True)
    if "type_id" in command or "type_key" in command:
        proposed = replace(
            proposed,
            type_id=chosen_type(
                repo, scope, command.get("type_id"), command.get("type_key")
            ),
        )
    if "parent_id" in command and command["parent_id"] != current.parent_id:
        parent = command["parent_id"]
        validate_parent(repo, ResourceKind.WORK_ITEM, scope, parent, moving=current.id)
        position = position_between(
            repo.last_position(ResourceKind.WORK_ITEM, scope, parent), None
        )
        proposed = replace(proposed, parent_id=parent, position=position)
    if "maturity" in command:
        proposed = replace(proposed, maturity=Maturity(command["maturity"]))
    if "disposition" in command:
        proposed = _with_disposition(
            repo, proposed, Disposition(command["disposition"]), actor, ctx, now
        )
    validate_definition(repo, current, proposed)
    additions = command.get("add_collections", [])
    removals = command.get("remove_collections", [])
    if len(set(additions + removals)) != len(additions) + len(removals):
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "A collection may occur only once in a triage command",
        )
    for collection_id in additions + removals:
        require_active(
            repo,
            ResourceKind.COLLECTION,
            require_collection(repo, scope, collection_id),
        )
    added: list[JsonValue] = []
    removed: list[JsonValue] = []
    for collection_id in additions:
        existing = repo.membership_for(scope, collection_id, current.id)
        if existing is None or existing.deleted_at is not None:
            result = add_member(repo, scope, collection_id, current.id, actor, ctx, {})
            added.append(str(result.id))
    for collection_id in removals:
        existing = repo.membership_for(scope, collection_id, current.id)
        if existing is not None and existing.deleted_at is None:
            remove_member(repo, scope, existing, actor, ctx)
            removed.append(str(existing.id))
    membership_changes: JsonObject = {}
    if added:
        membership_changes["memberships_added"] = {"before": [], "after": added}
    if removed:
        membership_changes["memberships_removed"] = {"before": removed, "after": []}
    return save_item(
        repo,
        current,
        proposed,
        actor,
        ActivityType.WORK_ITEM_TRIAGED,
        ctx,
        now,
        extra=membership_changes,
    )


def require_unique_target(seen: set[UUID], identifier: UUID) -> None:
    if identifier in seen:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "A work item may occur only once in a mutation batch",
        )
    seen.add(identifier)


@dataclass(slots=True)
class IntakeMutationOperations:
    _storage: Storage
    _max_batch_size: int

    def refine_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        patch: RefinementPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected, ctx = validate(_VERSION, expected_version), caller_context(context)
        data = validate(
            _REFINE,
            patch,
            immutable=_IMMUTABLE | {"parent_id", "type_id", "maturity", "disposition"},
        )
        with self._storage.transaction(write=True) as repo:
            current, actor = mutation_target(repo, scope, identifier, expected, ctx)
            return save_item(
                repo,
                current,
                refine_item_content(current, data),
                actor,
                ActivityType.WORK_ITEM_REFINED,
                ctx,
                utc_now(),
            )

    def triage_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: TriageCommand,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected, ctx = validate(_VERSION, expected_version), caller_context(context)
        data = validate(_TRIAGE, command, immutable=_IMMUTABLE)
        with self._storage.transaction(write=True) as repo:
            item, actor = mutation_target(repo, scope, identifier, expected, ctx)
            return _triage(repo, item, actor, data, ctx)

    def set_work_maturity(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        maturity: MaturityInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        target = Maturity(validate(_MATURITY, maturity))
        expected, ctx = (
            validate(_VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        with self._storage.transaction(write=True) as repo:
            item, actor = mutation_target(repo, scope, identifier, expected, ctx)
            return save_item(
                repo,
                item,
                replace(item, maturity=target),
                actor,
                ActivityType.WORK_ITEM_MATURITY_CHANGED,
                ctx,
                utc_now(),
            )

    def _disposition(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        target: Disposition,
        expected_version: int,
        context: CallerContext | None,
        event: ActivityType,
        *,
        reason: str | None,
        review_at: datetime | None = None,
        from_disposition: Disposition | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected, ctx = (
            validate(_VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        review = validate(_TIME, review_at) if review_at is not None else None
        with self._storage.transaction(write=True) as repo:
            item, actor = mutation_target(repo, scope, identifier, expected, ctx)
            return _change_disposition(
                repo,
                item,
                actor,
                target,
                event,
                ctx,
                review_at=review,
                from_disposition=from_disposition,
            )

    def set_work_disposition(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        disposition: DispositionInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        target = Disposition(validate(_DISPOSITION, disposition))
        return self._disposition(
            workspace_id,
            work_item_id,
            target,
            expected_version,
            context,
            ActivityType.WORK_ITEM_DISPOSITION_CHANGED,
            reason=reason,
        )

    def return_to_inbox(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self.set_work_disposition(
            workspace_id,
            work_item_id,
            "inbox",
            expected_version,
            context,
            reason=reason,
        )

    def move_to_backlog(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self.set_work_disposition(
            workspace_id,
            work_item_id,
            "backlog",
            expected_version,
            context,
            reason=reason,
        )

    def defer_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
        review_at: datetime | None = None,
    ) -> WorkItem:
        return self._disposition(
            workspace_id,
            work_item_id,
            Disposition.DEFERRED,
            expected_version,
            context,
            ActivityType.WORK_ITEM_DEFERRED,
            reason=reason,
            review_at=review_at,
        )

    def resume_deferred_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        destination: ResumeDisposition = "backlog",
        reason: str | None = None,
    ) -> WorkItem:
        target = Disposition(validate(_RESUME, destination))
        return self._disposition(
            workspace_id,
            work_item_id,
            target,
            expected_version,
            context,
            ActivityType.WORK_ITEM_RESUMED,
            reason=reason,
            from_disposition=Disposition.DEFERRED,
        )

    def select_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._disposition(
            workspace_id,
            work_item_id,
            Disposition.SELECTED,
            expected_version,
            context,
            ActivityType.WORK_ITEM_SELECTED,
            reason=reason,
        )

    def unselect_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        destination: UnselectDisposition = "backlog",
        reason: str | None = None,
    ) -> WorkItem:
        target = Disposition(validate(_UNSELECT, destination))
        return self._disposition(
            workspace_id,
            work_item_id,
            target,
            expected_version,
            context,
            ActivityType.WORK_ITEM_UNSELECTED,
            reason=reason,
            from_disposition=Disposition.SELECTED,
        )

    def bulk_triage(
        self,
        workspace_id: UUID,
        commands: list[BulkTriageEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(_ID, workspace_id), caller_context(context)
        result: list[WorkItem] = []
        seen: set[UUID] = set()
        with self._storage.transaction(write=True) as repo:
            for index, command in enumerate(commands):
                with batch_command(index), repo.batch_entry():
                    data = validate(_BULK_TRIAGE, command)
                    identifier = data["work_item_id"]
                    require_unique_target(seen, identifier)
                    item, actor = mutation_target(
                        repo, scope, identifier, data["expected_version"], ctx
                    )
                    result.append(_triage(repo, item, actor, data["command"], ctx))
        return BulkResult(result)

    def bulk_set_disposition(
        self,
        workspace_id: UUID,
        commands: list[BulkDispositionEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(_ID, workspace_id), caller_context(context)
        result: list[WorkItem] = []
        seen: set[UUID] = set()
        with self._storage.transaction(write=True) as repo:
            for index, command in enumerate(commands):
                with batch_command(index), repo.batch_entry():
                    data = validate(_BULK_DISPOSITION, command)
                    identifier = data["work_item_id"]
                    require_unique_target(seen, identifier)
                    item, actor = mutation_target(
                        repo, scope, identifier, data["expected_version"], ctx
                    )
                    target = Disposition(data["disposition"])
                    result.append(
                        _change_disposition(
                            repo,
                            item,
                            actor,
                            target,
                            ActivityType.WORK_ITEM_DISPOSITION_CHANGED,
                            context_reason(ctx, data.get("reason")),
                        )
                    )
        return BulkResult(result)
