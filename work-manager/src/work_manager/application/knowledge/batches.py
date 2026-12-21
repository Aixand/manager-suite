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
    previous_creation_record,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import (
    caller_context,
)
from work_manager.application.knowledge.records import (
    CREATE,
    ID,
    IMMUTABLE,
    PATCH,
    archive_knowledge,
    insert_knowledge,
    knowledge_fingerprint,
    new_knowledge,
    update_knowledge,
)
from work_manager.application.knowledge.rules import require_knowledge
from work_manager.application.knowledge.validation import (
    BulkKnowledgeArchive,
    BulkKnowledgeUpdate,
    CreateKnowledgeRecord,
)
from work_manager.application.ports import CreationResult, Storage
from work_manager.application.relationships.operations import RelationshipOperations
from work_manager.application.relationships.validation import CreateRelationship
from work_manager.application.validation import CallerContext, validate
from work_manager.core.knowledge import KnowledgeRecord
from work_manager.core.relationships import Relationship
from work_manager.core.shared import ActivityType, JsonValue

_UPDATE = TypeAdapter(BulkKnowledgeUpdate)
_ARCHIVE = TypeAdapter(BulkKnowledgeArchive)
_LINK = TypeAdapter(CreateRelationship)


@dataclass(slots=True)
class KnowledgeBatches:
    _storage: Storage
    _max_batch_size: int
    _relationships: RelationshipOperations

    def bulk_create_knowledge_records(
        self,
        workspace_id: UUID,
        commands: list[CreateKnowledgeRecord],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[KnowledgeRecord]:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            actor = resolve_caller(repo, scope, ctx)
            records: list[KnowledgeRecord] = []
            for index, command in enumerate(commands):
                with batch_command(index):
                    data = validate(CREATE, command)
                    ensure_batch_scope(scope, data.get("workspace_id"))
                    records.append(new_knowledge(scope, data, actor))
            key = creation_key(
                "knowledge.bulk_create", str(scope), str(actor), idempotency_key
            )
            fingerprint = creation_fingerprint(
                {
                    "commands": list[JsonValue](
                        knowledge_fingerprint(record) for record in records
                    )
                }
            )
            prior = previous_creation_record(repo, key, fingerprint)
            if prior is not None:
                return [
                    require_knowledge(repo, scope, identifier)
                    for identifier in prior.resource_ids
                ]
            require_writable_workspace(workspace)
            result: list[KnowledgeRecord] = []
            for index, record in enumerate(records):
                with batch_command(index), repo.batch_entry():
                    result.append(insert_knowledge(repo, record, actor, ctx))
            if key is not None:
                repo.add_creation(
                    key,
                    CreationResult(
                        fingerprint, result[0].id, tuple(record.id for record in result)
                    ),
                )
            return result

    def bulk_update_knowledge_records(
        self,
        workspace_id: UUID,
        commands: list[BulkKnowledgeUpdate],
        context: CallerContext | None = None,
    ) -> list[KnowledgeRecord]:
        return self._bulk_change_knowledge(
            workspace_id, commands, context, archive=False
        )

    def bulk_archive_knowledge_records(
        self,
        workspace_id: UUID,
        commands: list[BulkKnowledgeArchive],
        context: CallerContext | None = None,
    ) -> list[KnowledgeRecord]:
        return self._bulk_change_knowledge(
            workspace_id, commands, context, archive=True
        )

    def _bulk_change_knowledge(
        self,
        workspace_id: UUID,
        commands: list[BulkKnowledgeArchive] | list[BulkKnowledgeUpdate],
        context: CallerContext | None,
        *,
        archive: bool,
    ) -> list[KnowledgeRecord]:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        seen: set[UUID] = set()
        result: list[KnowledgeRecord] = []
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            for index, raw in enumerate(commands):
                with batch_command(index), repo.batch_entry():
                    entry = (
                        validate(_ARCHIVE, raw) if archive else validate(_UPDATE, raw)
                    )
                    identifier = entry["record_id"]
                    if identifier in seen:
                        raise WorkManagerError(
                            ErrorCode.VALIDATION_ERROR,
                            "A knowledge record may appear only once per batch",
                        )
                    seen.add(identifier)
                    record = require_knowledge(repo, scope, identifier)
                    check_version(entry["expected_version"], record.version)
                    if archive:
                        changed = archive_knowledge(
                            repo, record, actor, ActivityType.KNOWLEDGE_ARCHIVED, ctx
                        )
                    else:
                        assert "patch" in entry
                        changed = update_knowledge(
                            repo,
                            record,
                            validate(PATCH, entry["patch"], immutable=IMMUTABLE),
                            actor,
                            ctx,
                        )
                    result.append(changed)
        return result

    def bulk_link_knowledge(
        self,
        workspace_id: UUID,
        commands: list[CreateRelationship],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[Relationship]:
        check_batch_size(commands, self._max_batch_size)
        for index, raw in enumerate(commands):
            with batch_command(index):
                entry = validate(_LINK, raw)
                if entry["source"]["kind"] == entry["target"]["kind"] == "work_item":
                    raise WorkManagerError(
                        ErrorCode.INVALID_KNOWLEDGE_RELATIONSHIP,
                        "A knowledge batch link requires a knowledge endpoint",
                    )
        return self._relationships.bulk_create_relationships(
            workspace_id, commands, context, idempotency_key=idempotency_key
        )
