from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.actors import (
    require_participant,
)
from work_manager.application.assignments.validation import (
    AssignmentPatch,
    AssignmentQueryInput,
    CreateAssignment,
    DelegatedRoleInput,
)
from work_manager.application.common import (
    canonical,
    check_version,
    creation_fingerprint,
    creation_key,
    previous_creation,
    previous_creation_record,
    record_activity,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    resolve_creation_workspace,
    write_conflict,
)
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.organization.rules import require_active
from work_manager.application.ports import (
    ActivityStore,
    ActorStore,
    AssignmentStore,
    CreationKey,
    CreationResult,
    HierarchyLifecycleStore,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import (
    AssignmentQuery,
    Page,
    SortDirection,
    SortField,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Version,
    validate,
)
from work_manager.application.work.mutations import category
from work_manager.core.accountability import (
    Assignment,
    AssignmentParticipant,
    AssignmentRole,
    AssignmentState,
    ReassignmentResult,
)
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.documents import assignment_document
from work_manager.core.shared import (
    ActivityType,
    ActorKind,
    JsonObject,
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)

_ID = TypeAdapter(Identifier)
_OPTIONAL_ID = TypeAdapter(Identifier | None)
_VERSION = TypeAdapter(Version)
_OPTIONAL_VERSION = TypeAdapter(Version | None)
_BOOL = TypeAdapter(bool)
_CREATE = TypeAdapter(CreateAssignment)
_PATCH = TypeAdapter(AssignmentPatch)
_QUERY = TypeAdapter(AssignmentQueryInput)
_DELEGATED = TypeAdapter(DelegatedRoleInput)
_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "work_item_id",
        "actor_id",
        "role",
        "delegated_from_assignment_id",
        "created_at",
        "updated_at",
        "created_by",
        "version",
        "ended_at",
        "ended_by",
        "end_reason",
    }
)


def assignment_query(query: AssignmentQueryInput | None) -> AssignmentQuery:
    data = validate(_QUERY, {} if query is None else query)
    return AssignmentQuery(
        work_item_id=data.get("work_item_id"),
        actor_id=data.get("actor_id"),
        actor_kind=ActorKind(data["actor_kind"]) if "actor_kind" in data else None,
        role=AssignmentRole(data["role"]) if "role" in data else None,
        state=AssignmentState(data.get("state", "active")),
        sort=SortField(data.get("sort", "created_at")),
        direction=SortDirection(data.get("direction", "desc")),
        limit=data.get("limit", 50),
        offset=data.get("offset", 0),
    )


def require_assignment(
    repo: WorkRepository, scope: UUID, assignment_id: UUID, *, visible: bool = False
) -> Assignment:
    value = repo.get_assignment(scope, assignment_id)
    if value is None or (
        visible and not _visible_assignment(repo, scope, assignment_id)
    ):
        raise WorkManagerError(
            ErrorCode.ASSIGNMENT_NOT_FOUND,
            "Assignment was not found in this workspace",
            {"assignment_id": str(assignment_id)},
        )
    return value


def _visible_assignment(repo: WorkRepository, scope: UUID, identifier: UUID) -> bool:
    return repo.allows_history or DiscoveryView(
        repo, scope, DiscoveryVisibility.AVAILABLE
    ).visible(ResourceRef(ResourceKind.ASSIGNMENT, identifier))


def participants(
    repo: ActorStore, scope: UUID, assignments: list[Assignment]
) -> tuple[AssignmentParticipant, ...]:
    actors = repo.actors_by_id(
        scope, tuple(dict.fromkeys(value.actor_id for value in assignments))
    )
    if any(value.actor_id not in actors for value in assignments):
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_ERROR, "An assignment references an unavailable actor"
        )
    return tuple(
        AssignmentParticipant(value, actors[value.actor_id]) for value in assignments
    )


def require_assignable(
    repo: HierarchyLifecycleStore, scope: UUID, work_item_id: UUID
) -> None:
    item = require_work_item(repo, scope, work_item_id)
    require_active(repo, ResourceKind.WORK_ITEM, item)
    if category(repo, item).terminal:
        raise WorkManagerError(
            ErrorCode.TERMINAL_ASSIGNMENT_MUTATION,
            "Reopen terminal work before assigning responsibility",
        )


def require_open_assignment(value: Assignment) -> None:
    if not value.active:
        raise WorkManagerError(
            ErrorCode.ASSIGNMENT_ALREADY_ENDED,
            "The assignment period has already ended",
        )


def record_assignment(
    repo: ActivityStore,
    before: Assignment | None,
    after: Assignment,
    operation_actor: UUID,
    event: ActivityType,
    context: CallerContext,
    *,
    ended: Assignment | None = None,
) -> None:
    old = assignment_document(before) if before is not None else {}
    new = assignment_document(after)
    changes: JsonObject = {"responsibility": {"before": old or None, "after": new}}
    if ended is not None:
        changes["ended_assignment"] = {
            "before": old,
            "after": assignment_document(ended),
        }
    owner_event = event in {
        ActivityType.WORK_ITEM_OWNER_CHANGED,
        ActivityType.WORK_ITEM_OWNER_CLEARED,
    }
    target = (
        ResourceRef(ResourceKind.WORK_ITEM, after.work_item_id)
        if owner_event
        else ResourceRef(ResourceKind.ASSIGNMENT, after.id)
    )
    record_activity(
        repo,
        after.workspace_id,
        operation_actor,
        target,
        event,
        old,
        new,
        context,
        include_unchanged=("actor_id", "work_item_id", "role"),
        extra_changes=changes,
        occurred_at=after.updated_at,
    )


def ensure_vacant(
    repo: AssignmentStore,
    scope: UUID,
    work_item: UUID,
    assignee: UUID,
    role: AssignmentRole,
) -> None:
    if role is AssignmentRole.OWNER:
        existing = repo.active_assignment(scope, work_item, role, None)
        if existing is not None:
            raise WorkManagerError(
                ErrorCode.OWNER_ALREADY_EXISTS,
                "Work item already has an active owner",
                {"assignment_id": str(existing.id)},
            )
    else:
        existing = repo.active_assignment(scope, work_item, role, assignee)
        if existing is not None:
            raise WorkManagerError(
                ErrorCode.ASSIGNMENT_ALREADY_EXISTS,
                "Actor already holds this active responsibility",
                {"assignment_id": str(existing.id)},
            )


def _insert_assignment(
    repo: AssignmentStore,
    scope: UUID,
    work_item: UUID,
    assigned_actor: UUID,
    role: AssignmentRole,
    operator: UUID,
    now: datetime,
    metadata: JsonObject,
    *,
    delegated_from: UUID | None = None,
) -> Assignment:
    value = Assignment(
        id=new_id(),
        workspace_id=scope,
        work_item_id=work_item,
        actor_id=assigned_actor,
        role=role,
        created_by=operator,
        created_at=now,
        updated_at=now,
        metadata=metadata,
        delegated_from_assignment_id=delegated_from,
    )
    repo.add_assignment(value)
    return value


def create_assignment_record(
    repo: WorkRepository,
    scope: UUID,
    data: CreateAssignment,
    operator: UUID,
    context: CallerContext,
) -> Assignment:
    item, actor_id, role = (
        data["work_item_id"],
        data["actor_id"],
        AssignmentRole(data["role"]),
    )
    require_assignable(repo, scope, item)
    require_participant(repo, scope, actor_id, active=True)
    ensure_vacant(repo, scope, item, actor_id, role)
    value = _insert_assignment(
        repo, scope, item, actor_id, role, operator, utc_now(), data.get("metadata", {})
    )
    event = (
        ActivityType.WORK_ITEM_OWNER_CHANGED
        if role is AssignmentRole.OWNER
        else ActivityType.ASSIGNMENT_CREATED
    )
    record_assignment(
        repo, None, value, operator, event, context_reason(context, data.get("reason"))
    )
    return value


def assignment_fingerprint_fields(data: CreateAssignment) -> JsonObject:
    return {
        "work_item_id": str(data["work_item_id"]),
        "actor_id": str(data["actor_id"]),
        "role": data["role"],
        "metadata": data.get("metadata", {}),
        "reason": data.get("reason"),
    }


def _end_record(
    repo: AssignmentStore,
    current: Assignment,
    operator: UUID,
    context: CallerContext,
    now: datetime,
) -> Assignment:
    ended = replace(
        current,
        ended_at=now,
        ended_by=operator,
        end_reason=context.get("reason"),
        updated_at=now,
        version=current.version + 1,
    )
    if not repo.save_assignment(ended, current.version):
        raise write_conflict(current.version)
    return ended


def end_assignment_record(
    repo: WorkRepository,
    current: Assignment,
    operator: UUID,
    context: CallerContext,
) -> Assignment:
    if not current.active:
        return current
    ended = _end_record(repo, current, operator, context, utc_now())
    event = (
        ActivityType.WORK_ITEM_OWNER_CLEARED
        if current.role is AssignmentRole.OWNER
        else ActivityType.ASSIGNMENT_ENDED
    )
    record_assignment(repo, current, ended, operator, event, context)
    return ended


def reassign_record(
    repo: WorkRepository,
    current: Assignment,
    new_actor_id: UUID,
    operator: UUID,
    context: CallerContext,
    *,
    copy_metadata: bool = False,
) -> ReassignmentResult:
    require_open_assignment(current)
    scope, item, role = current.workspace_id, current.work_item_id, current.role
    require_assignable(repo, scope, item)
    require_participant(repo, scope, new_actor_id, active=True)
    if new_actor_id == current.actor_id:
        return ReassignmentResult(current, current)
    if role is not AssignmentRole.OWNER:
        ensure_vacant(repo, scope, item, new_actor_id, role)
    now = utc_now()
    ended = _end_record(repo, current, operator, context, now)
    value = _insert_assignment(
        repo,
        scope,
        item,
        new_actor_id,
        role,
        operator,
        now,
        current.metadata if copy_metadata else {},
    )
    event = (
        ActivityType.WORK_ITEM_OWNER_CHANGED
        if role is AssignmentRole.OWNER
        else ActivityType.ASSIGNMENT_REASSIGNED
    )
    record_assignment(repo, current, value, operator, event, context, ended=ended)
    return ReassignmentResult(ended, value)


def reassignment_fingerprint(
    assignment_id: UUID,
    actor_id: UUID,
    expected_version: int,
    reason: str | None,
    copy_metadata: bool,
) -> str:
    return creation_fingerprint(
        {
            "assignment_id": str(assignment_id),
            "new_actor_id": str(actor_id),
            "expected_version": expected_version,
            "reason": reason,
            "copy_metadata": copy_metadata,
        }
    )


def saved_reassignment(
    repo: WorkRepository, scope: UUID, key: CreationKey | None, fingerprint: str
) -> ReassignmentResult | None:
    saved = previous_creation_record(repo, key, fingerprint)
    if saved is None:
        return None
    (original_id,) = saved.resource_ids
    return ReassignmentResult(
        require_assignment(repo, scope, original_id),
        require_assignment(repo, scope, saved.resource_id),
    )


def owner_precondition(
    repo: AssignmentStore,
    scope: UUID,
    item_id: UUID,
    expected_id: UUID | None,
    expected_version: int | None,
) -> Assignment | None:
    if (expected_id is None) != (expected_version is None):
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "An expected owner requires both assignment ID and version",
        )
    current = repo.active_assignment(scope, item_id, AssignmentRole.OWNER, None)
    actual = (current.id, current.version) if current else (None, None)
    if actual != (expected_id, expected_version):
        raise WorkManagerError(
            ErrorCode.OWNERSHIP_CONFLICT,
            "The active ownership assignment changed",
            {
                "expected_assignment_id": str(expected_id) if expected_id else None,
                "expected_version": expected_version,
                "actual_assignment_id": str(current.id) if current else None,
                "actual_version": current.version if current else None,
            },
        )
    return current


def set_owner_record(
    repo: WorkRepository,
    scope: UUID,
    item_id: UUID,
    actor_id: UUID,
    expected_id: UUID | None,
    expected_version: int | None,
    operator: UUID,
    context: CallerContext,
) -> Assignment:
    require_work_item(repo, scope, item_id)
    current = owner_precondition(repo, scope, item_id, expected_id, expected_version)
    if current is not None:
        return reassign_record(
            repo, current, actor_id, operator, context
        ).new_assignment
    return create_assignment_record(
        repo,
        scope,
        {
            "work_item_id": item_id,
            "actor_id": actor_id,
            "role": "owner",
        },
        operator,
        context,
    )


def _delegation_source(
    repo: WorkRepository,
    scope: UUID,
    work_item_id: UUID,
    actor_id: UUID,
    source_id: UUID | None,
) -> Assignment:
    if source_id is not None:
        source = require_assignment(repo, scope, source_id)
    else:
        source = repo.active_assignment(
            scope, work_item_id, AssignmentRole.OWNER, actor_id
        )
        if source is None:
            source = repo.active_assignment(
                scope, work_item_id, AssignmentRole.ASSIGNEE, actor_id
            )
    if (
        source is None
        or not source.active
        or source.work_item_id != work_item_id
        or source.actor_id != actor_id
        or source.role not in {AssignmentRole.OWNER, AssignmentRole.ASSIGNEE}
    ):
        raise WorkManagerError(
            ErrorCode.DELEGATION_SOURCE_REQUIRED,
            "Delegation requires an active owner or assignee assignment",
        )
    return source


@dataclass(slots=True)
class AssignmentOperations:
    _storage: Storage

    def create_assignment(
        self,
        command: CreateAssignment,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> Assignment:
        data, ctx = validate(_CREATE, command), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            scope = resolve_creation_workspace(repo, data.get("workspace_id"), ctx)
            workspace = require_workspace(repo, scope)
            operator = resolve_caller(repo, scope, ctx)
            key = creation_key(
                "assignment.create", str(scope), str(operator), idempotency_key
            )
            fingerprint = creation_fingerprint(assignment_fingerprint_fields(data))
            previous = previous_creation(repo, key, fingerprint)
            if previous is not None:
                return require_assignment(repo, scope, previous)
            require_writable_workspace(workspace)
            value = create_assignment_record(repo, scope, data, operator, ctx)
            if key is not None:
                repo.add_creation(key, CreationResult(fingerprint, value.id))
            return value

    def assign_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        actor_id: UUID,
        context: CallerContext | None = None,
        *,
        metadata: JsonObject | None = None,
        reason: str | None = None,
        idempotency_key: str | None = None,
    ) -> Assignment:
        data: CreateAssignment = {
            "workspace_id": workspace_id,
            "work_item_id": work_item_id,
            "actor_id": actor_id,
            "role": "assignee",
        }
        if metadata is not None:
            data["metadata"] = metadata
        if reason is not None:
            data["reason"] = reason
        return self.create_assignment(data, context, idempotency_key=idempotency_key)

    def get_assignment(self, workspace_id: UUID, assignment_id: UUID) -> Assignment:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, assignment_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_assignment(repo, scope, identifier, visible=True)

    def list_assignments(
        self, workspace_id: UUID, query: AssignmentQueryInput | None = None
    ) -> Page[Assignment]:
        return self._list_assignments(workspace_id, assignment_query(query))

    def list_active_assignments(
        self, workspace_id: UUID, query: AssignmentQueryInput | None = None
    ) -> Page[Assignment]:
        return self._list_assignments(
            workspace_id, replace(assignment_query(query), state=AssignmentState.ACTIVE)
        )

    def list_ended_assignments(
        self, workspace_id: UUID, query: AssignmentQueryInput | None = None
    ) -> Page[Assignment]:
        return self._list_assignments(
            workspace_id, replace(assignment_query(query), state=AssignmentState.ENDED)
        )

    def list_assignment_history(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: AssignmentQueryInput | None = None,
    ) -> Page[Assignment]:
        identifier = validate(_ID, work_item_id)
        page = assignment_query(query)
        if page.work_item_id not in {None, identifier}:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Assignment query refers to another work item",
            )
        return self._list_assignments(
            workspace_id,
            replace(page, state=AssignmentState.ANY, work_item_id=identifier),
        )

    def _list_assignments(
        self, workspace_id: UUID, page: AssignmentQuery
    ) -> Page[Assignment]:
        scope = validate(_ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            if page.work_item_id is not None:
                require_work_item(repo, scope, page.work_item_id)
            if page.actor_id is not None:
                require_participant(repo, scope, page.actor_id, visible=True)
            return repo.list_assignments(
                scope, replace(page, available_only=not repo.allows_history)
            )

    def update_assignment(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        patch: AssignmentPatch,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Assignment:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, assignment_id)
        data, version = (
            validate(_PATCH, patch, immutable=_IMMUTABLE),
            validate(_VERSION, expected_version),
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            current = require_assignment(repo, scope, identifier)
            check_version(version, current.version)
            require_open_assignment(current)
            require_active(
                repo,
                ResourceKind.WORK_ITEM,
                require_work_item(repo, scope, current.work_item_id),
            )
            metadata = data.get("metadata", current.metadata)
            if canonical(metadata) == canonical(current.metadata):
                return current
            value = replace(
                current,
                metadata=metadata,
                version=current.version + 1,
                updated_at=utc_now(),
            )
            if not repo.save_assignment(value, current.version):
                raise write_conflict(current.version)
            record_assignment(
                repo, current, value, operator, ActivityType.ASSIGNMENT_UPDATED, ctx
            )
            return value

    def end_assignment(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Assignment:
        return self._end_assignment(
            workspace_id,
            assignment_id,
            expected_version,
            context,
            reason,
            assignee_only=False,
        )

    def unassign_work_item(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Assignment:
        return self._end_assignment(
            workspace_id,
            assignment_id,
            expected_version,
            context,
            reason,
            assignee_only=True,
        )

    def _end_assignment(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        *,
        assignee_only: bool,
    ) -> Assignment:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, assignment_id)
        version, ctx = (
            validate(_VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            current = require_assignment(repo, scope, identifier)
            if assignee_only and current.role is not AssignmentRole.ASSIGNEE:
                raise WorkManagerError(
                    ErrorCode.ASSIGNMENT_NOT_FOUND,
                    "An assignee assignment was not found",
                )
            check_version(version, current.version)
            return end_assignment_record(repo, current, operator, ctx)

    def get_work_owner(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> Assignment | None:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            value = repo.active_assignment(
                scope, identifier, AssignmentRole.OWNER, None
            )
            if value is not None and _visible_assignment(repo, scope, value.id):
                return value
            return None

    def set_work_owner(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        actor_id: UUID,
        context: CallerContext | None = None,
        *,
        expected_owner_assignment_id: UUID | None = None,
        expected_owner_assignment_version: int | None = None,
        reason: str | None = None,
    ) -> Assignment:
        scope, item, participant = (
            validate(_ID, workspace_id),
            validate(_ID, work_item_id),
            validate(_ID, actor_id),
        )
        expected_id = validate(_OPTIONAL_ID, expected_owner_assignment_id)
        expected_version = validate(
            _OPTIONAL_VERSION, expected_owner_assignment_version
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            return set_owner_record(
                repo,
                scope,
                item,
                participant,
                expected_id,
                expected_version,
                operator,
                ctx,
            )

    def clear_work_owner(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_owner_assignment_id: UUID | None,
        expected_owner_assignment_version: int | None,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> Assignment | None:
        scope, item = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected_id = validate(_OPTIONAL_ID, expected_owner_assignment_id)
        expected_version = validate(
            _OPTIONAL_VERSION, expected_owner_assignment_version
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            require_work_item(repo, scope, item)
            current = owner_precondition(
                repo, scope, item, expected_id, expected_version
            )
            return (
                end_assignment_record(repo, current, operator, ctx)
                if current is not None
                else None
            )

    def transfer_work_ownership(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        new_actor_id: UUID,
        expected_owner_assignment_id: UUID,
        expected_owner_assignment_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> ReassignmentResult:
        scope, item, participant = (
            validate(_ID, workspace_id),
            validate(_ID, work_item_id),
            validate(_ID, new_actor_id),
        )
        expected = validate(_ID, expected_owner_assignment_id)
        version = validate(_VERSION, expected_owner_assignment_version)
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            require_work_item(repo, scope, item)
            current = owner_precondition(repo, scope, item, expected, version)
            if current is None:
                raise WorkManagerError(
                    ErrorCode.OWNERSHIP_CONFLICT, "There is no active owner to transfer"
                )
            return reassign_record(repo, current, participant, operator, ctx)

    def list_work_assignees(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: AssignmentQueryInput | None = None,
    ) -> Page[AssignmentParticipant]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = assignment_query(query)
        if page.work_item_id not in {None, identifier} or page.role not in {
            None,
            AssignmentRole.ASSIGNEE,
        }:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Query is incompatible with listing the work's assignees",
            )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            matches = repo.list_assignments(
                scope,
                replace(
                    page,
                    work_item_id=identifier,
                    role=AssignmentRole.ASSIGNEE,
                    available_only=not repo.allows_history,
                ),
            )
            return Page(
                list(participants(repo, scope, matches.items)),
                matches.total,
                matches.limit,
                matches.offset,
            )

    def is_actor_assigned(
        self, workspace_id: UUID, work_item_id: UUID, actor_id: UUID
    ) -> bool:
        scope, item, assigned = (
            validate(_ID, workspace_id),
            validate(_ID, work_item_id),
            validate(_ID, actor_id),
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, item)
            require_participant(repo, scope, assigned)
            return (
                repo.active_assignment(scope, item, AssignmentRole.ASSIGNEE, assigned)
                is not None
            )

    def reassign_work_responsibility(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        new_actor_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
        copy_metadata: bool = False,
        idempotency_key: str | None = None,
    ) -> ReassignmentResult:
        scope, identifier, assigned = (
            validate(_ID, workspace_id),
            validate(_ID, assignment_id),
            validate(_ID, new_actor_id),
        )
        version, copy = (
            validate(_VERSION, expected_version),
            validate(_BOOL, copy_metadata),
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            operator = resolve_caller(repo, scope, ctx)
            key = creation_key(
                "assignment.reassign", str(scope), str(operator), idempotency_key
            )
            fingerprint = reassignment_fingerprint(
                identifier, assigned, version, ctx.get("reason"), copy
            )
            saved = saved_reassignment(repo, scope, key, fingerprint)
            if saved is not None:
                return saved
            require_writable_workspace(workspace)
            current = require_assignment(repo, scope, identifier)
            check_version(version, current.version)
            result = reassign_record(
                repo, current, assigned, operator, ctx, copy_metadata=copy
            )
            if key is not None:
                repo.add_creation(
                    key,
                    CreationResult(
                        fingerprint, result.new_assignment.id, (identifier,)
                    ),
                )
            return result

    def get_reassignment_receipt(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        new_actor_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        idempotency_key: str,
        reason: str | None = None,
        copy_metadata: bool = False,
    ) -> ReassignmentResult | None:
        scope, identifier, assigned = (
            validate(_ID, workspace_id),
            validate(_ID, assignment_id),
            validate(_ID, new_actor_id),
        )
        version, copy = (
            validate(_VERSION, expected_version),
            validate(_BOOL, copy_metadata),
        )
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            operator = resolve_caller(repo, scope, ctx)
            key = creation_key(
                "assignment.reassign", str(scope), str(operator), idempotency_key
            )
            return saved_reassignment(
                repo,
                scope,
                key,
                reassignment_fingerprint(
                    identifier, assigned, version, ctx.get("reason"), copy
                ),
            )

    def delegate_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        delegating_actor_id: UUID,
        delegate_actor_id: UUID,
        role: DelegatedRoleInput,
        expected_source_assignment_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
        source_assignment_id: UUID | None = None,
    ) -> Assignment:
        scope, item = validate(_ID, workspace_id), validate(_ID, work_item_id)
        delegator, delegate = (
            validate(_ID, delegating_actor_id),
            validate(_ID, delegate_actor_id),
        )
        chosen = AssignmentRole(validate(_DELEGATED, role))
        origin = validate(_OPTIONAL_ID, source_assignment_id)
        version = validate(_VERSION, expected_source_assignment_version)
        ctx = context_reason(caller_context(context), reason)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            require_assignable(repo, scope, item)
            if delegator == delegate:
                raise WorkManagerError(
                    ErrorCode.INVALID_DELEGATION,
                    "Delegation requires a different actor",
                )
            require_participant(repo, scope, delegator, active=True)
            require_participant(repo, scope, delegate, active=True)
            source = _delegation_source(repo, scope, item, delegator, origin)
            check_version(version, source.version)
            ensure_vacant(repo, scope, item, delegate, chosen)
            value = _insert_assignment(
                repo,
                scope,
                item,
                delegate,
                chosen,
                operator,
                utc_now(),
                {},
                delegated_from=source.id,
            )
            record_assignment(
                repo, None, value, operator, ActivityType.ASSIGNMENT_DELEGATED, ctx
            )
            return value
