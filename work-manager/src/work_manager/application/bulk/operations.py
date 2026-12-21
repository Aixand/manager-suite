from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import JsonValue as InputJSON
from pydantic import TypeAdapter, ValidationError, with_config
from typing_extensions import TypedDict

from work_manager.application.batching import check_batch_size
from work_manager.application.bulk.contracts import (
    BulkOperationRequest,
    BulkWorkMutationRequest,
)
from work_manager.application.bulk.dispatch import (
    apply_command,
    check_bulk_version,
    checked_payload,
    command_target,
)
from work_manager.application.bulk.models import (
    BULK_MUTATION,
    BULK_OPERATION,
    MAX_BULK_BYTES,
    MAX_BULK_TARGETS,
    BulkCommandInput,
    BulkCommandResult,
    BulkCommandType,
    BulkOperationContext,
    BulkOperationInput,
    BulkOperationResult,
    BulkPreview,
    BulkTargetInput,
    BulkTargets,
    BulkWorkAction,
    BulkWorkMutationInput,
    CollectionPayload,
    CommandState,
)
from work_manager.application.bulk.targets import select_targets
from work_manager.application.common import (
    canonical,
    creation_fingerprint,
    creation_key,
    previous_creation,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.discovery.queries import bound_session
from work_manager.application.discovery.redaction import (
    redact_context,
    redact_history_changes,
)
from work_manager.application.discovery.validation import ID, STRICT
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.queries import HistoryQuery
from work_manager.application.intake.creation import caller_context
from work_manager.application.outcomes.views import work_outcome_state
from work_manager.application.ports import (
    CreationResult,
    OrganizationStore,
    Storage,
    WorkRepository,
)
from work_manager.application.productivity import (
    find_productivity,
    new_productivity,
    record_productivity,
)
from work_manager.application.productivity_outputs import bulk_document
from work_manager.application.queries import Page
from work_manager.application.templates.rules import bounded_payload
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Pagination,
    validate,
)
from work_manager.core.discovery import DiscoveryVisibility, QueryReadCut
from work_manager.core.history import (
    FieldChange,
    diff_documents,
    field_change_document,
    read_field_changes,
)
from work_manager.core.outcome_documents import structured_document
from work_manager.core.productivity import ProductivityRecord
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
)

_BULK = ResourceKind.BULK_OPERATION
MAX_BULK_CHANGE_BYTES = 8192
_PAGINATION = TypeAdapter(Pagination)
_COLLECTION = TypeAdapter(CollectionPayload)


@with_config(STRICT)
class StoredBulkCommand(TypedDict):
    index: int
    command_type: BulkCommandType
    state: CommandState
    target: ResourceRef | None
    before_version: int | None
    after_version: int | None
    changes: list[InputJSON]
    error_code: str | None
    message: str | None
    impact_diagnostics: list[str]


@with_config(STRICT)
class StoredBulkOperation(TypedDict):
    id: Identifier | None
    operation_id: Identifier | None
    correlation_id: str | None
    atomic: bool
    committed: bool
    requested_count: int
    successful_count: int
    failed_count: int
    results: list[StoredBulkCommand]
    selection: None


_RECEIPT = TypeAdapter(StoredBulkOperation)


class _RollbackBulk(Exception):
    def __init__(self, result: BulkOperationResult | BulkPreview) -> None:
        self.result = result


def _version(document: JsonObject) -> int | None:
    version = document.get("version")
    return version if type(version) is int else None


def _bounded_changes(
    view: DiscoveryView,
    before: JsonObject,
    after: JsonObject,
) -> tuple[tuple[FieldChange, ...], bool]:
    changes: list[FieldChange] = []
    used = 0
    for change in redact_history_changes(view, diff_documents(before, after)):
        used += len(canonical(field_change_document(change)).encode("utf-8"))
        if used > MAX_BULK_CHANGE_BYTES:
            return tuple(changes), True
        changes.append(change)
    return tuple(changes), False


def _rolled(
    results: list[BulkCommandResult], commands: list[BulkCommandInput]
) -> tuple[BulkCommandResult, ...]:
    prior = [
        replace(value, state="rolled_back", after_version=None)
        if value.state == "committed"
        else value
        for value in results
    ]
    for index in range(len(results), len(commands)):
        command = commands[index]
        identifier = command.get("target_id")
        prior.append(
            BulkCommandResult(
                index,
                command["command_type"],
                "not_attempted",
                ResourceRef(ResourceKind.WORK_ITEM, identifier)
                if identifier is not None
                else None,
                None,
                None,
            )
        )
    return tuple(prior)


def _apply_batch(
    repo: WorkRepository,
    scope: UUID,
    commands: list[BulkCommandInput],
    ctx: CallerContext,
    *,
    preview: bool,
) -> tuple[BulkCommandResult, ...]:
    results: list[BulkCommandResult] = []
    seen: set[ResourceRef] = set()
    for index, command in enumerate(commands):
        target = None
        before: JsonObject = {}
        try:
            target = command_target(command)
            view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
            if target is not None:
                if target in seen:
                    raise WorkManagerError(
                        ErrorCode.BULK_TARGET_CONFLICT,
                        "A bulk batch cannot mutate the same target twice",
                    )
                seen.add(target)
                before = view.require(target)
                check_bulk_version(command, _version(before))
            prior_events = repo.productivity_activity_count()
            actual = apply_command(repo, scope, command, ctx, target)
            after = repo.discovery_document(scope, actual) or {}
            changed = repo.productivity_activity_count() > prior_events
            compare = before if actual == target else {}
            impact: tuple[str, ...] = ()
            if (
                actual.kind is ResourceKind.WORK_ITEM
                and changed
                and compare
                and compare.get("definition_revision")
                != after.get("definition_revision")
            ):
                current = repo.get_work_item(scope, actual.id)
                if current is not None:
                    state = work_outcome_state(repo, current)
                    impact = (
                        ("definition_changed", "evaluation_stale")
                        if state.stale
                        else ("definition_changed",)
                    )
            state_name: CommandState = (
                ("proposed" if preview else "committed") if changed else "no_change"
            )
            changes, limited = (
                _bounded_changes(view, compare, after)
                if changed and (not preview or actual == target)
                else ((), False)
            )
            results.append(
                BulkCommandResult(
                    index,
                    command["command_type"],
                    state_name,
                    target if preview else actual,
                    _version(before),
                    _version(after),
                    changes,
                    impact_diagnostics=(*impact, "changes_truncated")
                    if limited
                    else impact,
                )
            )
        except WorkManagerError as exc:
            results.append(
                BulkCommandResult(
                    index,
                    command["command_type"],
                    "failed",
                    target,
                    _version(before),
                    None,
                    error_code=exc.code,
                    message=exc.message,
                )
            )
            return (
                _rolled(results, commands)
                if not preview
                else (
                    *results,
                    *_rolled(results, commands)[len(results) :],
                )
            )
    return tuple(results)


def _selected_commands(
    repo: OrganizationStore,
    scope: UUID,
    request: BulkWorkMutationInput,
    resolved: BulkTargets,
) -> list[BulkCommandInput]:
    action = request["command_type"]
    payload = request.get("payload", {})
    if action == "remove_collection_membership":
        options = checked_payload(_COLLECTION, payload)
        commands: list[BulkCommandInput] = []
        for target in resolved.items:
            relation = repo.membership_for(scope, options["collection_id"], target.id)
            if relation is None or relation.deleted_at is not None:
                raise WorkManagerError(
                    ErrorCode.RESOURCE_NOT_FOUND,
                    "A selected item has no available membership in the collection",
                )
            commands.append(
                {
                    "command_type": action,
                    "target_id": relation.id,
                    "expected_version": relation.version,
                }
            )
        return commands
    return [
        {
            "command_type": action,
            "target_id": target.id,
            "expected_version": target.version,
            "payload": payload,
        }
        for target in resolved.items
    ]


def _stored(record: ProductivityRecord) -> BulkOperationResult:
    data = _RECEIPT.validate_json(canonical(record.payload))
    results = tuple(
        BulkCommandResult(
            value["index"],
            value["command_type"],
            value["state"],
            value["target"],
            value["before_version"],
            value["after_version"],
            read_field_changes(value["changes"]),
            ErrorCode(value["error_code"]) if value["error_code"] is not None else None,
            value["message"],
            tuple(value["impact_diagnostics"]),
        )
        for value in data["results"]
    )
    return BulkOperationResult(
        data["id"],
        data["operation_id"],
        data["correlation_id"],
        data["atomic"],
        data["committed"],
        data["requested_count"],
        data["successful_count"],
        data["failed_count"],
        results,
    )


def _visible_result(
    result: BulkOperationResult, view: DiscoveryView
) -> BulkOperationResult:
    results = tuple(
        replace(value, changes=redact_history_changes(view, value.changes))
        for value in result.results
        if value.target is None or view.visible(value.target)
    )
    if results == result.results:
        return replace(result, selection=None)
    return replace(
        result,
        results=results,
        requested_count=len(results),
        successful_count=sum(
            value.state in {"committed", "no_change"} for value in results
        ),
        failed_count=sum(value.state == "failed" for value in results),
        selection=None,
    )


@dataclass(slots=True)
class BulkOperations:
    _storage: Storage
    _max_batch_size: int

    def resolve_bulk_targets(
        self,
        workspace_id: UUID,
        selection: BulkTargetInput,
        *,
        context: CallerContext | None = None,
    ) -> BulkTargets:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        with self._storage.transaction() as repo:
            return select_targets(
                repo, scope, selection, ctx, min(self._max_batch_size, MAX_BULK_TARGETS)
            )

    def preview_bulk_operation(
        self,
        workspace_id: UUID,
        request: BulkOperationInput | BulkOperationRequest,
        *,
        context: CallerContext | None = None,
    ) -> BulkPreview:
        return self._preview_bulk(workspace_id, request, None, context)

    def preview_bulk_work_mutation(
        self,
        workspace_id: UUID,
        request: BulkWorkMutationInput | BulkWorkMutationRequest,
        *,
        context: CallerContext | None = None,
    ) -> BulkPreview:
        return self._preview_bulk(workspace_id, None, request, context)

    def _preview_bulk(
        self,
        workspace_id: UUID,
        request: BulkOperationInput | BulkOperationRequest | None,
        mutation: BulkWorkMutationInput | BulkWorkMutationRequest | None,
        context: CallerContext | None,
    ) -> BulkPreview:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        bounded_payload(
            request if request is not None else mutation,
            MAX_BULK_BYTES,
            ErrorCode.INVALID_BULK_COMMAND,
        )
        try:
            with self._storage.transaction(write=True) as repo:
                require_writable_workspace(require_workspace(repo, scope))
                commands, targets, cut = self._commands(
                    repo, scope, request, mutation, ctx, preview=True
                )
                results = _apply_batch(repo, scope, commands, ctx, preview=True)
                valid = all(value.state != "failed" for value in results)
                raise _RollbackBulk(
                    BulkPreview(valid, True, len(commands), cut, results, targets)
                )
        except _RollbackBulk as rollback:
            if isinstance(rollback.result, BulkPreview):
                return rollback.result
            raise

    def execute_bulk_operation(
        self,
        workspace_id: UUID,
        request: BulkOperationInput | BulkOperationRequest,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> BulkOperationResult:
        return self._execute_bulk(workspace_id, request, None, idempotency_key, context)

    def bulk_mutate_work_items(
        self,
        workspace_id: UUID,
        request: BulkWorkMutationInput | BulkWorkMutationRequest,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> BulkOperationResult:
        return self._execute_bulk(workspace_id, None, request, idempotency_key, context)

    def _execute_bulk(
        self,
        workspace_id: UUID,
        request: BulkOperationInput | BulkOperationRequest | None,
        mutation: BulkWorkMutationInput | BulkWorkMutationRequest | None,
        idempotency_key: str | None,
        context: CallerContext | None,
    ) -> BulkOperationResult:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        payload = bounded_payload(
            request if request is not None else mutation,
            MAX_BULK_BYTES,
            ErrorCode.INVALID_BULK_COMMAND,
        )
        try:
            with self._storage.transaction(write=True) as repo:
                require_writable_workspace(require_workspace(repo, scope))
                actor = resolve_caller(repo, scope, ctx)
                key = creation_key(
                    "bulk.operation", str(scope), str(actor), idempotency_key
                )
                stamp = creation_fingerprint(payload)
                previous = previous_creation(repo, key, stamp)
                if previous is not None:
                    record = find_productivity(
                        repo, scope, _BULK, previous, ErrorCode.RESOURCE_NOT_FOUND
                    )
                    return _visible_result(
                        _stored(record),
                        DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE),
                    )
                commands, targets, _ = self._commands(
                    repo, scope, request, mutation, ctx, preview=False
                )
                results = _apply_batch(repo, scope, commands, ctx, preview=False)
                failed = sum(value.state == "failed" for value in results)
                correlation = ctx.get("correlation_id")
                if failed:
                    raise _RollbackBulk(
                        BulkOperationResult(
                            None,
                            None,
                            correlation,
                            True,
                            False,
                            len(commands),
                            0,
                            failed,
                            results,
                            targets,
                        )
                    )
                history_id = repo.productivity_operation_id()
                record = new_productivity(
                    scope,
                    _BULK,
                    "Bulk operation",
                    "committed" if history_id else "no_change",
                    actor,
                    {},
                )
                identifier = history_id or record.target.id
                summary = BulkOperationResult(
                    identifier,
                    history_id,
                    correlation,
                    True,
                    True,
                    len(commands),
                    len(commands),
                    0,
                    results,
                    targets,
                )
                receipt = replace(
                    record,
                    target=ResourceRef(_BULK, identifier),
                    correlation_id=correlation,
                    payload=bulk_document(replace(summary, selection=None)),
                )
                if history_id is not None:
                    record_productivity(
                        repo, receipt, actor, ctx, ActivityType.BULK_OPERATION_COMMITTED
                    )
                else:
                    repo.productivity_add(receipt, track_history=False)
                if key is not None:
                    repo.add_creation(key, CreationResult(stamp, identifier))
                return summary
        except _RollbackBulk as rollback:
            if isinstance(rollback.result, BulkOperationResult):
                return rollback.result
            raise

    def _commands(
        self,
        repo: WorkRepository,
        scope: UUID,
        request: BulkOperationInput | BulkOperationRequest | None,
        mutation: BulkWorkMutationInput | BulkWorkMutationRequest | None,
        ctx: CallerContext,
        *,
        preview: bool,
    ) -> tuple[list[BulkCommandInput], BulkTargets | None, QueryReadCut]:
        if mutation is not None:
            try:
                data = BULK_MUTATION.validate_python(mutation)
            except ValidationError as exc:
                raise WorkManagerError(
                    ErrorCode.INVALID_BULK_COMMAND, "Invalid work mutation request"
                ) from exc
            token = data.get("selection_token")
            fresh = data.get("fresh_selection", False)
            if fresh and token is not None:
                raise WorkManagerError(
                    ErrorCode.INVALID_BULK_COMMAND,
                    "Choose either a reviewed selection or a fresh one",
                )
            targets = select_targets(
                repo,
                scope,
                data["selection"],
                ctx,
                min(self._max_batch_size, MAX_BULK_TARGETS),
                token=token,
                expected=not (preview or fresh),
            )
            return (
                _selected_commands(repo, scope, data, targets),
                targets,
                targets.read_cut,
            )
        try:
            envelope = BULK_OPERATION.validate_python(request)
        except ValidationError as exc:
            invalid = any(
                error["loc"] and error["loc"][-1] == "command_type"
                for error in exc.errors()
            )
            code = (
                ErrorCode.UNSUPPORTED_BULK_COMMAND
                if invalid
                else ErrorCode.INVALID_BULK_COMMAND
            )
            raise WorkManagerError(code, "Invalid atomic bulk operation") from exc
        commands = envelope["commands"]
        check_batch_size(commands, self._max_batch_size)
        cut = bound_session(
            repo, scope, ctx, {"bulk": structured_document(envelope)}, None, None
        ).read_cut
        return commands, None, cut

    def get_bulk_operation_context(
        self,
        workspace_id: UUID,
        operation_id: UUID,
        query: Pagination | None = None,
        *,
        context: CallerContext | None = None,
    ) -> BulkOperationContext:
        scope, identifier, ctx = (
            validate(ID, workspace_id),
            validate(ID, operation_id),
            caller_context(context),
        )
        data = validate(_PAGINATION, query or {})
        limit, offset = data.get("limit", 50), data.get("offset", 0)
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            record = find_productivity(
                repo, scope, _BULK, identifier, ErrorCode.RESOURCE_NOT_FOUND
            )
            view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
            result = _visible_result(_stored(record), view)
            events: list[ActivityEvent] = []
            if result.operation_id is not None:
                page = repo.history_activity(
                    scope, HistoryQuery(operation_id=result.operation_id, limit=5000)
                )
                if page.has_more:
                    raise WorkManagerError(
                        ErrorCode.QUERY_EVALUATION_LIMIT,
                        "Bulk activity exceeds its evaluation limit",
                    )
                events = [
                    replace(
                        value,
                        changes=redact_context(view, value.changes),
                        field_changes=redact_history_changes(view, value.field_changes),
                        revisions=tuple(
                            item
                            for item in value.revisions
                            if view.visible(item.target)
                        ),
                    )
                    for value in page.items
                    if view.visible(value.target)
                ]
            return BulkOperationContext(
                result,
                Page(events[offset : offset + limit], len(events), limit, offset),
            )

    def bulk_select_work(
        self,
        workspace_id: UUID,
        selection: BulkTargetInput,
        *,
        selection_token: str | None = None,
        fresh_selection: bool = False,
        reason: str | None = None,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> BulkOperationResult:
        return self._bulk_work(
            workspace_id,
            selection,
            "select_work",
            {"reason": reason} if reason is not None else {},
            selection_token,
            fresh_selection,
            idempotency_key,
            context,
        )

    def bulk_defer_work(
        self,
        workspace_id: UUID,
        selection: BulkTargetInput,
        *,
        review_at: datetime | None = None,
        reason: str | None = None,
        selection_token: str | None = None,
        fresh_selection: bool = False,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> BulkOperationResult:
        payload: dict[str, object] = {"reason": reason} if reason is not None else {}
        if review_at is not None:
            payload["review_at"] = review_at
        return self._bulk_work(
            workspace_id,
            selection,
            "defer_work",
            payload,
            selection_token,
            fresh_selection,
            idempotency_key,
            context,
        )

    def bulk_move_work(
        self,
        workspace_id: UUID,
        selection: BulkTargetInput,
        parent_id: UUID | None,
        *,
        selection_token: str | None = None,
        fresh_selection: bool = False,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> BulkOperationResult:
        return self._bulk_work(
            workspace_id,
            selection,
            "move_work",
            {"parent_id": parent_id},
            selection_token,
            fresh_selection,
            idempotency_key,
            context,
        )

    def bulk_add_collection_memberships(
        self,
        workspace_id: UUID,
        selection: BulkTargetInput,
        collection_id: UUID,
        *,
        selection_token: str | None = None,
        fresh_selection: bool = False,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> BulkOperationResult:
        return self._bulk_work(
            workspace_id,
            selection,
            "add_collection_membership",
            {"collection_id": collection_id},
            selection_token,
            fresh_selection,
            idempotency_key,
            context,
        )

    def bulk_remove_collection_memberships(
        self,
        workspace_id: UUID,
        selection: BulkTargetInput,
        collection_id: UUID,
        *,
        selection_token: str | None = None,
        fresh_selection: bool = False,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> BulkOperationResult:
        return self._bulk_work(
            workspace_id,
            selection,
            "remove_collection_membership",
            {"collection_id": collection_id},
            selection_token,
            fresh_selection,
            idempotency_key,
            context,
        )

    def _bulk_work(
        self,
        workspace_id: UUID,
        selection: BulkTargetInput,
        command: BulkWorkAction,
        payload: dict[str, object],
        token: str | None,
        fresh: bool,
        key: str | None,
        context: CallerContext | None,
    ) -> BulkOperationResult:
        request: BulkWorkMutationInput = {
            "selection": selection,
            "command_type": command,
            "payload": payload,
            "fresh_selection": fresh,
        }
        if token is not None:
            request["selection_token"] = token
        return self.bulk_mutate_work_items(
            workspace_id, request, idempotency_key=key, context=context
        )
