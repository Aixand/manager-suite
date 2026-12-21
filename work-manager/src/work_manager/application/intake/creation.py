from dataclasses import dataclass
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.batching import (
    batch_command,
    check_batch_size,
    ensure_batch_scope,
)
from work_manager.application.common import (
    check_version,
    creation_fingerprint,
    creation_key,
    previous_creation,
    previous_creation_record,
    require_defaults,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    resolve_creation_workspace,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.validation import (
    BulkCaptureEntry,
    ChildDefinition,
    DiscoveredWork,
    FollowUpWork,
    QuickCapture,
)
from work_manager.application.organization.rules import require_active
from work_manager.application.ports import (
    CreationResult,
    Storage,
    WorkRepository,
    WorkspaceItemStore,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Version,
    to_references,
    validate,
)
from work_manager.application.work.mutations import WorkDraft, create_item, save_item
from work_manager.core.intake import BulkResult, DecompositionResult, capture_title
from work_manager.core.shared import ActivityType, JsonValue, ResourceKind, utc_now
from work_manager.core.work import Origin, Provenance, WorkItem, WorkKind

_ID = TypeAdapter(Identifier)
_CONTEXT = TypeAdapter(CallerContext)
_VERSION = TypeAdapter(Version)
_QUICK = TypeAdapter(QuickCapture)
_BULK_CAPTURE: TypeAdapter[BulkCaptureEntry] = TypeAdapter(BulkCaptureEntry)
_DISCOVERED = TypeAdapter(DiscoveredWork)
_FOLLOW_UP = TypeAdapter(FollowUpWork)
_CHILD = TypeAdapter(ChildDefinition)


def caller_context(context: CallerContext | None) -> CallerContext:
    return validate(_CONTEXT, context if context is not None else {})


def chosen_type(
    repo: WorkspaceItemStore,
    scope: UUID,
    type_id: UUID | None,
    type_key: str | None,
    *,
    default_kind: WorkKind | None = None,
) -> UUID:
    if type_id is not None and type_key is not None:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "Provide a work type ID or key, not both"
        )
    key = (
        type_key
        if type_key is not None
        else default_kind.value
        if default_kind is not None
        else None
    )
    if type_id is not None:
        found = repo.get_work_type(scope, type_id)
    elif key is not None:
        found = repo.work_type_by_key(scope, key)
    else:
        found = repo.get_work_type(scope, require_defaults(repo, scope).work_type_id)
    if found is None:
        raise WorkManagerError(
            ErrorCode.WORK_TYPE_NOT_FOUND, "Work type was not found in this workspace"
        )
    if not found.active:
        raise WorkManagerError(ErrorCode.WORK_TYPE_INACTIVE, "Work type is inactive")
    return found.id


def _title(title: str | None, content: str | None) -> str:
    if (content is not None and not content.strip()) or (
        title is None and content is None
    ):
        raise WorkManagerError(
            ErrorCode.EMPTY_CAPTURE_CONTENT,
            "Provide a title or nonempty captured content",
        )
    if title is not None:
        return title
    assert content is not None
    return capture_title(content)


def _quick_draft(
    repo: WorkspaceItemStore, workspace: UUID, command: QuickCapture
) -> WorkDraft:
    title = _title(command.get("title"), command["content"])
    references = to_references(command.get("references", []))
    return WorkDraft(
        title=title,
        description=command["content"],
        type_id=chosen_type(
            repo, workspace, None, None, default_kind=WorkKind.UNCLASSIFIED
        ),
        parent_id=command.get("parent_id"),
        metadata=command.get("metadata", {}),
        provenance=Provenance(
            origin=Origin.QUICK_CAPTURE,
            original_content=command["content"],
            references=references,
        ),
        references=references,
    )


def _sourced_draft(
    repo: WorkspaceItemStore,
    workspace: UUID,
    command: DiscoveredWork,
    origin: Origin,
    ctx: CallerContext,
) -> WorkDraft:
    content = command.get("content")
    title = _title(command.get("title"), content)
    references = to_references(command.get("references", []))
    return WorkDraft(
        title=title,
        description=command.get("description", content or ""),
        type_id=chosen_type(
            repo,
            workspace,
            command.get("type_id"),
            command.get("type_key"),
            default_kind=WorkKind.UNCLASSIFIED,
        ),
        parent_id=command.get("parent_id"),
        metadata=command.get("metadata", {}),
        provenance=Provenance(
            origin=origin,
            original_content=content,
            references=references,
            source_work_item_id=command["source_work_item_id"],
            source_actor_id=command.get("source_actor_id"),
            reason=command.get("reason", ctx.get("reason")),
        ),
        references=references,
    )


def _entry_workspace(entry: BulkCaptureEntry) -> UUID | None:
    if "kind" in entry:
        return entry["command"].get("workspace_id")
    return entry.get("workspace_id")


def _entry_draft(
    repo: WorkspaceItemStore, scope: UUID, entry: BulkCaptureEntry, ctx: CallerContext
) -> tuple[WorkDraft, ActivityType]:
    if "kind" not in entry:
        return _quick_draft(repo, scope, entry), ActivityType.WORK_ITEM_CAPTURED
    if entry["kind"] == "quick_capture":
        return _quick_draft(
            repo, scope, entry["command"]
        ), ActivityType.WORK_ITEM_CAPTURED
    if entry["kind"] == "discovered":
        return _sourced_draft(
            repo, scope, entry["command"], Origin.DISCOVERED, ctx
        ), ActivityType.WORK_ITEM_DISCOVERED
    return _sourced_draft(
        repo, scope, entry["command"], Origin.DERIVED, ctx
    ), ActivityType.WORK_ITEM_FOLLOW_UP_CREATED


def _capture_context(ctx: CallerContext, draft: WorkDraft) -> CallerContext:
    reason = draft.provenance.reason
    return {**ctx, "reason": reason} if reason is not None else ctx


def capture_in_transaction(
    repo: WorkRepository,
    scope: UUID,
    draft: WorkDraft,
    ctx: CallerContext,
    idempotency_key: str | None,
    event: ActivityType,
) -> WorkItem:
    workspace = require_workspace(repo, scope)
    actor = resolve_caller(repo, scope, ctx)
    key = creation_key(event.value, str(scope), str(actor), idempotency_key)
    fingerprint = creation_fingerprint(draft.document())
    existing = previous_creation(repo, key, fingerprint)
    if existing is not None:
        return require_work_item(repo, scope, existing)
    require_writable_workspace(workspace)
    ctx = _capture_context(ctx, draft)
    result = create_item(repo, scope, actor, draft, event, ctx, utc_now())
    if key is not None:
        repo.add_creation(key, CreationResult(fingerprint, result.id))
    return result


@dataclass(slots=True)
class IntakeCaptureOperations:
    _storage: Storage
    _max_batch_size: int

    def quick_capture(
        self,
        command: QuickCapture,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        data, ctx = validate(_QUICK, command), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            require_workspace(repo, scope)
            return capture_in_transaction(
                repo,
                scope,
                _quick_draft(repo, scope, data),
                ctx,
                idempotency_key,
                ActivityType.WORK_ITEM_CAPTURED,
            )

    def capture_discovered_work(
        self,
        command: DiscoveredWork,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        return self._capture_sourced(
            validate(_DISCOVERED, command),
            caller_context(context),
            idempotency_key,
            Origin.DISCOVERED,
        )

    def create_follow_up_work(
        self,
        command: FollowUpWork,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        return self._capture_sourced(
            validate(_FOLLOW_UP, command),
            caller_context(context),
            idempotency_key,
            Origin.DERIVED,
        )

    def _capture_sourced(
        self, data: DiscoveredWork, ctx: CallerContext, key: str | None, origin: Origin
    ) -> WorkItem:
        event = (
            ActivityType.WORK_ITEM_DISCOVERED
            if origin is Origin.DISCOVERED
            else ActivityType.WORK_ITEM_FOLLOW_UP_CREATED
        )
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            require_workspace(repo, scope)
            draft = _sourced_draft(repo, scope, data, origin, ctx)
            return capture_in_transaction(repo, scope, draft, ctx, key, event)

    def bulk_capture(
        self,
        commands: list[BulkCaptureEntry],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> BulkResult:
        check_batch_size(commands, self._max_batch_size)
        ctx = caller_context(context)
        entries: list[BulkCaptureEntry] = []
        for index, command in enumerate(commands):
            with batch_command(index):
                entries.append(validate(_BULK_CAPTURE, command))
        with self._storage.transaction(write=True) as repo:
            with batch_command(0), repo.batch_entry():
                scope = resolve_creation_workspace(
                    repo, _entry_workspace(entries[0]), ctx
                )
                workspace = require_workspace(repo, scope)
                actor = resolve_caller(repo, scope, ctx)
            drafts: list[tuple[WorkDraft, ActivityType]] = []
            for index, entry in enumerate(entries):
                with batch_command(index), repo.batch_entry():
                    ensure_batch_scope(scope, _entry_workspace(entry))
                    drafts.append(_entry_draft(repo, scope, entry, ctx))
            documents: list[JsonValue] = [draft.document() for draft, _ in drafts]
            fingerprint = creation_fingerprint({"commands": documents})
            key = creation_key(
                "work_item.bulk_capture", str(scope), str(actor), idempotency_key
            )
            existing = previous_creation_record(repo, key, fingerprint)
            if existing is not None:
                return BulkResult(
                    [
                        require_work_item(repo, scope, identifier)
                        for identifier in existing.resource_ids
                    ]
                )
            require_writable_workspace(workspace)
            result: list[WorkItem] = []
            for index, (draft, event) in enumerate(drafts):
                with batch_command(index), repo.batch_entry():
                    result.append(
                        create_item(
                            repo,
                            scope,
                            actor,
                            draft,
                            event,
                            _capture_context(ctx, draft),
                            utc_now(),
                        )
                    )
            if key is not None:
                repo.add_creation(
                    key,
                    CreationResult(
                        fingerprint, result[0].id, tuple(item.id for item in result)
                    ),
                )
            return BulkResult(result)

    def decompose_work_item(
        self,
        workspace_id: UUID,
        parent_id: UUID,
        children: list[ChildDefinition],
        expected_version: int,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> DecompositionResult:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, parent_id)
        expected, ctx = validate(_VERSION, expected_version), caller_context(context)
        check_batch_size(children, self._max_batch_size)
        entries: list[ChildDefinition] = []
        for index, child in enumerate(children):
            with batch_command(index):
                entries.append(validate(_CHILD, child))
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            parent = require_work_item(repo, scope, identifier)
            drafts: list[WorkDraft] = []
            for index, data in enumerate(entries):
                with batch_command(index), repo.batch_entry():
                    references = to_references(data.get("references", []))
                    drafts.append(
                        WorkDraft(
                            title=data["title"],
                            description=data.get("description", ""),
                            type_id=chosen_type(
                                repo, scope, data.get("type_id"), data.get("type_key")
                            ),
                            parent_id=identifier,
                            metadata=data.get("metadata", {}),
                            references=references,
                            provenance=Provenance(
                                origin=Origin.DERIVED,
                                source_work_item_id=identifier,
                                references=references,
                                reason=data.get("reason", ctx.get("reason")),
                            ),
                        )
                    )
            documents: list[JsonValue] = [draft.document() for draft in drafts]
            fingerprint = creation_fingerprint(
                {
                    "parent_id": str(identifier),
                    "version": expected,
                    "children": documents,
                }
            )
            key = creation_key(
                "work_item.decompose", str(scope), str(actor), idempotency_key
            )
            existing = previous_creation_record(repo, key, fingerprint)
            if existing is not None:
                return DecompositionResult(
                    parent,
                    [
                        require_work_item(repo, scope, item_id)
                        for item_id in existing.resource_ids
                    ],
                )
            require_writable_workspace(workspace)
            check_version(expected, parent.version)
            require_active(repo, ResourceKind.WORK_ITEM, parent)
            created: list[WorkItem] = []
            for index, draft in enumerate(drafts):
                with batch_command(index), repo.batch_entry():
                    child_ctx: CallerContext = (
                        {**ctx, "reason": draft.provenance.reason}
                        if draft.provenance.reason is not None
                        else ctx
                    )
                    created.append(
                        create_item(
                            repo,
                            scope,
                            actor,
                            draft,
                            ActivityType.WORK_ITEM_CREATED,
                            child_ctx,
                            utc_now(),
                        )
                    )
            child_ids: list[JsonValue] = [str(child.id) for child in created]
            updated = save_item(
                repo,
                parent,
                parent,
                actor,
                ActivityType.WORK_ITEM_DECOMPOSED,
                ctx,
                utc_now(),
                extra={"children_added": {"before": [], "after": child_ids}},
            )
            if key is not None:
                repo.add_creation(
                    key,
                    CreationResult(
                        fingerprint, identifier, tuple(child.id for child in created)
                    ),
                )
            return DecompositionResult(updated, created)
