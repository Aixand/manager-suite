from dataclasses import dataclass, replace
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
    record_activity,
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
from work_manager.application.intake.mutations import context_reason
from work_manager.application.ports import (
    CreationResult,
    RelationshipMutationStore,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import (
    Page,
    RelationshipQuery,
    SortDirection,
    SortField,
    Visibility,
)
from work_manager.application.relationships.rules import (
    create_relationship_record,
    create_typed_relationship_record,
    is_decision_supersession,
    ordered_resource_endpoints,
    record_relationship,
    relationship_event,
    require_relationship,
    revise_relationship,
    validate_new_link,
    validate_relationship_endpoints,
    validate_typed_link,
    validated_edges,
)
from work_manager.application.relationships.validation import (
    AddDependency,
    CreateRelationship,
    RelationshipFields,
    RelationshipPatch,
    RelationshipQueryInput,
    RemoveRelationship,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Text,
    Version,
    validate,
)
from work_manager.core.documents import relationship_document
from work_manager.core.relationships import (
    RelatedWork,
    Relationship,
    RelationshipDirection,
    RelationshipKind,
)
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    JsonValue,
    ResourceKind,
    ResourceRef,
    utc_now,
)

_ID = TypeAdapter(Identifier)
_FLAG = TypeAdapter(bool)
_VERSION = TypeAdapter(Version)
_TEXT = TypeAdapter(Text)
_CREATE = TypeAdapter(CreateRelationship)
_PATCH = TypeAdapter(RelationshipPatch)
_QUERY = TypeAdapter(RelationshipQueryInput)
_ADD_DEPENDENCY = TypeAdapter(AddDependency)
_REMOVE = TypeAdapter(RemoveRelationship)
_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "kind",
        "source",
        "target",
        "source_id",
        "target_id",
        "created_by",
        "created_at",
        "updated_at",
        "version",
        "deleted_at",
        "archived_at",
    }
)


def relationship_query(query: RelationshipQueryInput | None) -> RelationshipQuery:
    data = validate(_QUERY, {} if query is None else query)
    if "direction" in data and "work_item_id" not in data:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "Relationship direction requires a work item"
        )
    return RelationshipQuery(
        kind=RelationshipKind(data["kind"]) if "kind" in data else None,
        source_id=data.get("source_id"),
        target_id=data.get("target_id"),
        source_kind=ResourceKind(data["source_kind"])
        if "source_kind" in data
        else None,
        target_kind=ResourceKind(data["target_kind"])
        if "target_kind" in data
        else None,
        knowledge_record_id=data.get("knowledge_record_id"),
        work_item_id=data.get("work_item_id"),
        direction=RelationshipDirection(data.get("direction", "both")),
        sort=SortField(data.get("sort", "created_at")),
        sort_direction=SortDirection(data.get("sort_direction", "desc")),
        removal_state=Visibility(data.get("removal_state", "active")),
        limit=data.get("limit", 50),
        offset=data.get("offset", 0),
    )


def relationship_command_endpoints(
    data: CreateRelationship,
) -> tuple[RelationshipKind, ResourceRef, ResourceRef]:
    kind = RelationshipKind(data["kind"])
    source, target = ordered_resource_endpoints(
        kind,
        ResourceRef(ResourceKind(data["source"]["kind"]), data["source"]["id"]),
        ResourceRef(ResourceKind(data["target"]["kind"]), data["target"]["id"]),
    )
    return kind, source, target


def _command_document(data: CreateRelationship) -> JsonObject:
    kind, source, target = relationship_command_endpoints(data)
    document: JsonObject = {
        "kind": kind.value,
        "source": str(source.id),
        "target": str(target.id),
    }
    # Keep established fingerprints for purely work-item relationship commands.
    if (
        source.kind is not ResourceKind.WORK_ITEM
        or target.kind is not ResourceKind.WORK_ITEM
    ):
        document["source_kind"] = source.kind.value
        document["target_kind"] = target.kind.value
    if "description" in data:
        document["description"] = data["description"]
    if "reason" in data:
        document["reason"] = data["reason"]
    if "metadata" in data:
        document["metadata"] = data["metadata"]
    return document


def _dependency_command(terms: AddDependency) -> CreateRelationship:
    result: CreateRelationship = {
        "kind": "depends_on",
        "source": {"kind": "work_item", "id": terms["dependent_id"]},
        "target": {"kind": "work_item", "id": terms["prerequisite_id"]},
    }
    if "description" in terms:
        result["description"] = terms["description"]
    if "reason" in terms:
        result["reason"] = terms["reason"]
    if "metadata" in terms:
        result["metadata"] = terms["metadata"]
    return result


def create_relationship_in_transaction(
    repo: WorkRepository,
    scope: UUID,
    actor: UUID,
    command: CreateRelationship,
    ctx: CallerContext,
) -> Relationship:
    kind, source, target = relationship_command_endpoints(command)
    event_context = context_reason(ctx, command.get("reason"))
    prior, result = create_typed_relationship_record(
        repo,
        scope,
        actor,
        kind,
        source,
        target,
        command,
        event_context,
    )
    event = relationship_event(kind, activating=True, restored=prior is not None)
    record_relationship(repo, actor, result, prior, event, event_context)
    return result


def _remove_relationship(
    repo: RelationshipMutationStore,
    relation: Relationship,
    actor: UUID,
    ctx: CallerContext,
) -> Relationship:
    if is_decision_supersession(relation):
        raise WorkManagerError(
            ErrorCode.KNOWLEDGE_HISTORICAL_PROTECTION,
            "Decision supersession is permanent",
        )
    if relation.deleted_at is not None:
        return relation
    now = utc_now()
    result = revise_relationship(repo, relation, replace(relation, deleted_at=now), now)
    record_relationship(
        repo,
        actor,
        result,
        relation,
        relationship_event(relation.kind, activating=False),
        ctx,
    )
    return result


@dataclass(slots=True)
class RelationshipOperations:
    _storage: Storage
    _max_batch_size: int

    def create_relationship(
        self,
        command: CreateRelationship,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> Relationship:
        data = validate(_CREATE, command)
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            key = creation_key(
                "relationship.create", str(scope), str(actor), idempotency_key
            )
            fingerprint = creation_fingerprint(_command_document(data))
            existing = previous_creation_record(repo, key, fingerprint)
            if existing is not None:
                return require_relationship(
                    repo, scope, existing.resource_id, include_removed=True
                )
            result = create_relationship_in_transaction(repo, scope, actor, data, ctx)
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, result.id))
            return result

    def get_relationship(
        self,
        workspace_id: UUID,
        relationship_id: UUID,
        *,
        include_removed: bool = False,
        available_only: bool = False,
    ) -> Relationship:
        return self._get_relationship(
            workspace_id,
            relationship_id,
            include_removed,
            dependencies_only=False,
            available_only=available_only,
        )

    def get_dependency(
        self,
        workspace_id: UUID,
        dependency_id: UUID,
        *,
        include_removed: bool = False,
        available_only: bool = False,
    ) -> Relationship:
        return self._get_relationship(
            workspace_id,
            dependency_id,
            include_removed,
            dependencies_only=True,
            available_only=available_only,
        )

    def _get_relationship(
        self,
        workspace_id: UUID,
        relationship_id: UUID,
        include_removed: bool,
        *,
        dependencies_only: bool,
        available_only: bool,
    ) -> Relationship:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, relationship_id)
        include_removed = validate(_FLAG, include_removed)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_relationship(
                repo,
                scope,
                identifier,
                include_removed=include_removed,
                dependencies_only=dependencies_only,
                available_only=validate(_FLAG, available_only),
            )

    def list_relationships(
        self,
        workspace_id: UUID,
        query: RelationshipQueryInput | None = None,
        *,
        available_only: bool = False,
    ) -> Page[Relationship]:
        scope = validate(_ID, workspace_id)
        page = replace(
            relationship_query(query), available_only=validate(_FLAG, available_only)
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_relationships(scope, page)

    def list_related_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: RelationshipQueryInput | None = None,
        *,
        available_only: bool = False,
    ) -> Page[RelatedWork]:
        scope, item_id = validate(_ID, workspace_id), validate(_ID, work_item_id)
        data = validate(_QUERY, {} if query is None else query)
        if data.get("work_item_id") not in {None, item_id}:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Relationship query refers to another work item",
            )
        page = replace(
            relationship_query({**data, "work_item_id": item_id}),
            work_pair_only=True,
            available_only=validate(_FLAG, available_only),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, item_id)
            relations = repo.list_relationships(scope, page)
            items = [
                RelatedWork(
                    relation,
                    require_work_item(
                        repo,
                        scope,
                        relation.source.id
                        if relation.target.id == item_id
                        else relation.target.id,
                    ),
                )
                for relation in relations.items
            ]
            return Page(items, relations.total, relations.limit, relations.offset)

    def update_relationship(
        self,
        workspace_id: UUID,
        relationship_id: UUID,
        patch: RelationshipPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Relationship:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, relationship_id)
        expected, data = (
            validate(_VERSION, expected_version),
            validate(_PATCH, patch, immutable=_IMMUTABLE),
        )
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_relationship(repo, scope, identifier)
            check_version(expected, current.version)
            if is_decision_supersession(current):
                raise WorkManagerError(
                    ErrorCode.KNOWLEDGE_HISTORICAL_PROTECTION,
                    "Decision supersession is permanent",
                )
            updated = revise_relationship(
                repo,
                current,
                replace(
                    current,
                    description=data.get("description", current.description),
                    reason=data.get("reason", current.reason),
                    metadata=data.get("metadata", current.metadata),
                ),
                utc_now(),
            )
            record_relationship(
                repo, actor, updated, current, ActivityType.RELATIONSHIP_UPDATED, ctx
            )
            return updated

    def remove_relationship(
        self,
        workspace_id: UUID,
        relationship_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Relationship:
        return self._remove_one(
            workspace_id,
            relationship_id,
            expected_version,
            context,
            reason,
            dependencies_only=False,
        )

    def remove_dependency(
        self,
        workspace_id: UUID,
        dependency_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Relationship:
        return self._remove_one(
            workspace_id,
            dependency_id,
            expected_version,
            context,
            reason,
            dependencies_only=True,
        )

    def _remove_one(
        self,
        workspace_id: UUID,
        relationship_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        *,
        dependencies_only: bool,
    ) -> Relationship:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, relationship_id)
        expected = validate(_VERSION, expected_version)
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            relation = require_relationship(
                repo,
                scope,
                identifier,
                include_removed=True,
                dependencies_only=dependencies_only,
            )
            check_version(expected, relation.version)
            return _remove_relationship(repo, relation, actor, ctx)

    def restore_relationship(
        self,
        workspace_id: UUID,
        relationship_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Relationship:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, relationship_id)
        expected = validate(_VERSION, expected_version)
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_relationship(
                repo, scope, identifier, include_removed=True
            )
            check_version(expected, current.version)
            if current.deleted_at is None:
                return current
            kind, source, target = current.kind, current.source, current.target
            work_pair = validate_typed_link(repo, scope, kind, source, target)
            active = repo.relationship_pair(
                scope,
                kind,
                source.id,
                target.id,
                source_kind=source.kind,
                target_kind=target.kind,
            )
            if active is not None and active.deleted_at is None:
                raise WorkManagerError(
                    ErrorCode.RELATIONSHIP_ALREADY_EXISTS,
                    "An equivalent active relationship exists",
                )
            if work_pair:
                validate_new_link(repo, scope, kind, source.id, target.id)
            result = revise_relationship(
                repo, current, replace(current, deleted_at=None), utc_now()
            )
            record_relationship(
                repo,
                actor,
                result,
                current,
                relationship_event(kind, activating=True, restored=True),
                ctx,
            )
            return result

    def add_dependency(
        self,
        workspace_id: UUID,
        dependent_id: UUID,
        prerequisite_id: UUID,
        context: CallerContext | None = None,
        *,
        description: str = "",
        reason: str | None = None,
        metadata: JsonObject | None = None,
        idempotency_key: str | None = None,
    ) -> Relationship:
        scope = validate(_ID, workspace_id)
        description = validate(_TEXT, description)
        command: CreateRelationship = {
            "workspace_id": scope,
            "kind": "depends_on",
            "source": {"kind": "work_item", "id": dependent_id},
            "target": {"kind": "work_item", "id": prerequisite_id},
        }
        if description:
            command["description"] = description
        if reason is not None:
            command["reason"] = reason
        if metadata is not None:
            command["metadata"] = metadata
        return self.create_relationship(
            command, context, idempotency_key=idempotency_key
        )

    def replace_dependency(
        self,
        workspace_id: UUID,
        dependency_id: UUID,
        new_prerequisite_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Relationship:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, dependency_id)
        destination, expected = (
            validate(_ID, new_prerequisite_id),
            validate(_VERSION, expected_version),
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_relationship(
                repo, scope, identifier, dependencies_only=True
            )
            check_version(expected, current.version)
            source, kind = current.source.id, current.kind
            validate_relationship_endpoints(repo, scope, kind, source, destination)
            if destination == current.target.id:
                return current
            validated_edges(repo, scope, kind)
            now = utc_now()
            removed = revise_relationship(
                repo, current, replace(current, deleted_at=now), now
            )
            prior = repo.relationship_pair(scope, kind, source, destination)
            if prior is not None and prior.deleted_at is None:
                result = prior
            else:
                fields: RelationshipFields = {
                    "description": current.description,
                    "metadata": current.metadata,
                    "reason": ctx.get("reason", current.reason),
                }
                _, result = create_relationship_record(
                    repo, scope, actor, kind, source, destination, fields, ctx
                )
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.RELATIONSHIP, current.id),
                ActivityType.DEPENDENCY_REPLACED,
                relationship_document(current),
                relationship_document(removed),
                ctx,
                include_unchanged=("kind", "source", "target"),
                occurred_at=now,
                extra_changes={
                    "replacement": {
                        "before": relationship_document(prior) if prior else None,
                        "after": relationship_document(result),
                    }
                },
            )
            return result

    def bulk_create_relationships(
        self,
        workspace_id: UUID,
        commands: list[CreateRelationship],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[Relationship]:
        return self._bulk_create_links(
            workspace_id, commands, context, idempotency_key, dependencies_only=False
        )

    def bulk_add_dependencies(
        self,
        workspace_id: UUID,
        commands: list[AddDependency],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[Relationship]:
        return self._bulk_create_links(
            workspace_id, commands, context, idempotency_key, dependencies_only=True
        )

    def _bulk_create_links(
        self,
        workspace_id: UUID,
        commands: list[CreateRelationship] | list[AddDependency],
        context: CallerContext | None,
        idempotency_key: str | None,
        *,
        dependencies_only: bool,
    ) -> list[Relationship]:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(_ID, workspace_id), caller_context(context)
        data: list[CreateRelationship] = []
        seen: set[tuple[RelationshipKind, ResourceRef, ResourceRef]] = set()
        for index, raw in enumerate(commands):
            with batch_command(index):
                command = (
                    _dependency_command(validate(_ADD_DEPENDENCY, raw))
                    if dependencies_only
                    else validate(_CREATE, raw)
                )
                ensure_batch_scope(scope, command.get("workspace_id"))
                pair = relationship_command_endpoints(command)
                if pair in seen:
                    raise WorkManagerError(
                        ErrorCode.VALIDATION_ERROR,
                        "A relationship pair may occur only once per batch",
                    )
                seen.add(pair)
                data.append(command)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            operation = (
                "dependency.bulk_add"
                if dependencies_only
                else "relationship.bulk_create"
            )
            key = creation_key(operation, str(scope), str(actor), idempotency_key)
            fingerprint = creation_fingerprint(
                {
                    "commands": list[JsonValue](
                        _command_document(command) for command in data
                    )
                }
            )
            existing = previous_creation_record(repo, key, fingerprint)
            if existing is not None:
                return [
                    require_relationship(repo, scope, identifier, include_removed=True)
                    for identifier in existing.resource_ids
                ]
            result: list[Relationship] = []
            for index, command in enumerate(data):
                with batch_command(index), repo.batch_entry():
                    result.append(
                        create_relationship_in_transaction(
                            repo, scope, actor, command, ctx
                        )
                    )
            if key is not None:
                repo.add_creation(
                    key,
                    CreationResult(
                        fingerprint,
                        result[0].id,
                        tuple(relation.id for relation in result),
                    ),
                )
            return result

    def bulk_remove_relationships(
        self,
        workspace_id: UUID,
        commands: list[RemoveRelationship],
        context: CallerContext | None = None,
    ) -> list[Relationship]:
        return self._bulk_remove_links(
            workspace_id, commands, context, dependencies_only=False
        )

    def bulk_remove_dependencies(
        self,
        workspace_id: UUID,
        commands: list[RemoveRelationship],
        context: CallerContext | None = None,
    ) -> list[Relationship]:
        return self._bulk_remove_links(
            workspace_id, commands, context, dependencies_only=True
        )

    def _bulk_remove_links(
        self,
        workspace_id: UUID,
        commands: list[RemoveRelationship],
        context: CallerContext | None,
        *,
        dependencies_only: bool,
    ) -> list[Relationship]:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(_ID, workspace_id), caller_context(context)
        result: list[Relationship] = []
        seen: set[UUID] = set()
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            for index, raw in enumerate(commands):
                with batch_command(index), repo.batch_entry():
                    command = validate(_REMOVE, raw)
                    identifier = command["relationship_id"]
                    if identifier in seen:
                        raise WorkManagerError(
                            ErrorCode.VALIDATION_ERROR,
                            "A relationship may occur only once per batch",
                        )
                    seen.add(identifier)
                    relation = require_relationship(
                        repo,
                        scope,
                        identifier,
                        include_removed=True,
                        dependencies_only=dependencies_only,
                    )
                    check_version(command["expected_version"], relation.version)
                    result.append(
                        _remove_relationship(
                            repo,
                            relation,
                            actor,
                            context_reason(ctx, command.get("reason")),
                        )
                    )
        return result
