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
)
from work_manager.application.intake.mutations import (
    context_reason,
    mutation_target,
    require_unique_target,
)
from work_manager.application.lifecycle.admin import (
    require_lifecycle_config,
    require_status,
)
from work_manager.application.lifecycle.validation import (
    LifecycleEntry,
    ReopenDeferral,
    ReopenEntry,
    StatusMigrationEntry,
    TransitionEntry,
)
from work_manager.application.ports import (
    ItemMutationStore,
    RelationshipStore,
    Storage,
    WorkRepository,
)
from work_manager.application.validation import (
    CallerContext,
    DispositionInput,
    Identifier,
    Version,
    validate,
)
from work_manager.application.work.mutations import save_item
from work_manager.core.documents import status_snapshot_document, timestamp
from work_manager.core.intake import BulkResult, RelationshipKind
from work_manager.core.lifecycle import (
    LifecycleAction,
    LifecycleConfiguration,
    TransitionMode,
)
from work_manager.core.shared import ActivityType, JsonObject, utc_now
from work_manager.core.work import (
    Deferral,
    Disposition,
    StatusCategory,
    StatusDefinition,
    WorkItem,
)

_ID = TypeAdapter(Identifier)
_VERSION = TypeAdapter(Version)
_TRANSITION = TypeAdapter(TransitionEntry)
_LIFECYCLE = TypeAdapter(LifecycleEntry)
_REOPEN = TypeAdapter(ReopenEntry)
_MIGRATION = TypeAdapter(StatusMigrationEntry)
_DISPOSITION = TypeAdapter(DispositionInput)
_DEFERRAL = TypeAdapter(ReopenDeferral)

_ACTIVE = StatusCategory.ACTIVE
_PENDING = StatusCategory.PENDING
_COMPLETED = StatusCategory.COMPLETED
_CANCELLED = StatusCategory.CANCELLED
_DESTINATIONS = {
    LifecycleAction.START: (_ACTIVE,),
    LifecycleAction.PAUSE: (_ACTIVE,),
    LifecycleAction.RESUME: (_ACTIVE,),
    LifecycleAction.COMPLETE: (_COMPLETED,),
    LifecycleAction.CANCEL: (_CANCELLED,),
    LifecycleAction.REOPEN: (_PENDING, _ACTIVE),
}
_EVENTS = {
    LifecycleAction.TRANSITION: ActivityType.WORK_ITEM_STATUS_CHANGED,
    LifecycleAction.START: ActivityType.WORK_ITEM_STARTED,
    LifecycleAction.PAUSE: ActivityType.WORK_ITEM_PAUSED,
    LifecycleAction.RESUME: ActivityType.WORK_ITEM_RESUMED_LIFECYCLE,
    LifecycleAction.COMPLETE: ActivityType.WORK_ITEM_COMPLETED,
    LifecycleAction.CANCEL: ActivityType.WORK_ITEM_CANCELLED,
    LifecycleAction.REOPEN: ActivityType.WORK_ITEM_REOPENED,
}


def lifecycle_blocked(repo: RelationshipStore, item: WorkItem) -> bool:
    scope, identifier = item.workspace_id, item.id
    return (
        repo.intake_relationship(scope, identifier, RelationshipKind.DUPLICATES)
        is not None
        or repo.intake_relationship(
            scope, identifier, RelationshipKind.SUPERSEDES, incoming=True
        )
        is not None
    )


def _validate_action(
    config: LifecycleConfiguration,
    action: LifecycleAction,
    source: StatusDefinition,
    target: StatusDefinition,
    ctx: CallerContext,
) -> None:
    eligible = _DESTINATIONS.get(action)
    if eligible is not None and target.category not in eligible:
        raise WorkManagerError(
            ErrorCode.INVALID_DESTINATION_STATUS,
            "Destination category is invalid for this operation",
            {
                "status_id": str(target.id),
                "category": target.category.value,
                "operation": action.value,
            },
        )
    if action is LifecycleAction.REOPEN:
        if not source.category.terminal:
            raise WorkManagerError(
                ErrorCode.INVALID_SOURCE_STATUS, "Only terminal work can be reopened"
            )
        if not ctx.get("reason", "").strip():
            raise WorkManagerError(
                ErrorCode.REOPEN_REASON_REQUIRED, "Reopening requires a reason"
            )
    elif source.id != target.id:
        if source.category.terminal:
            raise WorkManagerError(
                ErrorCode.TERMINAL_WORK_ITEM,
                "Use the reopen operation for terminal work",
            )
        if action is LifecycleAction.START and source.category is not _PENDING:
            raise WorkManagerError(
                ErrorCode.INVALID_SOURCE_STATUS, "Starting requires pending work"
            )
        if action is LifecycleAction.PAUSE and source.category is not _ACTIVE:
            raise WorkManagerError(
                ErrorCode.INVALID_SOURCE_STATUS, "Pausing requires active work"
            )
        if (
            action is LifecycleAction.RESUME
            and source.id != config.defaults.pause_status_id
        ):
            raise WorkManagerError(
                ErrorCode.INVALID_SOURCE_STATUS, "Resuming requires paused work"
            )


def target_id(
    config: LifecycleConfiguration,
    action: LifecycleAction,
    explicit: UUID | None,
) -> UUID:
    if explicit is not None:
        return explicit
    defaults = config.defaults
    return {
        LifecycleAction.START: defaults.start_status_id,
        LifecycleAction.PAUSE: defaults.pause_status_id,
        LifecycleAction.RESUME: defaults.resume_status_id,
        LifecycleAction.COMPLETE: defaults.completion_status_id,
        LifecycleAction.CANCEL: defaults.cancellation_status_id,
        LifecycleAction.REOPEN: defaults.reopen_status_id,
    }[action]


def _reopen_disposition(
    actor: UUID,
    when: datetime,
    disposition: Disposition,
    deferral: ReopenDeferral | None,
) -> Deferral | None:
    if (disposition is Disposition.DEFERRED) != (deferral is not None):
        raise WorkManagerError(
            ErrorCode.INVALID_DEFERRAL,
            "Deferred reopening requires deferral details and a reason",
        )
    if deferral is None:
        return None
    return Deferral(
        deferred_at=when,
        deferred_by=actor,
        reason=deferral["reason"],
        review_at=deferral.get("review_at"),
    )


def _save_change(
    repo: ItemMutationStore,
    current: WorkItem,
    proposed: WorkItem,
    actor: UUID,
    source: StatusDefinition,
    target: StatusDefinition,
    event: ActivityType,
    ctx: CallerContext,
    now: datetime,
) -> WorkItem:
    changes: JsonObject = {
        "lifecycle": {
            "from_status": status_snapshot_document(source),
            "to_status": status_snapshot_document(target),
            "version": current.version + 1,
            "definition_revision": current.definition_revision,
        },
    }
    if event is ActivityType.WORK_ITEM_COMPLETED:
        due = current.planning.due_at if current.planning else None
        changes["deadline_at_completion"] = {
            "before": None,
            "after": timestamp(due) if due is not None else None,
        }
    return save_item(
        repo,
        current,
        proposed,
        actor,
        event,
        ctx,
        now,
        occurred_at=now,
        extra=changes,
    )


def apply_transition(
    repo: WorkRepository,
    scope: UUID,
    actor: UUID,
    current: WorkItem,
    config: LifecycleConfiguration,
    action: LifecycleAction,
    target_id: UUID,
    ctx: CallerContext,
    *,
    disposition: Disposition = Disposition.BACKLOG,
    deferral: ReopenDeferral | None = None,
) -> WorkItem:
    source = require_status(repo, scope, current.status_id)
    target = require_status(repo, scope, target_id)
    if not target.active:
        raise WorkManagerError(
            ErrorCode.STATUS_INACTIVE,
            "Destination status is inactive",
            {"status_id": str(target.id)},
        )
    _validate_action(config, action, source, target, ctx)
    if source.id == target.id:
        return current
    if target.category is not _CANCELLED and lifecycle_blocked(repo, current):
        raise WorkManagerError(
            ErrorCode.LIFECYCLE_OPERATION_NOT_ALLOWED,
            "Remove the duplicate or supersession before changing lifecycle",
        )
    rules = repo.active_transitions(scope, source.id, target.id)
    if config.mode is TransitionMode.RESTRICTED and not rules:
        raise WorkManagerError(
            ErrorCode.TRANSITION_NOT_ALLOWED,
            "No active rule permits this transition",
            {"from_status_id": str(source.id), "to_status_id": str(target.id)},
        )
    if rules and rules[0].reason_required and not ctx.get("reason", "").strip():
        raise WorkManagerError(
            ErrorCode.TRANSITION_REASON_REQUIRED,
            "Transition rule requires a reason",
            {"transition_id": str(rules[0].id)},
        )
    now = utc_now()
    proposed = replace(
        current,
        status_id=target.id,
        status_changed_at=now,
        started_at=(current.started_at or now)
        if target.category is _ACTIVE
        else current.started_at,
        completed_at=now if target.category is _COMPLETED else None,
        cancelled_at=now if target.category is _CANCELLED else None,
    )
    if action is LifecycleAction.REOPEN:
        proposed = replace(
            proposed,
            disposition=disposition,
            deferral=_reopen_disposition(actor, now, disposition, deferral),
        )
    event = _EVENTS[action]
    if target.category is _COMPLETED:
        event = ActivityType.WORK_ITEM_COMPLETED
    elif target.category is _CANCELLED:
        event = ActivityType.WORK_ITEM_CANCELLED
    return _save_change(repo, current, proposed, actor, source, target, event, ctx, now)


@dataclass(slots=True)
class LifecycleOperations:
    _storage: Storage
    _max_batch_size: int

    def transition_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        target_status_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        target = validate(_ID, target_status_id)
        return self._change_lifecycle(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            LifecycleAction.TRANSITION,
            target,
            reason,
        )

    def start_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        target_status_id: UUID | None = None,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_lifecycle(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            LifecycleAction.START,
            target_status_id,
            reason,
        )

    def pause_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_lifecycle(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            LifecycleAction.PAUSE,
            None,
            reason,
        )

    def resume_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        target_status_id: UUID | None = None,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_lifecycle(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            LifecycleAction.RESUME,
            target_status_id,
            reason,
        )

    def complete_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        target_status_id: UUID | None = None,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_lifecycle(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            LifecycleAction.COMPLETE,
            target_status_id,
            reason,
        )

    def cancel_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        target_status_id: UUID | None = None,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_lifecycle(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            LifecycleAction.CANCEL,
            target_status_id,
            reason,
        )

    def reopen_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        target_status_id: UUID | None = None,
        disposition: DispositionInput | None = None,
        reason: str | None = None,
        deferral: ReopenDeferral | None = None,
    ) -> WorkItem:
        chosen = (
            Disposition.BACKLOG
            if disposition is None
            else Disposition(validate(_DISPOSITION, disposition))
        )
        details = validate(_DEFERRAL, deferral) if deferral is not None else None
        return self._change_lifecycle(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            LifecycleAction.REOPEN,
            target_status_id,
            reason,
            disposition=chosen,
            deferral=details,
        )

    def _change_lifecycle(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        action: LifecycleAction,
        target_status_id: UUID | None,
        reason: str | None,
        *,
        disposition: Disposition = Disposition.BACKLOG,
        deferral: ReopenDeferral | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected = validate(_VERSION, expected_version)
        target = (
            validate(_ID, target_status_id) if target_status_id is not None else None
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            current, actor = mutation_target(repo, scope, identifier, expected, ctx)
            config = require_lifecycle_config(repo, scope)
            return apply_transition(
                repo,
                scope,
                actor,
                current,
                config,
                action,
                target_id(config, action, target),
                ctx,
                disposition=disposition,
                deferral=deferral,
            )

    def bulk_transition_work_items(
        self,
        workspace_id: UUID,
        commands: list[TransitionEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._bulk_lifecycle(
            workspace_id, commands, context, LifecycleAction.TRANSITION
        )

    def bulk_complete_work_items(
        self,
        workspace_id: UUID,
        commands: list[LifecycleEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._bulk_lifecycle(
            workspace_id, commands, context, LifecycleAction.COMPLETE
        )

    def bulk_cancel_work_items(
        self,
        workspace_id: UUID,
        commands: list[LifecycleEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._bulk_lifecycle(
            workspace_id, commands, context, LifecycleAction.CANCEL
        )

    def bulk_reopen_work_items(
        self,
        workspace_id: UUID,
        commands: list[ReopenEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._bulk_lifecycle(
            workspace_id, commands, context, LifecycleAction.REOPEN
        )

    def _bulk_lifecycle(
        self,
        workspace_id: UUID,
        commands: list[TransitionEntry] | list[LifecycleEntry] | list[ReopenEntry],
        context: CallerContext | None,
        action: LifecycleAction,
    ) -> BulkResult:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(_ID, workspace_id), caller_context(context)
        result: list[WorkItem] = []
        seen: set[UUID] = set()
        with self._storage.transaction(write=True) as repo:
            for index, command in enumerate(commands):
                with batch_command(index), repo.batch_entry():
                    disposition, deferral = Disposition.BACKLOG, None
                    if action is LifecycleAction.REOPEN:
                        reopen = validate(_REOPEN, command)
                        disposition = Disposition(reopen.get("disposition", "backlog"))
                        deferral = reopen.get("deferral")
                        entry = reopen
                    elif action is LifecycleAction.TRANSITION:
                        entry = validate(_TRANSITION, command)
                    else:
                        entry = validate(_LIFECYCLE, command)
                    identifier = entry["work_item_id"]
                    require_unique_target(seen, identifier)
                    entry_context = context_reason(ctx, entry.get("reason"))
                    current, actor = mutation_target(
                        repo,
                        scope,
                        identifier,
                        entry["expected_version"],
                        entry_context,
                    )
                    config = require_lifecycle_config(repo, scope)
                    result.append(
                        apply_transition(
                            repo,
                            scope,
                            actor,
                            current,
                            config,
                            action,
                            target_id(config, action, entry.get("target_status_id")),
                            entry_context,
                            disposition=disposition,
                            deferral=deferral,
                        )
                    )
        return BulkResult(result)

    def migrate_status_references(
        self,
        workspace_id: UUID,
        from_status_id: UUID,
        to_status_id: UUID,
        commands: list[StatusMigrationEntry],
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> BulkResult:
        check_batch_size(commands, self._max_batch_size)
        scope = validate(_ID, workspace_id)
        source_id, target_id = (
            validate(_ID, from_status_id),
            validate(_ID, to_status_id),
        )
        ctx = context_reason(caller_context(context), reason)
        result: list[WorkItem] = []
        seen: set[UUID] = set()
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            source, target = (
                require_status(repo, scope, source_id),
                require_status(repo, scope, target_id),
            )
            if not target.active:
                raise WorkManagerError(
                    ErrorCode.STATUS_INACTIVE, "Destination status is inactive"
                )
            if source.category is not target.category:
                raise WorkManagerError(
                    ErrorCode.STATUS_CATEGORY_MISMATCH,
                    "Status migration must preserve lifecycle category",
                )
            if source.id == target.id:
                raise WorkManagerError(
                    ErrorCode.INVALID_STATUS_TRANSITION,
                    "Migration requires distinct statuses",
                )
            for index, command in enumerate(commands):
                with batch_command(index), repo.batch_entry():
                    entry = validate(_MIGRATION, command)
                    identifier = entry["work_item_id"]
                    require_unique_target(seen, identifier)
                    current = require_work_item(repo, scope, identifier)
                    check_version(entry["expected_version"], current.version)
                    if current.status_id != source.id:
                        raise WorkManagerError(
                            ErrorCode.INVALID_SOURCE_STATUS,
                            "Work item does not reference the source status",
                            {
                                "work_item_id": str(identifier),
                                "status_id": str(current.status_id),
                            },
                        )
                    now = utc_now()
                    proposed = replace(
                        current, status_id=target.id, status_changed_at=now
                    )
                    result.append(
                        _save_change(
                            repo,
                            current,
                            proposed,
                            actor,
                            source,
                            target,
                            ActivityType.WORK_ITEM_STATUS_MIGRATED,
                            ctx,
                            now,
                        )
                    )
        return BulkResult(result)
