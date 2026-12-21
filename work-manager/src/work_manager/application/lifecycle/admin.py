from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import (
    canonical,
    check_version,
    record_activity,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    write_conflict,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.lifecycle.validation import (
    CreateStatusDefinition,
    CreateStatusTransition,
    LifecycleDefaultsPatch,
    StatusDefinitionPatch,
    StatusTransitionPatch,
    StatusTransitionQuery,
    TransitionModeInput,
)
from work_manager.application.ports import (
    LifecycleMutationStore,
    LifecycleStore,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import Page, PageQuery
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Version,
    validate,
)
from work_manager.core.documents import (
    lifecycle_defaults_document,
    status_document,
    transition_document,
    workspace_document,
)
from work_manager.core.lifecycle import (
    LifecycleConfiguration,
    StatusTransition,
    TransitionMode,
)
from work_manager.core.shared import (
    ActivityType,
    JsonValue,
    ResourceKind,
    ResourceRef,
    Workspace,
    new_id,
    utc_now,
)
from work_manager.core.work import StatusCategory, StatusDefinition

_ID = TypeAdapter(Identifier)
_FLAG = TypeAdapter(bool)
_VERSION = TypeAdapter(Version)
_CONTEXT = TypeAdapter(CallerContext)
_STATUS_CREATE = TypeAdapter(CreateStatusDefinition)
_STATUS_PATCH = TypeAdapter(StatusDefinitionPatch)
_RULE_CREATE = TypeAdapter(CreateStatusTransition)
_RULE_PATCH = TypeAdapter(StatusTransitionPatch)
_RULE_QUERY = TypeAdapter(StatusTransitionQuery)
_MODE = TypeAdapter(TransitionModeInput)
_DEFAULTS = TypeAdapter(LifecycleDefaultsPatch)

_STATUS_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "key",
        "category",
        "active",
        "version",
        "created_at",
        "updated_at",
    }
)
_RULE_IMMUTABLE = frozenset(
    {
        "id",
        "workspace_id",
        "from_status_id",
        "to_status_id",
        "version",
        "created_at",
        "updated_at",
        "removed_at",
    }
)


def require_status(
    repo: LifecycleStore, scope: UUID, status_id: UUID
) -> StatusDefinition:
    result = repo.get_status(scope, status_id)
    if result is None:
        raise WorkManagerError(
            ErrorCode.STATUS_NOT_FOUND,
            "Status was not found in this workspace",
            {"status_id": str(status_id)},
        )
    return result


def require_lifecycle_config(
    repo: LifecycleStore, scope: UUID
) -> LifecycleConfiguration:
    config = repo.get_lifecycle_config(scope)
    if config is None:
        raise WorkManagerError(
            ErrorCode.PERSISTENCE_ERROR,
            "Workspace lifecycle configuration is unavailable",
        )
    return config


def _require_transition(
    repo: LifecycleStore, scope: UUID, rule_id: UUID
) -> StatusTransition:
    result = repo.get_transition(scope, rule_id)
    if result is None:
        raise WorkManagerError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Status transition was not found in this workspace",
            {"transition_id": str(rule_id)},
        )
    return result


def _validate_active_rule(repo: LifecycleStore, rule: StatusTransition) -> None:
    for status_id in (rule.from_status_id, rule.to_status_id):
        if not require_status(repo, rule.workspace_id, status_id).active:
            raise WorkManagerError(
                ErrorCode.STATUS_INACTIVE,
                "A new active rule requires active endpoints",
                {"status_id": str(status_id)},
            )
    if any(
        existing.id != rule.id
        for existing in repo.active_transitions(
            rule.workspace_id, rule.from_status_id, rule.to_status_id
        )
    ):
        raise WorkManagerError(
            ErrorCode.TRANSITION_ALREADY_EXISTS,
            "An active transition between these statuses already exists",
        )


def _save_status(
    repo: LifecycleMutationStore,
    current: StatusDefinition,
    proposed: StatusDefinition,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
) -> StatusDefinition:
    before = status_document(current)
    if canonical(before) == canonical(status_document(proposed)):
        return current
    result = replace(proposed, updated_at=utc_now(), version=current.version + 1)
    if not repo.save_status(result, current.version):
        raise write_conflict(current.version)
    record_activity(
        repo,
        result.workspace_id,
        actor,
        ResourceRef(ResourceKind.STATUS_DEFINITION, result.id),
        event,
        before,
        status_document(result),
        ctx,
    )
    return result


def _save_transition(
    repo: LifecycleMutationStore,
    current: StatusTransition,
    proposed: StatusTransition,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
) -> StatusTransition:
    if current == proposed:
        return current
    result = replace(proposed, updated_at=utc_now(), version=current.version + 1)
    if not repo.save_transition(result, current.version):
        raise write_conflict(current.version)
    record_activity(
        repo,
        result.workspace_id,
        actor,
        ResourceRef(ResourceKind.STATUS_TRANSITION, result.id),
        event,
        transition_document(current),
        transition_document(result),
        ctx,
    )
    return result


def _save_config(
    repo: WorkRepository,
    workspace: Workspace,
    current: LifecycleConfiguration,
    proposed: LifecycleConfiguration,
    actor: UUID,
    event: ActivityType,
    ctx: CallerContext,
) -> LifecycleConfiguration:
    if current == proposed:
        return current
    updated = replace(workspace, updated_at=utc_now(), version=workspace.version + 1)
    result = replace(proposed, version=updated.version)
    if not repo.save_workspace(updated, workspace.version):
        raise write_conflict(workspace.version)
    repo.save_lifecycle_config(result)
    before = workspace_document(workspace)
    before["transition_mode"] = current.mode.value
    before["lifecycle_defaults"] = lifecycle_defaults_document(current.defaults)
    after = workspace_document(updated)
    after["transition_mode"] = result.mode.value
    after["lifecycle_defaults"] = lifecycle_defaults_document(result.defaults)
    record_activity(
        repo,
        workspace.id,
        actor,
        ResourceRef(ResourceKind.WORKSPACE, workspace.id),
        event,
        before,
        after,
        ctx,
    )
    return result


@dataclass(slots=True)
class LifecycleAdministration:
    _storage: Storage

    def create_status_definition(
        self,
        workspace_id: UUID,
        command: CreateStatusDefinition,
        context: CallerContext | None = None,
    ) -> StatusDefinition:
        scope = validate(_ID, workspace_id)
        data = validate(_STATUS_CREATE, command)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            if repo.status_by_key(scope, data["key"]) is not None:
                raise WorkManagerError(
                    ErrorCode.STATUS_KEY_CONFLICT,
                    "Status key already exists in this workspace",
                    {"key": data["key"]},
                )
            now = utc_now()
            result = StatusDefinition(
                id=new_id(),
                workspace_id=scope,
                key=data["key"],
                name=data["name"],
                category=StatusCategory(data["category"]),
                description=data.get("description", ""),
                position=data.get("position", 0),
                color=data.get("color"),
                metadata=data.get("metadata", {}),
                created_at=now,
                updated_at=now,
            )
            repo.add_status(result)
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.STATUS_DEFINITION, result.id),
                ActivityType.STATUS_CREATED,
                {},
                status_document(result),
                ctx,
            )
            return result

    def get_status_definition(
        self,
        workspace_id: UUID,
        status_id: UUID,
    ) -> StatusDefinition:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, status_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_status(repo, scope, identifier)

    def list_status_definitions(
        self,
        workspace_id: UUID,
        *,
        include_inactive: bool = True,
    ) -> list[StatusDefinition]:
        scope = validate(_ID, workspace_id)
        include_inactive = validate(_FLAG, include_inactive)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return [
                status
                for status in repo.list_statuses(scope)
                if include_inactive or status.active
            ]

    def update_status_definition(
        self,
        workspace_id: UUID,
        status_id: UUID,
        patch: StatusDefinitionPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> StatusDefinition:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, status_id)
        expected = validate(_VERSION, expected_version)
        data = validate(_STATUS_PATCH, patch, immutable=_STATUS_IMMUTABLE)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_status(repo, scope, identifier)
            check_version(expected, current.version)
            proposed = replace(
                current,
                name=data.get("name", current.name),
                description=data.get("description", current.description),
                position=data.get("position", current.position),
                color=data.get("color", current.color),
                metadata=data.get("metadata", current.metadata),
            )
            return _save_status(
                repo, current, proposed, actor, ActivityType.STATUS_UPDATED, ctx
            )

    def deactivate_status_definition(
        self,
        workspace_id: UUID,
        status_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> StatusDefinition:
        return self._set_status_active(
            workspace_id, status_id, expected_version, context, active=False
        )

    def reactivate_status_definition(
        self,
        workspace_id: UUID,
        status_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> StatusDefinition:
        return self._set_status_active(
            workspace_id, status_id, expected_version, context, active=True
        )

    def _set_status_active(
        self,
        workspace_id: UUID,
        status_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        *,
        active: bool,
    ) -> StatusDefinition:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, status_id)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = require_status(repo, scope, identifier)
            check_version(expected, current.version)
            if not active:
                defaults = require_lifecycle_config(repo, scope).defaults
                fields = [
                    name
                    for name, value in lifecycle_defaults_document(defaults).items()
                    if value == str(identifier)
                ]
                if fields:
                    raise WorkManagerError(
                        ErrorCode.STATUS_REQUIRED_BY_DEFAULT,
                        "Replace the status in lifecycle defaults before retiring it",
                        {
                            "status_id": str(identifier),
                            "defaults": list[JsonValue](fields),
                        },
                    )
            event = (
                ActivityType.STATUS_REACTIVATED
                if active
                else ActivityType.STATUS_DEACTIVATED
            )
            return _save_status(
                repo, current, replace(current, active=active), actor, event, ctx
            )

    def create_status_transition(
        self,
        workspace_id: UUID,
        command: CreateStatusTransition,
        context: CallerContext | None = None,
    ) -> StatusTransition:
        scope = validate(_ID, workspace_id)
        data = validate(_RULE_CREATE, command)
        ctx = validate(_CONTEXT, {} if context is None else context)
        source, target = data["from_status_id"], data["to_status_id"]
        if source == target:
            raise WorkManagerError(
                ErrorCode.INVALID_STATUS_TRANSITION, "Transition endpoints must differ"
            )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            require_status(repo, scope, source)
            require_status(repo, scope, target)
            now = utc_now()
            result = StatusTransition(
                id=new_id(),
                workspace_id=scope,
                from_status_id=source,
                to_status_id=target,
                name=data.get("name"),
                description=data.get("description", ""),
                active=data.get("active", True),
                reason_required=data.get("reason_required", False),
                created_at=now,
                updated_at=now,
            )
            if result.active:
                _validate_active_rule(repo, result)
            repo.add_transition(result)
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.STATUS_TRANSITION, result.id),
                ActivityType.TRANSITION_CREATED,
                {},
                transition_document(result),
                ctx,
            )
            return result

    def get_status_transition(
        self, workspace_id: UUID, transition_id: UUID
    ) -> StatusTransition:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, transition_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return _require_transition(repo, scope, identifier)

    def list_status_transitions(
        self,
        workspace_id: UUID,
        query: StatusTransitionQuery | None = None,
    ) -> Page[StatusTransition]:
        scope = validate(_ID, workspace_id)
        data = validate(_RULE_QUERY, {} if query is None else query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            source, target = data.get("from_status_id"), data.get("to_status_id")
            for status_id in (source, target):
                if status_id is not None:
                    require_status(repo, scope, status_id)
            return repo.list_transitions(
                scope,
                PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0)),
                source,
                target,
                include_inactive=data.get("include_inactive", True),
                include_removed=data.get("include_removed", False),
            )

    def update_status_transition(
        self,
        workspace_id: UUID,
        transition_id: UUID,
        patch: StatusTransitionPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> StatusTransition:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, transition_id)
        data = validate(_RULE_PATCH, patch, immutable=_RULE_IMMUTABLE)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = _require_transition(repo, scope, identifier)
            check_version(expected, current.version)
            if current.removed_at is not None:
                raise WorkManagerError(
                    ErrorCode.INVALID_STATUS_TRANSITION,
                    "Removed transition rules are historical",
                )
            proposed = replace(
                current,
                name=data.get("name", current.name),
                description=data.get("description", current.description),
                active=data.get("active", current.active),
                reason_required=data.get("reason_required", current.reason_required),
            )
            if proposed.active and not current.active:
                _validate_active_rule(repo, proposed)
            return _save_transition(
                repo, current, proposed, actor, ActivityType.TRANSITION_UPDATED, ctx
            )

    def remove_status_transition(
        self,
        workspace_id: UUID,
        transition_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> StatusTransition:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, transition_id)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            current = _require_transition(repo, scope, identifier)
            check_version(expected, current.version)
            proposed = replace(
                current, active=False, removed_at=current.removed_at or utc_now()
            )
            return _save_transition(
                repo, current, proposed, actor, ActivityType.TRANSITION_REMOVED, ctx
            )

    def get_workspace_lifecycle(self, workspace_id: UUID) -> LifecycleConfiguration:
        scope = validate(_ID, workspace_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return require_lifecycle_config(repo, scope)

    def set_workspace_transition_mode(
        self,
        workspace_id: UUID,
        mode: TransitionModeInput,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> LifecycleConfiguration:
        scope = validate(_ID, workspace_id)
        chosen = TransitionMode(validate(_MODE, mode))
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            require_writable_workspace(workspace)
            actor = resolve_caller(repo, scope, ctx)
            check_version(expected, workspace.version)
            current = require_lifecycle_config(repo, scope)
            return _save_config(
                repo,
                workspace,
                current,
                replace(current, mode=chosen),
                actor,
                ActivityType.WORKSPACE_TRANSITION_MODE_CHANGED,
                ctx,
            )

    def set_workspace_lifecycle_defaults(
        self,
        workspace_id: UUID,
        patch: LifecycleDefaultsPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> LifecycleConfiguration:
        scope = validate(_ID, workspace_id)
        data = validate(_DEFAULTS, patch)
        expected = validate(_VERSION, expected_version)
        ctx = validate(_CONTEXT, {} if context is None else context)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            require_writable_workspace(workspace)
            actor = resolve_caller(repo, scope, ctx)
            check_version(expected, workspace.version)
            current = require_lifecycle_config(repo, scope)
            defaults = replace(current.defaults, **data)
            active = (StatusCategory.ACTIVE,)
            mappings = (
                (
                    "initial_status_id",
                    defaults.initial_status_id,
                    (StatusCategory.PENDING,),
                ),
                ("start_status_id", defaults.start_status_id, active),
                ("pause_status_id", defaults.pause_status_id, active),
                ("resume_status_id", defaults.resume_status_id, active),
                (
                    "completion_status_id",
                    defaults.completion_status_id,
                    (StatusCategory.COMPLETED,),
                ),
                (
                    "cancellation_status_id",
                    defaults.cancellation_status_id,
                    (StatusCategory.CANCELLED,),
                ),
                (
                    "reopen_status_id",
                    defaults.reopen_status_id,
                    (StatusCategory.PENDING, StatusCategory.ACTIVE),
                ),
            )
            for field, identifier, categories in mappings:
                status = repo.get_status(scope, identifier)
                if (
                    status is None
                    or not status.active
                    or status.category not in categories
                ):
                    raise WorkManagerError(
                        ErrorCode.INVALID_LIFECYCLE_DEFAULT,
                        "Lifecycle default requires an eligible active status",
                        {"field": field, "status_id": str(identifier)},
                    )
            return _save_config(
                repo,
                workspace,
                current,
                replace(current, defaults=defaults),
                actor,
                ActivityType.WORKSPACE_LIFECYCLE_DEFAULTS_CHANGED,
                ctx,
            )
