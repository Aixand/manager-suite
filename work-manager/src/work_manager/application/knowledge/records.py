from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import (
    check_version,
    creation_fingerprint,
    creation_key,
    previous_creation,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    resolve_creation_workspace,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.knowledge.rules import (
    knowledge_query,
    merged_details,
    persist_revision,
    record_knowledge_activity,
    require_available,
    require_knowledge,
    require_visible,
    save_knowledge,
    validate_scope,
)
from work_manager.application.knowledge.validation import (
    CreateKnowledgeRecord,
    KnowledgePatch,
    KnowledgeQueryInput,
    KnowledgeScopeInput,
    to_knowledge_details,
    to_scope,
)
from work_manager.application.ports import (
    CreationResult,
    KnowledgeMutationStore,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import Page
from work_manager.application.reference_validation import checked_references
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Version,
    to_provenance,
    to_references,
    validate,
)
from work_manager.application.work.mutations import validate_provenance
from work_manager.core.knowledge import DecisionDetails, KnowledgeKind, KnowledgeRecord
from work_manager.core.knowledge_documents import knowledge_content
from work_manager.core.shared import ActivityType, JsonObject, Title, new_id, utc_now

ID = TypeAdapter(Identifier)
VERSION = TypeAdapter(Version)
FLAG = TypeAdapter(bool)
CREATE = TypeAdapter(CreateKnowledgeRecord)
PATCH = TypeAdapter(KnowledgePatch)
_SCOPE = TypeAdapter(KnowledgeScopeInput)
IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "kind",
        "scope",
        "provenance",
        "status",
        "created_at",
        "created_by",
        "updated_at",
        "archived_at",
        "deleted_at",
        "content_revision",
        "version",
    }
)

_CREATE_EVENTS = {
    KnowledgeKind.DECISION: ActivityType.DECISION_PROPOSED,
    KnowledgeKind.FINDING: ActivityType.FINDING_RECORDED,
    KnowledgeKind.ASSUMPTION: ActivityType.ASSUMPTION_CREATED,
    KnowledgeKind.RISK: ActivityType.RISK_CREATED,
}
_UPDATE_EVENTS = {
    KnowledgeKind.FINDING: ActivityType.FINDING_UPDATED,
    KnowledgeKind.RISK: ActivityType.RISK_UPDATED,
}


def new_knowledge(
    scope: UUID, data: CreateKnowledgeRecord, actor: UUID
) -> KnowledgeRecord:
    kind = KnowledgeKind(data["kind"])
    now = utc_now()
    origin = to_provenance(data.get("provenance"))
    return KnowledgeRecord(
        id=new_id(),
        workspace_id=scope,
        kind=kind,
        title=Title(data["title"]),
        summary=data.get("summary", ""),
        content=data.get("content", ""),
        scope=to_scope(data.get("scope")),
        details=to_knowledge_details(kind, data.get("details", {})),
        provenance=replace(origin, references=checked_references(origin.references)),
        references=checked_references(to_references(data.get("references", []))),
        metadata=data.get("metadata", {}),
        created_by=actor,
        created_at=now,
        updated_at=now,
    )


def knowledge_fingerprint(record: KnowledgeRecord) -> JsonObject:
    from work_manager.core.documents import provenance_document

    return {
        **knowledge_content(record),
        "kind": record.kind.value,
        "provenance": provenance_document(record.provenance),
        "metadata": record.metadata,
    }


def insert_knowledge(
    repo: WorkRepository, record: KnowledgeRecord, actor: UUID, ctx: CallerContext
) -> KnowledgeRecord:
    validate_provenance(repo, record.workspace_id, record.provenance)
    checked = replace(
        record, scope=validate_scope(repo, record.workspace_id, record.scope)
    )
    repo.add_knowledge(checked)
    if checked.kind is KnowledgeKind.DECISION:
        persist_revision(repo, checked, actor, ctx)
    record_knowledge_activity(
        repo,
        None,
        checked,
        actor,
        _CREATE_EVENTS.get(checked.kind, ActivityType.KNOWLEDGE_CREATED),
        ctx,
    )
    return checked


def update_knowledge(
    repo: KnowledgeMutationStore,
    current: KnowledgeRecord,
    patch: KnowledgePatch,
    actor: UUID,
    context: CallerContext,
) -> KnowledgeRecord:
    proposed = propose_knowledge_update(current, patch)
    return save_knowledge(
        repo,
        current,
        proposed,
        actor,
        _UPDATE_EVENTS.get(current.kind, ActivityType.KNOWLEDGE_UPDATED),
        context,
        utc_now(),
    )


def propose_knowledge_update(
    current: KnowledgeRecord, patch: KnowledgePatch
) -> KnowledgeRecord:
    require_available(current)
    return replace(
        current,
        title=Title(patch["title"]) if "title" in patch else current.title,
        summary=patch.get("summary", current.summary),
        content=patch.get("content", current.content),
        metadata=patch.get("metadata", current.metadata),
        references=checked_references(to_references(patch["references"]))
        if "references" in patch
        else current.references,
        details=merged_details(current, dict(patch["details"]))
        if "details" in patch
        else current.details,
    )


def archive_knowledge(
    repo: KnowledgeMutationStore,
    current: KnowledgeRecord,
    actor: UUID,
    action: ActivityType,
    context: CallerContext,
) -> KnowledgeRecord:
    at = utc_now()
    if action is ActivityType.KNOWLEDGE_DELETED:
        if (
            isinstance(current.details, DecisionDetails)
            and current.details.status.adopted
        ):
            raise WorkManagerError(
                ErrorCode.KNOWLEDGE_HISTORICAL_PROTECTION,
                "Archive an adopted decision to remove it from ordinary browsing",
            )
        proposed = replace(current, deleted_at=current.deleted_at or at)
    elif action is ActivityType.KNOWLEDGE_RESTORED:
        proposed = replace(current, deleted_at=None)
    else:
        if current.deleted_at is not None:
            raise WorkManagerError(
                ErrorCode.RESOURCE_DELETED, "Restore the knowledge record first"
            )
        if action is ActivityType.KNOWLEDGE_ARCHIVED:
            proposed = replace(current, archived_at=current.archived_at or at)
        else:
            proposed = replace(current, archived_at=None)
    return save_knowledge(repo, current, proposed, actor, action, context, at)


@dataclass(slots=True)
class KnowledgeRecords:
    _storage: Storage

    def create_knowledge_record(
        self,
        command: CreateKnowledgeRecord,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> KnowledgeRecord:
        data, ctx = validate(CREATE, command), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            value = new_knowledge(scope, data, actor)
            key = creation_key(
                "knowledge.create", str(scope), str(actor), idempotency_key
            )
            fingerprint = creation_fingerprint(knowledge_fingerprint(value))
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_knowledge(repo, scope, previous)
            require_writable_workspace(workspace)
            created = insert_knowledge(repo, value, actor, ctx)
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, created.id))
            return created

    def get_knowledge_record(
        self,
        workspace_id: UUID,
        record_id: UUID,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> KnowledgeRecord:
        return self.get_typed_knowledge(
            workspace_id, record_id, None, include_archived, include_deleted
        )

    def get_typed_knowledge(
        self,
        workspace_id: UUID,
        record_id: UUID,
        kind: KnowledgeKind | None,
        include_archived: bool,
        include_deleted: bool,
    ) -> KnowledgeRecord:
        scope, identifier = validate(ID, workspace_id), validate(ID, record_id)
        archived, deleted = (
            validate(FLAG, include_archived),
            validate(FLAG, include_deleted),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_visible(
                require_knowledge(repo, scope, identifier, kind),
                include_archived=archived,
                include_deleted=deleted,
            )

    def list_knowledge_records(
        self, workspace_id: UUID, query: KnowledgeQueryInput | None = None
    ) -> Page[KnowledgeRecord]:
        return self.list_typed_knowledge(workspace_id, query)

    def list_typed_knowledge(
        self,
        workspace_id: UUID,
        query: KnowledgeQueryInput | None,
        kind: KnowledgeKind | None = None,
    ) -> Page[KnowledgeRecord]:
        scope = validate(ID, workspace_id)
        page = knowledge_query(query)
        if kind is not None:
            if page.kind not in (None, kind):
                raise WorkManagerError(
                    ErrorCode.VALIDATION_ERROR,
                    "The query names a different knowledge kind",
                )
            page = replace(page, kind=kind)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_knowledge(scope, page)

    def update_knowledge_record(
        self,
        workspace_id: UUID,
        record_id: UUID,
        patch: KnowledgePatch,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self.update_typed_knowledge(
            workspace_id, record_id, patch, expected_version, context, None, reason
        )

    def update_typed_knowledge(
        self,
        workspace_id: UUID,
        record_id: UUID,
        patch: KnowledgePatch,
        expected_version: int,
        context: CallerContext | None,
        kind: KnowledgeKind | None,
        reason: str | None,
    ) -> KnowledgeRecord:
        scope, identifier = validate(ID, workspace_id), validate(ID, record_id)
        data = validate(PATCH, patch, immutable=IMMUTABLE)
        expected = validate(VERSION, expected_version)
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_knowledge(repo, scope, identifier, kind)
            check_version(expected, current.version)
            return update_knowledge(repo, current, data, actor, ctx)

    def change_knowledge_scope(
        self,
        workspace_id: UUID,
        record_id: UUID,
        scope: KnowledgeScopeInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        workspace, identifier = validate(ID, workspace_id), validate(ID, record_id)
        requested = to_scope(validate(_SCOPE, scope))
        expected = validate(VERSION, expected_version)
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, workspace))
            actor = resolve_caller(repo, workspace, ctx)
            record = require_knowledge(repo, workspace, identifier)
            check_version(expected, record.version)
            require_available(record)
            next_scope = validate_scope(repo, workspace, requested)
            return save_knowledge(
                repo,
                record,
                replace(record, scope=next_scope),
                actor,
                ActivityType.KNOWLEDGE_SCOPE_CHANGED,
                ctx,
                utc_now(),
            )

    def archive_knowledge_record(
        self,
        workspace_id: UUID,
        record_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._knowledge_availability(
            workspace_id,
            record_id,
            expected_version,
            context,
            reason,
            ActivityType.KNOWLEDGE_ARCHIVED,
        )

    def unarchive_knowledge_record(
        self,
        workspace_id: UUID,
        record_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._knowledge_availability(
            workspace_id,
            record_id,
            expected_version,
            context,
            reason,
            ActivityType.KNOWLEDGE_UNARCHIVED,
        )

    def delete_knowledge_record(
        self,
        workspace_id: UUID,
        record_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._knowledge_availability(
            workspace_id,
            record_id,
            expected_version,
            context,
            reason,
            ActivityType.KNOWLEDGE_DELETED,
        )

    def restore_knowledge_record(
        self,
        workspace_id: UUID,
        record_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._knowledge_availability(
            workspace_id,
            record_id,
            expected_version,
            context,
            reason,
            ActivityType.KNOWLEDGE_RESTORED,
        )

    def _knowledge_availability(
        self,
        workspace_id: UUID,
        record_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        event: ActivityType,
    ) -> KnowledgeRecord:
        scope, identifier = validate(ID, workspace_id), validate(ID, record_id)
        expected, ctx = (
            validate(VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            record = require_knowledge(repo, scope, identifier)
            check_version(expected, record.version)
            return archive_knowledge(repo, record, actor, event, ctx)
