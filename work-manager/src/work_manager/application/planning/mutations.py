from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TypeVar
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.batching import (
    batch_command,
    check_batch_size,
)
from work_manager.application.common import (
    creation_fingerprint,
    creation_key,
    previous_creation,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    resolve_creation_workspace,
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
from work_manager.application.outcomes.baseline import check_definition
from work_manager.application.planning.time import planning_instant, timezone_for
from work_manager.application.planning.validation import (
    CreateMilestone,
    PlanningDate,
    PlanningEntry,
    PlanningPatch,
    PlanningPatchEntry,
    PositiveMinutes,
    ReportProgressEntry,
    SetDueEntry,
    SetEstimateEntry,
    SetPriorityEntry,
)
from work_manager.application.ports import (
    CreationResult,
    ItemMutationStore,
    LifecycleStore,
    Storage,
    WorkRepository,
)
from work_manager.application.validation import (
    CallerContext,
    EffortMinutes,
    Identifier,
    PriorityInput,
    ProgressPercent,
    Text,
    Version,
    to_provenance,
    validate,
)
from work_manager.application.work.mutations import (
    WorkDraft,
    category,
    create_item,
    save_item,
)
from work_manager.core.intake import BulkResult
from work_manager.core.planning import Planning, Priority, Progress
from work_manager.core.shared import ActivityType, JsonObject, utc_now
from work_manager.core.work import WorkItem

_ID = TypeAdapter(Identifier)
_VERSION = TypeAdapter(Version)
_OPTIONAL_VERSION = TypeAdapter(Version | None)
_PATCH = TypeAdapter(PlanningPatch)
_MINUTES = TypeAdapter(EffortMinutes)
_ACTUAL = TypeAdapter(EffortMinutes | None)
_INCREMENT = TypeAdapter(PositiveMinutes)
_PROGRESS = TypeAdapter(ProgressPercent | None)
_PERCENT = TypeAdapter(ProgressPercent)
_NOTE = TypeAdapter(Text | None)
_MILESTONE = TypeAdapter(CreateMilestone)
_BULK_PATCH = TypeAdapter(PlanningPatchEntry)
_BULK_PRIORITY = TypeAdapter(SetPriorityEntry)
_BULK_DUE = TypeAdapter(SetDueEntry)
_BULK_ESTIMATE = TypeAdapter(SetEstimateEntry)
_BULK_PROGRESS = TypeAdapter(ReportProgressEntry)

EntryT = TypeVar("EntryT", bound=PlanningEntry)


def proposed_planning(previous: Planning | None, patch: PlanningPatch) -> Planning:
    current = previous or Planning()
    updated = replace(
        current,
        priority=Priority(patch["priority"])
        if "priority" in patch
        else current.priority,
        planned_start_at=patch.get("planned_start_at", current.planned_start_at),
        planned_end_at=patch.get("planned_end_at", current.planned_end_at),
        due_at=patch.get("due_at", current.due_at),
        estimated_minutes=patch.get("estimated_minutes", current.estimated_minutes),
    )
    start, end = updated.planned_start_at, updated.planned_end_at
    if start is not None and end is not None and end < start:
        raise WorkManagerError(
            ErrorCode.INVALID_PLANNING_WINDOW,
            "Planned end must be at or after planned start",
        )
    return updated


def _planning_allowed(
    repo: LifecycleStore, item: WorkItem, *, correction: bool = False
) -> None:
    if not correction and category(repo, item).terminal:
        raise WorkManagerError(
            ErrorCode.TERMINAL_PLANNING_MUTATION,
            "Reopen terminal work before making an ordinary planning change",
        )


def _correction_reason(ctx: CallerContext) -> None:
    if not ctx.get("reason", "").strip():
        raise WorkManagerError(
            ErrorCode.CORRECTION_REASON_REQUIRED, "A correction requires a reason"
        )


def _save_planning(
    repo: ItemMutationStore,
    item: WorkItem,
    proposed: Planning,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
) -> WorkItem:
    before = item.planning or Planning()
    if before == proposed:
        return item
    extra: JsonObject = {}
    for field, old, new in (
        ("estimated_minutes", before.estimated_minutes, proposed.estimated_minutes),
        ("actual_minutes", before.actual_minutes, proposed.actual_minutes),
    ):
        if old != new:
            extra[field] = {"before": old, "after": new}
    now = utc_now()
    return save_item(
        repo,
        item,
        replace(item, planning=None if proposed == Planning() else proposed),
        actor,
        event,
        ctx,
        now,
        extra=extra,
        occurred_at=now,
    )


def _apply_planning(
    repo: ItemMutationStore,
    item: WorkItem,
    actor: UUID,
    patch: PlanningPatch,
    event: ActivityType,
    ctx: CallerContext,
) -> WorkItem:
    _planning_allowed(repo, item)
    return _save_planning(
        repo, item, proposed_planning(item.planning, patch), actor, event, ctx
    )


def _actual_effort(
    repo: ItemMutationStore,
    item: WorkItem,
    actor: UUID,
    minutes: int | None,
    ctx: CallerContext,
    *,
    correction: bool = False,
) -> WorkItem:
    _planning_allowed(repo, item, correction=correction)
    planning = item.planning or Planning()
    before = planning.actual_minutes
    reduction = before is not None and (minutes is None or minutes < before)
    if correction or reduction:
        _correction_reason(ctx)
    event = (
        ActivityType.WORK_ITEM_ACTUAL_EFFORT_CORRECTED
        if correction or reduction
        else ActivityType.WORK_ITEM_ACTUAL_EFFORT_RECORDED
    )
    return _save_planning(
        repo, item, replace(planning, actual_minutes=minutes), actor, event, ctx
    )


def _progress(
    repo: ItemMutationStore,
    item: WorkItem,
    actor: UUID,
    percent: int | None,
    note: str | None,
    ctx: CallerContext,
    *,
    correction: bool = False,
) -> WorkItem:
    _planning_allowed(repo, item, correction=correction)
    before = item.progress
    reduction = before is not None and (percent is None or percent < before.percent)
    if correction or reduction:
        _correction_reason(ctx)
    if percent is None and note is not None:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "Clearing progress does not accept a report note",
        )
    if (before is None and percent is None) or (
        before is not None and (before.percent, before.note) == (percent, note)
    ):
        return item
    now = utc_now()
    progress = (
        Progress(percent=percent, reported_at=now, reported_by=actor, note=note)
        if percent is not None
        else None
    )
    event = (
        ActivityType.WORK_ITEM_PROGRESS_CLEARED
        if progress is None
        else ActivityType.WORK_ITEM_PROGRESS_CORRECTED
        if correction or reduction
        else ActivityType.WORK_ITEM_PROGRESS_REPORTED
    )
    return save_item(
        repo,
        item,
        replace(item, progress=progress),
        actor,
        event,
        ctx,
        now,
        occurred_at=now,
    )


@dataclass(slots=True)
class PlanningMutations:
    _storage: Storage
    _max_batch_size: int

    def create_milestone(
        self,
        command: CreateMilestone,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        data = validate(_MILESTONE, command)
        ctx = caller_context(context)
        planning = proposed_planning(None, data.get("planning", {}))
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            work_type = repo.work_type_by_key(scope, "milestone")
            if work_type is None:
                raise WorkManagerError(
                    ErrorCode.WORK_TYPE_NOT_FOUND, "Milestone work type is unavailable"
                )
            draft = WorkDraft(
                title=data["title"],
                type_id=work_type.id,
                description=data.get("description", ""),
                metadata=data.get("metadata", {}),
                provenance=to_provenance(data.get("provenance")),
                parent_id=data.get("parent_id"),
                planning=None if planning == Planning() else planning,
            )
            fingerprint = creation_fingerprint(draft.document())
            key = creation_key(
                "milestone.create", str(scope), str(actor), idempotency_key
            )
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_work_item(repo, scope, previous)
            require_writable_workspace(workspace)
            item = create_item(
                repo,
                scope,
                actor,
                draft,
                ActivityType.WORK_ITEM_CREATED,
                ctx,
                utc_now(),
            )
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, item.id))
            return item

    def _get_planned_item(self, workspace_id: UUID, work_item_id: UUID) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_work_item(repo, scope, identifier)

    def get_work_planning(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> Planning | None:
        return self._get_planned_item(workspace_id, work_item_id).planning

    def get_work_effort_estimate(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> int | None:
        planning = self.get_work_planning(workspace_id, work_item_id)
        return planning.estimated_minutes if planning else None

    def get_actual_effort(self, workspace_id: UUID, work_item_id: UUID) -> int | None:
        planning = self.get_work_planning(workspace_id, work_item_id)
        return planning.actual_minutes if planning else None

    def get_work_progress(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> Progress | None:
        return self._get_planned_item(workspace_id, work_item_id).progress

    def update_work_planning(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        patch: PlanningPatch,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_planning(
            workspace_id,
            work_item_id,
            patch,
            expected_version,
            context,
            reason,
            ActivityType.WORK_ITEM_PLANNING_UPDATED,
        )

    def clear_work_planning(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_planning(
            workspace_id,
            work_item_id,
            {
                "priority": "none",
                "planned_start_at": None,
                "planned_end_at": None,
                "due_at": None,
                "estimated_minutes": None,
            },
            expected_version,
            context,
            reason,
            ActivityType.WORK_ITEM_PLANNING_CLEARED,
        )

    def set_work_priority(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        priority: PriorityInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_planning(
            workspace_id,
            work_item_id,
            {"priority": priority},
            expected_version,
            context,
            reason,
            ActivityType.WORK_ITEM_PRIORITY_CHANGED,
        )

    def clear_work_priority(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self.set_work_priority(
            workspace_id, work_item_id, "none", expected_version, context, reason=reason
        )

    def set_work_planning_window(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        planned_start_at: PlanningDate | None = None,
        planned_end_at: PlanningDate | None = None,
        timezone: str | None = None,
        reason: str | None = None,
    ) -> WorkItem:
        zone = timezone_for(timezone) if timezone is not None else None
        start = (
            planning_instant(planned_start_at, zone)
            if planned_start_at is not None
            else None
        )
        end = (
            planning_instant(planned_end_at, zone)
            if planned_end_at is not None
            else None
        )
        return self._change_planning(
            workspace_id,
            work_item_id,
            {"planned_start_at": start, "planned_end_at": end},
            expected_version,
            context,
            reason,
            ActivityType.WORK_ITEM_PLANNING_WINDOW_CHANGED,
        )

    def clear_work_planning_window(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self.set_work_planning_window(
            workspace_id, work_item_id, expected_version, context, reason=reason
        )

    def set_work_due_date(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        due_at: PlanningDate | None,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        timezone: str | None = None,
        reason: str | None = None,
    ) -> WorkItem:
        zone = timezone_for(timezone) if timezone is not None else None
        due = planning_instant(due_at, zone) if due_at is not None else None
        return self._change_planning(
            workspace_id,
            work_item_id,
            {"due_at": due},
            expected_version,
            context,
            reason,
            ActivityType.WORK_ITEM_DUE_DATE_CHANGED,
        )

    def clear_work_due_date(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self.set_work_due_date(
            workspace_id, work_item_id, None, expected_version, context, reason=reason
        )

    def set_work_effort_estimate(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        minutes: int | None,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_planning(
            workspace_id,
            work_item_id,
            {"estimated_minutes": minutes},
            expected_version,
            context,
            reason,
            ActivityType.WORK_ITEM_EFFORT_ESTIMATE_CHANGED,
        )

    def clear_work_effort_estimate(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self.set_work_effort_estimate(
            workspace_id, work_item_id, None, expected_version, context, reason=reason
        )

    def _change_planning(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        patch: PlanningPatch,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        event: ActivityType,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected, data = validate(_VERSION, expected_version), validate(_PATCH, patch)
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            item, actor = mutation_target(repo, scope, identifier, expected, ctx)
            return _apply_planning(repo, item, actor, data, event, ctx)

    def set_actual_effort(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        minutes: int | None,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._set_actual_effort(
            workspace_id,
            work_item_id,
            minutes,
            expected_version,
            context,
            reason,
            correction=False,
        )

    def correct_actual_effort(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        minutes: int | None,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._set_actual_effort(
            workspace_id,
            work_item_id,
            minutes,
            expected_version,
            context,
            reason,
            correction=True,
        )

    def _set_actual_effort(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        minutes: int | None,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        *,
        correction: bool,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected, amount = (
            validate(_VERSION, expected_version),
            validate(_ACTUAL, minutes),
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            item, actor = mutation_target(repo, scope, identifier, expected, ctx)
            return _actual_effort(repo, item, actor, amount, ctx, correction=correction)

    def add_actual_effort(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        minutes: int,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected, increment = (
            validate(_VERSION, expected_version),
            validate(_INCREMENT, minutes),
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_workspace(repo, scope)
            actor_id = resolve_caller(repo, scope, ctx)
            key = creation_key(
                "work_item.add_actual_effort",
                str(scope),
                str(actor_id),
                idempotency_key,
            )
            fingerprint = creation_fingerprint(
                {"work_item_id": str(identifier), "minutes": increment}
            )
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_work_item(repo, scope, previous)
            item, actor = mutation_target(repo, scope, identifier, expected, ctx)
            current = (item.planning or Planning()).actual_minutes
            total = validate(_MINUTES, (current or 0) + increment)
            result = _actual_effort(repo, item, actor, total, ctx)
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, result.id))
            return result

    def report_work_progress(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        percent: int,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        note: str | None = None,
        reason: str | None = None,
        expected_definition_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        return self._change_progress(
            workspace_id,
            work_item_id,
            validate(_PERCENT, percent),
            expected_version,
            context,
            note,
            reason,
            correction=False,
            expected_definition_revision=expected_definition_revision,
            idempotency_key=idempotency_key,
        )

    def correct_work_progress(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        percent: int | None,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        note: str | None = None,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_progress(
            workspace_id,
            work_item_id,
            percent,
            expected_version,
            context,
            note,
            reason,
            correction=True,
        )

    def clear_work_progress(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_progress(
            workspace_id,
            work_item_id,
            None,
            expected_version,
            context,
            None,
            reason,
            correction=False,
        )

    def _change_progress(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        percent: int | None,
        expected_version: int,
        context: CallerContext | None,
        note: str | None,
        reason: str | None,
        *,
        correction: bool,
        expected_definition_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected, amount = (
            validate(_VERSION, expected_version),
            validate(_PROGRESS, percent),
        )
        ctx, note = (
            context_reason(caller_context(context), reason),
            validate(_NOTE, note),
        )
        definition = validate(_OPTIONAL_VERSION, expected_definition_revision)
        with self._storage.transaction(write=True) as repo:
            key = None
            fingerprint = ""
            if idempotency_key is not None:
                require_workspace(repo, scope)
                caller = resolve_caller(repo, scope, ctx)
                key = creation_key(
                    "work_item.report_progress",
                    str(scope),
                    str(caller),
                    idempotency_key,
                )
                fingerprint = creation_fingerprint(
                    {
                        "work_item_id": str(identifier),
                        "percent": amount,
                        "note": note,
                        "definition_revision": definition,
                        "reason": ctx.get("reason"),
                    }
                )
                previous = previous_creation(repo, key, fingerprint)
                if previous is not None:
                    return require_work_item(repo, scope, previous)
            item, actor = mutation_target(repo, scope, identifier, expected, ctx)
            if definition is not None:
                check_definition(item, definition)
            result = _progress(
                repo, item, actor, amount, note, ctx, correction=correction
            )
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, result.id))
            return result

    def bulk_update_work_planning(
        self,
        workspace_id: UUID,
        commands: list[PlanningPatchEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._batch_patches(
            workspace_id,
            commands,
            context,
            _BULK_PATCH,
            lambda row: row["patch"],
            ActivityType.WORK_ITEM_PLANNING_UPDATED,
        )

    def bulk_set_work_priority(
        self,
        workspace_id: UUID,
        commands: list[SetPriorityEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._batch_patches(
            workspace_id,
            commands,
            context,
            _BULK_PRIORITY,
            lambda row: {"priority": row["priority"]},
            ActivityType.WORK_ITEM_PRIORITY_CHANGED,
        )

    def bulk_set_due_dates(
        self,
        workspace_id: UUID,
        commands: list[SetDueEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._batch_patches(
            workspace_id,
            commands,
            context,
            _BULK_DUE,
            lambda row: {"due_at": row["due_at"]},
            ActivityType.WORK_ITEM_DUE_DATE_CHANGED,
        )

    def bulk_set_effort_estimates(
        self,
        workspace_id: UUID,
        commands: list[SetEstimateEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._batch_patches(
            workspace_id,
            commands,
            context,
            _BULK_ESTIMATE,
            lambda row: {"estimated_minutes": row["estimated_minutes"]},
            ActivityType.WORK_ITEM_EFFORT_ESTIMATE_CHANGED,
        )

    def bulk_report_progress(
        self,
        workspace_id: UUID,
        commands: list[ReportProgressEntry],
        context: CallerContext | None = None,
    ) -> BulkResult:
        return self._batch_planning(
            workspace_id,
            commands,
            context,
            _BULK_PROGRESS,
            lambda repo, item, actor, data, ctx: _progress(
                repo, item, actor, data["percent"], data.get("note"), ctx
            ),
        )

    def _batch_patches(
        self,
        workspace_id: UUID,
        commands: list[EntryT],
        context: CallerContext | None,
        adapter: TypeAdapter[EntryT],
        patch: Callable[[EntryT], PlanningPatch],
        event: ActivityType,
    ) -> BulkResult:
        return self._batch_planning(
            workspace_id,
            commands,
            context,
            adapter,
            lambda repo, item, actor, data, ctx: _apply_planning(
                repo, item, actor, patch(data), event, ctx
            ),
        )

    def _batch_planning(
        self,
        workspace_id: UUID,
        commands: list[EntryT],
        context: CallerContext | None,
        adapter: TypeAdapter[EntryT],
        apply: Callable[
            [WorkRepository, WorkItem, UUID, EntryT, CallerContext], WorkItem
        ],
    ) -> BulkResult:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(_ID, workspace_id), caller_context(context)
        seen: set[UUID] = set()
        result: list[WorkItem] = []
        with self._storage.transaction(write=True) as repo:
            for index, command in enumerate(commands):
                with batch_command(index), repo.batch_entry():
                    data = validate(adapter, command)
                    identifier = data["work_item_id"]
                    require_unique_target(seen, identifier)
                    item_context = context_reason(ctx, data.get("reason"))
                    item, actor = mutation_target(
                        repo, scope, identifier, data["expected_version"], item_context
                    )
                    result.append(apply(repo, item, actor, data, item_context))
        return BulkResult(result)
