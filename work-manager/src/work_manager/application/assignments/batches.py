from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.operations import (
    assignment_fingerprint_fields,
    create_assignment_record,
    end_assignment_record,
    reassign_record,
    require_assignment,
    set_owner_record,
)
from work_manager.application.assignments.validation import (
    AssignWorkEntry,
    CreateAssignment,
    EndAssignmentEntry,
    ReassignWorkEntry,
    SetOwnerEntry,
)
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
from work_manager.application.intake.mutations import context_reason
from work_manager.application.ports import CreationResult, Storage, WorkRepository
from work_manager.application.validation import CallerContext, Identifier, validate
from work_manager.core.accountability import Assignment, ReassignmentResult
from work_manager.core.shared import JsonValue

_ID = TypeAdapter(Identifier)
_CREATE = TypeAdapter(CreateAssignment)
_ASSIGN = TypeAdapter(AssignWorkEntry)
_END = TypeAdapter(EndAssignmentEntry)
_REASSIGN = TypeAdapter(ReassignWorkEntry)
_OWNER = TypeAdapter(SetOwnerEntry)
Entry = TypeVar("Entry")
Result = TypeVar("Result")


def _ends(
    repo: WorkRepository,
    scope: UUID,
    operator: UUID,
    command: EndAssignmentEntry,
    ctx: CallerContext,
) -> Assignment:
    current = require_assignment(repo, scope, command["assignment_id"])
    check_version(command["expected_version"], current.version)
    return end_assignment_record(
        repo, current, operator, context_reason(ctx, command.get("reason"))
    )


def _reassigns(
    repo: WorkRepository,
    scope: UUID,
    operator: UUID,
    command: ReassignWorkEntry,
    ctx: CallerContext,
) -> ReassignmentResult:
    current = require_assignment(repo, scope, command["assignment_id"])
    check_version(command["expected_version"], current.version)
    return reassign_record(
        repo,
        current,
        command["new_actor_id"],
        operator,
        context_reason(ctx, command.get("reason")),
        copy_metadata=command.get("copy_metadata", False),
    )


def _owners(
    repo: WorkRepository,
    scope: UUID,
    operator: UUID,
    command: SetOwnerEntry,
    ctx: CallerContext,
) -> Assignment:
    return set_owner_record(
        repo,
        scope,
        command["work_item_id"],
        command["actor_id"],
        command["expected_owner_assignment_id"],
        command.get("expected_owner_assignment_version"),
        operator,
        context_reason(ctx, command.get("reason")),
    )


@dataclass(slots=True)
class AssignmentBatches:
    _storage: Storage
    _max_batch_size: int

    def bulk_create_assignments(
        self,
        workspace_id: UUID,
        commands: list[CreateAssignment],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[Assignment]:
        return self._bulk_create(
            workspace_id, commands, context, idempotency_key, assignees_only=False
        )

    def bulk_assign_work(
        self,
        workspace_id: UUID,
        commands: list[AssignWorkEntry],
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> list[Assignment]:
        return self._bulk_create(
            workspace_id, commands, context, idempotency_key, assignees_only=True
        )

    def _bulk_create(
        self,
        workspace_id: UUID,
        commands: list[CreateAssignment] | list[AssignWorkEntry],
        context: CallerContext | None,
        idempotency_key: str | None,
        *,
        assignees_only: bool,
    ) -> list[Assignment]:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(_ID, workspace_id), caller_context(context)
        prepared: list[CreateAssignment] = []
        for index, command in enumerate(commands):
            with batch_command(index):
                if assignees_only:
                    value: CreateAssignment = {
                        **validate(_ASSIGN, command),
                        "role": "assignee",
                    }
                else:
                    value = validate(_CREATE, command)
                ensure_batch_scope(scope, value.get("workspace_id"))
                prepared.append(value)
        with self._storage.transaction(write=True) as repo:
            workspace = require_workspace(repo, scope)
            operator = resolve_caller(repo, scope, ctx)
            operation = (
                "assignment.bulk_assign" if assignees_only else "assignment.bulk_create"
            )
            key = creation_key(operation, str(scope), str(operator), idempotency_key)
            fingerprint = creation_fingerprint(
                {
                    "commands": list[JsonValue](
                        assignment_fingerprint_fields(command) for command in prepared
                    )
                }
            )
            existing = previous_creation_record(repo, key, fingerprint)
            if existing is not None:
                return [
                    require_assignment(repo, scope, identifier)
                    for identifier in existing.resource_ids
                ]
            require_writable_workspace(workspace)
            result: list[Assignment] = []
            for index, command in enumerate(prepared):
                with batch_command(index), repo.batch_entry():
                    result.append(
                        create_assignment_record(repo, scope, command, operator, ctx)
                    )
            if key is not None:
                repo.add_creation(
                    key,
                    CreationResult(
                        fingerprint, result[0].id, tuple(value.id for value in result)
                    ),
                )
            return result

    def bulk_end_assignments(
        self,
        workspace_id: UUID,
        commands: list[EndAssignmentEntry],
        context: CallerContext | None = None,
    ) -> list[Assignment]:
        return self._bulk_changes(
            workspace_id,
            commands,
            context,
            _END,
            lambda row: row["assignment_id"],
            _ends,
        )

    def bulk_reassign_work(
        self,
        workspace_id: UUID,
        commands: list[ReassignWorkEntry],
        context: CallerContext | None = None,
    ) -> list[ReassignmentResult]:
        return self._bulk_changes(
            workspace_id,
            commands,
            context,
            _REASSIGN,
            lambda row: row["assignment_id"],
            _reassigns,
        )

    def bulk_set_work_owners(
        self,
        workspace_id: UUID,
        commands: list[SetOwnerEntry],
        context: CallerContext | None = None,
    ) -> list[Assignment]:
        return self._bulk_changes(
            workspace_id,
            commands,
            context,
            _OWNER,
            lambda row: row["work_item_id"],
            _owners,
        )

    def _bulk_changes(
        self,
        workspace_id: UUID,
        commands: list[Entry],
        context: CallerContext | None,
        adapter: TypeAdapter[Entry],
        target: Callable[[Entry], UUID],
        mutate: Callable[[WorkRepository, UUID, UUID, Entry, CallerContext], Result],
    ) -> list[Result]:
        check_batch_size(commands, self._max_batch_size)
        scope, ctx = validate(_ID, workspace_id), caller_context(context)
        seen: set[UUID] = set()
        result: list[Result] = []
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            operator = resolve_caller(repo, scope, ctx)
            for index, command in enumerate(commands):
                with batch_command(index), repo.batch_entry():
                    entry = validate(adapter, command)
                    identifier = target(entry)
                    if identifier in seen:
                        raise WorkManagerError(
                            ErrorCode.VALIDATION_ERROR,
                            "A responsibility target may appear only once in a batch",
                        )
                    seen.add(identifier)
                    result.append(mutate(repo, scope, operator, entry, ctx))
        return result
