from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from heapq import nsmallest
from typing import NotRequired
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter, ValidationError, with_config
from typing_extensions import TypedDict

from work_manager.application.common import (
    check_version,
    creation_fingerprint,
    creation_key,
    previous_creation,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.discovery.validation import ID, STRICT, TIME
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import (
    CreationResult,
    ProductivityContextStore,
    ProductivityStore,
    Storage,
    WorkRepository,
)
from work_manager.application.productivity import (
    amend_productivity,
    find_productivity,
    map_page,
    new_productivity,
    record_productivity,
)
from work_manager.application.queries import Page, PageQuery
from work_manager.application.recurrences.models import (
    CREATE_RECURRENCE,
    EPOCHS,
    LIST_RECURRENCES,
    MAX_ACTIVE_RECURRENCES,
    MAX_RECURRENCE_CATCH_UP,
    MAX_RECURRENCE_EPOCHS,
    MAX_RECURRENCE_LOOKAHEAD_DAYS,
    MAX_RECURRENCE_PERIODS,
    MAX_RECURRENCE_WINDOW_DAYS,
    PATCH_RECURRENCE,
    RECURRENCE_WINDOW,
    CreateRecurrence,
    DueRecurrences,
    OccurrenceState,
    RecurrenceAttempt,
    RecurrenceBatchResult,
    RecurrenceContext,
    RecurrenceDefinition,
    RecurrenceEpoch,
    RecurrenceOccurrence,
    RecurrencePatch,
    RecurrenceQuery,
    RecurrenceState,
    RecurrenceWindow,
    recurrence_rule,
)
from work_manager.application.templates.models import TemplateInstantiationInput
from work_manager.application.templates.operations import (
    create_from_plan,
    load_template,
    plan_template,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Name,
    Pagination,
    Version,
    validate,
)
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.outcome_documents import structured_document
from work_manager.core.productivity import ProductivityRecord
from work_manager.core.recurrence import local_instant, occurrence_id, periods
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
    utc_now,
)
from work_manager.core.work import Origin, Provenance

_RECURRENCE = ResourceKind.RECURRENCE
_OCCURRENCE = ResourceKind.RECURRENCE_OCCURRENCE
_VERSION = TypeAdapter(Version)
_PAGINATION = TypeAdapter(Pagination)
_STATE = TypeAdapter(RecurrenceState)
_OCCURRENCE_STATE = TypeAdapter(OccurrenceState)
_REASON = TypeAdapter(Name)


@with_config(STRICT)
class OccurrenceReceipt(TypedDict):
    template_id: Identifier
    template_content_revision: Version
    created_work_item_ids: list[Identifier]
    instantiation_id: NotRequired[Identifier]
    reason: NotRequired[str]


_RECEIPT = TypeAdapter(OccurrenceReceipt)


def _recurrence(
    repo: ProductivityContextStore, scope: UUID, identifier: UUID
) -> ProductivityRecord:
    return find_productivity(
        repo, scope, _RECURRENCE, identifier, ErrorCode.RECURRENCE_NOT_FOUND
    )


def _stored(value: ProductivityRecord) -> RecurrenceDefinition:
    epochs = tuple(EPOCHS.validate_python(value.payload.get("epochs")))
    latest = epochs[-1]
    return RecurrenceDefinition(
        value.target.id,
        value.workspace_id,
        value.name,
        _STATE.validate_python(value.state),
        value.version,
        epochs[0]["effective_at"],
        latest["schedule"],
        latest["template_id"],
        latest["template_content_revision"],
        latest["ends_at"],
        latest["maximum_occurrences"],
        latest["parameters"],
        epochs,
        value.created_at,
        value.updated_at,
        value.created_by,
    )


def _payload(epochs: tuple[RecurrenceEpoch, ...]) -> JsonObject:
    return structured_document({"epochs": epochs})


def _validate_epoch(repo: WorkRepository, scope: UUID, epoch: RecurrenceEpoch) -> None:
    recurrence_rule(epoch["schedule"])
    end = epoch["ends_at"]
    if end is not None and end < epoch["effective_at"]:
        raise WorkManagerError(
            ErrorCode.INVALID_RECURRENCE_RULE,
            "End must be on or after the schedule boundary",
        )
    template = load_template(repo, scope, epoch["template_id"])
    plan_template(
        repo,
        scope,
        template,
        {
            "template_content_revision": epoch["template_content_revision"],
            "parameters": epoch["parameters"],
        },
    )


def _state_at(scheduled: datetime, at: datetime) -> OccurrenceState:
    return "upcoming" if scheduled > at else "due" if scheduled == at else "missed"


def _scheduled(
    recurrence: RecurrenceDefinition,
    lower: datetime,
    upper: datetime,
) -> Iterator[tuple[datetime, RecurrenceEpoch]]:
    ordinal = steps = 0
    epochs = recurrence.epochs
    for index, epoch in enumerate(epochs):
        start = epoch["effective_at"]
        if start > upper:
            break
        next_start = (
            epochs[index + 1]["effective_at"] if index + 1 < len(epochs) else None
        )
        ceiling = min(upper, epoch["ends_at"] or upper)
        if next_start is not None:
            ceiling = min(ceiling, next_start - timedelta(microseconds=1))
        if start > ceiling:
            continue
        rule = recurrence_rule(epoch["schedule"])
        zone = ZoneInfo(rule.timezone)
        try:
            anchor, last_day = (
                start.astimezone(zone).date(),
                ceiling.astimezone(zone).date(),
            )
        except (ValueError, OverflowError) as exc:
            raise WorkManagerError(
                ErrorCode.INVALID_RECURRENCE_RULE,
                "Schedule cannot be represented in its timezone",
            ) from exc
        for boundary, days in periods(rule, anchor):
            if boundary > last_day:
                break
            maximum = epoch["maximum_occurrences"]
            if maximum is not None and ordinal >= maximum:
                break
            steps += 1
            if steps > MAX_RECURRENCE_PERIODS:
                raise WorkManagerError(
                    ErrorCode.RECURRENCE_GENERATION_LIMIT,
                    "Schedule exceeds the bounded calendar evaluation",
                )
            for day in days:
                if maximum is not None and ordinal >= maximum:
                    break
                instant = local_instant(day, rule.local_time, zone)
                if instant is not None and start <= instant <= ceiling:
                    ordinal += 1
                    if instant >= lower:
                        yield instant, epoch


def _candidate(
    recurrence: RecurrenceDefinition,
    scheduled: datetime,
    epoch: RecurrenceEpoch,
    evaluated_at: datetime,
) -> RecurrenceOccurrence:
    return RecurrenceOccurrence(
        occurrence_id(recurrence.id, scheduled),
        recurrence.workspace_id,
        recurrence.id,
        scheduled,
        _state_at(scheduled, evaluated_at),
        epoch["template_id"],
        epoch["template_content_revision"],
    )


def _receipt(value: ProductivityRecord, view: DiscoveryView) -> RecurrenceOccurrence:
    data = _RECEIPT.validate_python(value.payload)
    if value.parent is None or value.scheduled_for is None:
        raise WorkManagerError(
            ErrorCode.HISTORY_INTEGRITY_ERROR, "Occurrence provenance is incomplete"
        )
    materialized = value.state == "materialized"
    return RecurrenceOccurrence(
        value.target.id,
        value.workspace_id,
        value.parent.id,
        value.scheduled_for,
        _OCCURRENCE_STATE.validate_python(value.state),
        data["template_id"],
        data["template_content_revision"],
        tuple(
            item
            for item in data["created_work_item_ids"]
            if view.visible(ResourceRef(ResourceKind.WORK_ITEM, item))
        ),
        data.get("instantiation_id"),
        value.created_at if materialized else None,
        value.created_by if materialized else None,
        value.created_at if not materialized else None,
        value.created_by if not materialized else None,
        data.get("reason"),
    )


def _receipts(
    repo: ProductivityStore,
    recurrence: RecurrenceDefinition,
    lower: datetime,
    upper: datetime,
) -> dict[datetime, ProductivityRecord]:
    page = repo.productivity_list(
        recurrence.workspace_id,
        _OCCURRENCE,
        PageQuery(limit=MAX_RECURRENCE_PERIODS),
        parent=ResourceRef(_RECURRENCE, recurrence.id),
        scheduled_from=lower,
        scheduled_until=upper,
    )
    if page.has_more:
        raise WorkManagerError(
            ErrorCode.RECURRENCE_GENERATION_LIMIT,
            "Occurrence history exceeds the bounded calendar evaluation",
        )
    return {
        record.scheduled_for: record
        for record in page.items
        if record.scheduled_for is not None
    }


def _future(at: datetime, days: int) -> datetime:
    try:
        return at + timedelta(days=days)
    except OverflowError as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_OCCURRENCE, "Occurrence window exceeds the calendar"
        ) from exc


@dataclass(slots=True)
class RecurrenceOperations:
    _storage: Storage

    def create_recurrence(
        self,
        workspace_id: UUID,
        command: CreateRecurrence,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> RecurrenceDefinition:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        try:
            data = CREATE_RECURRENCE.validate_python(command)
        except ValidationError as exc:
            raise WorkManagerError(
                ErrorCode.INVALID_RECURRENCE_RULE, "Invalid recurrence configuration"
            ) from exc
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            key = creation_key(
                "recurrence.create", str(scope), str(actor), idempotency_key
            )
            stamp = creation_fingerprint(structured_document(data))
            prior = previous_creation(repo, key, stamp)
            if prior is not None:
                return _stored(_recurrence(repo, scope, prior))
            template = load_template(repo, scope, data["template_id"])
            revision = data.get("template_content_revision", template.content_revision)
            if revision is None:
                raise WorkManagerError(
                    ErrorCode.TEMPLATE_REVISION_NOT_FOUND,
                    "The template revision is unavailable",
                )
            epoch: RecurrenceEpoch = {
                "effective_at": data["starts_at"],
                "ends_at": data.get("ends_at"),
                "template_id": data["template_id"],
                "template_content_revision": revision,
                "schedule": data["schedule"],
                "maximum_occurrences": data.get("maximum_occurrences"),
                "parameters": data.get("parameters", {}),
            }
            _validate_epoch(repo, scope, epoch)
            value = new_productivity(
                scope,
                _RECURRENCE,
                data["name"],
                "active",
                actor,
                _payload((epoch,)),
                parent=template.target,
                parent_revision=revision,
            )
            record_productivity(
                repo, value, actor, ctx, ActivityType.RECURRENCE_CREATED
            )
            if key is not None:
                repo.add_creation(key, CreationResult(stamp, value.target.id))
            return _stored(value)

    def get_recurrence(
        self, workspace_id: UUID, recurrence_id: UUID
    ) -> RecurrenceDefinition:
        scope, identifier = validate(ID, workspace_id), validate(ID, recurrence_id)
        with self._storage.transaction() as repo:
            return _stored(_recurrence(repo, scope, identifier))

    def list_recurrences(
        self, workspace_id: UUID, query: RecurrenceQuery | None = None
    ) -> Page[RecurrenceDefinition]:
        scope, data = (
            validate(ID, workspace_id),
            validate(LIST_RECURRENCES, query or {}),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            state = data.get(
                "state", None if data.get("include_inactive") else "active"
            )
            records = repo.productivity_list(
                scope,
                _RECURRENCE,
                PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0)),
                state=state,
            )
            return map_page(records, [_stored(value) for value in records.items])

    def update_recurrence(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        patch: RecurrencePatch,
        expected_version: int,
        *,
        context: CallerContext | None = None,
    ) -> RecurrenceDefinition:
        scope, identifier, version = (
            validate(ID, workspace_id),
            validate(ID, recurrence_id),
            validate(_VERSION, expected_version),
        )
        ctx = caller_context(context)
        try:
            data = PATCH_RECURRENCE.validate_python(patch)
        except ValidationError as exc:
            raise WorkManagerError(
                ErrorCode.INVALID_RECURRENCE_RULE, "Invalid recurrence update"
            ) from exc
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            record = _recurrence(repo, scope, identifier)
            check_version(version, record.version)
            value = _stored(record)
            if value.state == "retired":
                raise WorkManagerError(
                    ErrorCode.RECURRENCE_INACTIVE, "The recurrence is retired"
                )
            proposed = replace(record, name=data.get("name", value.name))
            if data.keys() - {"name", "effective_at"}:
                proposed = self._schedule_update(repo, proposed, value, data)
            return _stored(
                amend_productivity(
                    repo,
                    record,
                    proposed,
                    version,
                    actor,
                    ctx,
                    ActivityType.RECURRENCE_UPDATED,
                )
            )

    @staticmethod
    def _schedule_update(
        repo: WorkRepository,
        proposed: ProductivityRecord,
        value: RecurrenceDefinition,
        data: RecurrencePatch,
    ) -> ProductivityRecord:
        boundary = data.get("effective_at")
        previous = value.epochs[-1]
        if (
            "template_id" in data
            and data["template_id"] != previous["template_id"]
            and "template_content_revision" not in data
        ):
            raise WorkManagerError(
                ErrorCode.INVALID_RECURRENCE_RULE,
                "Changing templates requires an explicit template revision",
            )
        if (
            boundary is None
            or boundary <= previous["effective_at"]
            or boundary < utc_now()
        ):
            raise WorkManagerError(
                ErrorCode.INVALID_RECURRENCE_RULE,
                "Schedule changes require a later, future effective boundary",
            )
        if len(value.epochs) >= MAX_RECURRENCE_EPOCHS:
            raise WorkManagerError(
                ErrorCode.RECURRENCE_GENERATION_LIMIT, "Too many schedule revisions"
            )
        if repo.productivity_list(
            value.workspace_id,
            _OCCURRENCE,
            PageQuery(limit=1),
            parent=proposed.target,
            scheduled_from=boundary,
        ).total:
            raise WorkManagerError(
                ErrorCode.INVALID_RECURRENCE_RULE,
                "The boundary overlaps recorded occurrences",
            )
        epoch: RecurrenceEpoch = {
            "effective_at": boundary,
            "schedule": data.get("schedule", previous["schedule"]),
            "template_id": data.get("template_id", previous["template_id"]),
            "template_content_revision": data.get(
                "template_content_revision", previous["template_content_revision"]
            ),
            "ends_at": data.get("ends_at", previous["ends_at"]),
            "maximum_occurrences": data.get(
                "maximum_occurrences", previous["maximum_occurrences"]
            ),
            "parameters": data.get("parameters", previous["parameters"]),
        }
        _validate_epoch(repo, value.workspace_id, epoch)
        return replace(
            proposed,
            parent=ResourceRef(ResourceKind.WORK_TEMPLATE, epoch["template_id"]),
            parent_revision=epoch["template_content_revision"],
            payload=_payload((*value.epochs, epoch)),
        )

    def pause_recurrence(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        expected_version: int,
        *,
        context: CallerContext | None = None,
    ) -> RecurrenceDefinition:
        return self._recurrence_state(
            workspace_id,
            recurrence_id,
            expected_version,
            "paused",
            ActivityType.RECURRENCE_PAUSED,
            context,
        )

    def resume_recurrence(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        expected_version: int,
        *,
        context: CallerContext | None = None,
    ) -> RecurrenceDefinition:
        return self._recurrence_state(
            workspace_id,
            recurrence_id,
            expected_version,
            "active",
            ActivityType.RECURRENCE_RESUMED,
            context,
        )

    def retire_recurrence(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        expected_version: int,
        *,
        context: CallerContext | None = None,
    ) -> RecurrenceDefinition:
        return self._recurrence_state(
            workspace_id,
            recurrence_id,
            expected_version,
            "retired",
            ActivityType.RECURRENCE_RETIRED,
            context,
        )

    def _recurrence_state(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        expected: int,
        state: RecurrenceState,
        event: ActivityType,
        context: CallerContext | None,
    ) -> RecurrenceDefinition:
        scope, identifier, version = (
            validate(ID, workspace_id),
            validate(ID, recurrence_id),
            validate(_VERSION, expected),
        )
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            prior = _recurrence(repo, scope, identifier)
            if prior.state == "retired" and state != "retired":
                raise WorkManagerError(
                    ErrorCode.RECURRENCE_INACTIVE,
                    "Retired recurrences cannot be resumed",
                )
            return _stored(
                amend_productivity(
                    repo, prior, replace(prior, state=state), version, actor, ctx, event
                )
            )

    def preview_recurrence_occurrences(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        request: RecurrenceWindow | None = None,
        *,
        context: CallerContext | None = None,
    ) -> DueRecurrences:
        scope, identifier, ctx = (
            validate(ID, workspace_id),
            validate(ID, recurrence_id),
            caller_context(context),
        )
        data = validate(RECURRENCE_WINDOW, request or {})
        at = data.get("as_of", utc_now())
        start = data.get("window_start", at)
        end = data["window_end"] if "window_end" in data else _future(start, 30)
        if end < start or end - start > timedelta(days=MAX_RECURRENCE_WINDOW_DAYS):
            raise WorkManagerError(
                ErrorCode.INVALID_OCCURRENCE,
                "Occurrence preview window is outside the supported range",
            )
        size = data.get("limit", 50)
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
            recurrence = _stored(_recurrence(repo, scope, identifier))
            saved = _receipts(repo, recurrence, start, end)
            values: list[RecurrenceOccurrence] = []
            for when, epoch in _scheduled(recurrence, start, end):
                if when in saved:
                    values.append(_receipt(saved[when], view))
                else:
                    values.append(_candidate(recurrence, when, epoch, at))
                if len(values) > size:
                    break
            return DueRecurrences(tuple(values[:size]), at, len(values) > size)

    def list_due_recurrences(
        self,
        workspace_id: UUID,
        *,
        as_of: datetime | None = None,
        limit: int = 50,
        context: CallerContext | None = None,
    ) -> DueRecurrences:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        at = validate(TIME, as_of) if as_of is not None else utc_now()
        size = validate(RECURRENCE_WINDOW, {"limit": limit}).get("limit", 50)
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            page = repo.productivity_list(
                scope,
                _RECURRENCE,
                PageQuery(limit=MAX_ACTIVE_RECURRENCES),
                state="active",
            )
            if page.has_more:
                raise WorkManagerError(
                    ErrorCode.RECURRENCE_GENERATION_LIMIT,
                    "Too many active recurrences for exact due selection",
                )
            earliest = nsmallest(
                size + 1,
                self._due_population(repo, page.items, at, size + 1),
                key=lambda value: (value.scheduled_for, value.recurrence_id),
            )
            return DueRecurrences(tuple(earliest[:size]), at, len(earliest) > size)

    @staticmethod
    def _due_population(
        repo: ProductivityStore,
        records: list[ProductivityRecord],
        at: datetime,
        maximum: int,
    ) -> Iterator[RecurrenceOccurrence]:
        for raw in records:
            value = _stored(raw)
            saved = _receipts(repo, value, value.starts_at, at)
            yielded = 0
            for when, epoch in _scheduled(value, value.starts_at, at):
                if when not in saved:
                    yield _candidate(value, when, epoch, at)
                    yielded += 1
                    if yielded == maximum:
                        break

    def materialize_recurrence_occurrence(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        scheduled_for: datetime,
        *,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> RecurrenceOccurrence:
        return self._settle_occurrence(
            workspace_id, recurrence_id, scheduled_for, as_of, None, context
        )

    def skip_recurrence_occurrence(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        scheduled_for: datetime,
        reason: str,
        *,
        context: CallerContext | None = None,
    ) -> RecurrenceOccurrence:
        return self._settle_occurrence(
            workspace_id,
            recurrence_id,
            scheduled_for,
            None,
            validate(_REASON, reason),
            context,
        )

    def _settle_occurrence(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        scheduled_for: datetime,
        as_of: datetime | None,
        reason: str | None,
        context: CallerContext | None,
    ) -> RecurrenceOccurrence:
        scope, identifier, when = (
            validate(ID, workspace_id),
            validate(ID, recurrence_id),
            validate(TIME, scheduled_for),
        )
        at = validate(TIME, as_of) if as_of is not None else utc_now()
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            record = _recurrence(repo, scope, identifier)
            view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
            key = occurrence_id(identifier, when)
            existing = repo.productivity_get(scope, ResourceRef(_OCCURRENCE, key))
            if existing is not None:
                if existing.state == "skipped" and reason is None:
                    raise WorkManagerError(
                        ErrorCode.OCCURRENCE_ALREADY_SKIPPED,
                        "The occurrence was skipped",
                    )
                if existing.state == "materialized" and reason is not None:
                    raise WorkManagerError(
                        ErrorCode.OCCURRENCE_ALREADY_MATERIALIZED,
                        "The occurrence is already materialized",
                    )
                return _receipt(existing, view)
            if record.state != "active" and (
                reason is None or record.state == "retired"
            ):
                raise WorkManagerError(
                    ErrorCode.RECURRENCE_INACTIVE, "The recurrence is inactive"
                )
            if reason is None and when > at:
                raise WorkManagerError(
                    ErrorCode.INVALID_OCCURRENCE, "The occurrence is not yet due"
                )
            value = _stored(record)
            candidate = next(_scheduled(value, when, when), None)
            if candidate is None:
                raise WorkManagerError(
                    ErrorCode.INVALID_OCCURRENCE,
                    "The timestamp is outside the recurrence schedule",
                )
            _, epoch = candidate
            payload: OccurrenceReceipt = {
                "template_id": epoch["template_id"],
                "template_content_revision": epoch["template_content_revision"],
                "created_work_item_ids": [],
            }
            if reason is None:
                template = load_template(repo, scope, epoch["template_id"])
                request: TemplateInstantiationInput = {
                    "template_content_revision": epoch["template_content_revision"],
                    "parameters": epoch["parameters"],
                }
                plan, values = plan_template(repo, scope, template, request)
                result = create_from_plan(
                    repo,
                    scope,
                    actor,
                    plan,
                    request,
                    ctx,
                    parameters=values,
                    provenance=Provenance(
                        origin=Origin.RECURRING,
                        recurrence_id=identifier,
                        recurrence_occurrence_id=key,
                        scheduled_for=when,
                    ),
                )
                payload["created_work_item_ids"] = list(result.work_item_ids)
                payload["instantiation_id"] = result.id
            else:
                payload["reason"] = reason
            event = (
                ActivityType.OCCURRENCE_MATERIALIZED
                if reason is None
                else ActivityType.OCCURRENCE_SKIPPED
            )
            occurrence = new_productivity(
                scope,
                _OCCURRENCE,
                value.name,
                "materialized" if reason is None else "skipped",
                actor,
                structured_document(payload),
                parent=record.target,
            )
            occurrence = replace(
                occurrence, target=ResourceRef(_OCCURRENCE, key), scheduled_for=when
            )
            event_context: CallerContext = (
                ctx if reason is None else {**ctx, "reason": reason}
            )
            return _receipt(
                record_productivity(repo, occurrence, actor, event_context, event), view
            )

    def materialize_due_occurrences(
        self,
        workspace_id: UUID,
        *,
        as_of: datetime | None = None,
        limit: int = 10,
        context: CallerContext | None = None,
    ) -> RecurrenceBatchResult:
        if type(limit) is not int or not 1 <= limit <= MAX_RECURRENCE_CATCH_UP:
            raise WorkManagerError(
                ErrorCode.RECURRENCE_GENERATION_LIMIT,
                "Catch-up count is outside the supported range",
            )
        due = self.list_due_recurrences(
            workspace_id, as_of=as_of, limit=limit, context=context
        )
        attempts: list[RecurrenceAttempt] = []
        for candidate in due.items:
            try:
                value = self.materialize_recurrence_occurrence(
                    workspace_id,
                    candidate.recurrence_id,
                    candidate.scheduled_for,
                    as_of=due.evaluated_at,
                    context=context,
                )
            except WorkManagerError as exc:
                attempts.append(RecurrenceAttempt(candidate, exc.code, exc.message))
            else:
                attempts.append(RecurrenceAttempt(value))
        return RecurrenceBatchResult(tuple(attempts), due.evaluated_at, due.has_more)

    def list_recurrence_occurrences(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        query: Pagination | None = None,
        *,
        context: CallerContext | None = None,
    ) -> Page[RecurrenceOccurrence]:
        scope, identifier, ctx = (
            validate(ID, workspace_id),
            validate(ID, recurrence_id),
            caller_context(context),
        )
        data = validate(_PAGINATION, query or {})
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            recurrence = _recurrence(repo, scope, identifier)
            page = repo.productivity_list(
                scope,
                _OCCURRENCE,
                PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0)),
                parent=recurrence.target,
            )
            view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
            return map_page(page, [_receipt(value, view) for value in page.items])

    def get_recurrence_context(
        self,
        workspace_id: UUID,
        recurrence_id: UUID,
        query: Pagination | None = None,
        *,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> RecurrenceContext:
        scope, identifier, ctx = (
            validate(ID, workspace_id),
            validate(ID, recurrence_id),
            caller_context(context),
        )
        data = validate(_PAGINATION, query or {})
        at = validate(TIME, as_of) if as_of is not None else utc_now()
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            record = _recurrence(repo, scope, identifier)
            value = _stored(record)
            epoch = next(
                (
                    epoch
                    for epoch in reversed(value.epochs)
                    if epoch["effective_at"] <= at
                ),
                value.epochs[0],
            )
            page = repo.productivity_list(
                scope,
                _OCCURRENCE,
                PageQuery(limit=data.get("limit", 20), offset=data.get("offset", 0)),
                parent=record.target,
            )
            view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
            history = map_page(page, [_receipt(item, view) for item in page.items])
            notes: list[str] = []
            try:
                _validate_epoch(repo, scope, epoch)
            except WorkManagerError as exc:
                notes.append(exc.code.value)
            due: int | None = None
            upcoming = None
            if value.state != "retired":
                try:
                    horizon = _future(at, MAX_RECURRENCE_LOOKAHEAD_DAYS)
                    tracked = _receipts(repo, value, value.starts_at, horizon)
                    due = sum(
                        when not in tracked
                        for when, _ in _scheduled(value, value.starts_at, at)
                    )
                    upcoming = next(
                        (
                            when
                            for when, _ in _scheduled(value, at, horizon)
                            if when not in tracked
                        ),
                        None,
                    )
                except WorkManagerError as exc:
                    notes.append(exc.code.value)
            return RecurrenceContext(
                value,
                epoch["template_content_revision"],
                upcoming,
                due,
                history,
                tuple(notes),
                history.has_more
                or ErrorCode.RECURRENCE_GENERATION_LIMIT.value in notes,
            )
