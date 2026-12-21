from collections import Counter
from dataclasses import dataclass
from uuid import UUID, uuid5

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.common import (
    creation_fingerprint,
    creation_key,
    previous_creation,
    require_workspace,
    resolve_caller,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.portability.codec import parse_package, resource_groups
from work_manager.application.portability.definition_import import (
    compatible_resources,
    independent_resources,
)
from work_manager.application.portability.references import row_identity
from work_manager.application.portability.validation import (
    ImportConfiguration,
    ImportPlan,
    ImportResult,
    build_import_plan,
    validate_import_configuration,
)
from work_manager.application.ports import (
    CreationResult,
    PortabilityStore,
    Storage,
)
from work_manager.application.validation import CallerContext, validate
from work_manager.application.visibility import ID
from work_manager.core.events import DomainEvent, DomainEventType, EventPayload
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import (
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)

_RECEIPT = TypeAdapter(ImportResult)


def _receipt(repo: PortabilityStore, scope: UUID, operation: UUID) -> ImportResult:
    saved = repo.import_receipt(scope, operation)
    if saved is None:
        raise WorkManagerError(
            ErrorCode.RESOURCE_NOT_FOUND, "Import result is unavailable"
        )
    return _RECEIPT.validate_python(saved)


@dataclass(slots=True)
class PortabilityImportOperations:
    _storage: Storage

    def execute_import(
        self,
        plan: ImportPlan,
        *,
        context: CallerContext | None = None,
        idempotency_key: str | None = None,
    ) -> ImportResult:
        return self.apply_import(
            plan.package,
            plan.configuration,
            plan.id,
            plan.target_workspace_id,
            plan.target_generation,
            context=context,
            idempotency_key=idempotency_key,
        )

    def apply_import(
        self,
        package: schema.PortabilityPackage,
        configuration: ImportConfiguration,
        plan_id: UUID,
        target_workspace_id: UUID,
        target_generation: int | None,
        *,
        context: CallerContext | None = None,
        idempotency_key: str | None = None,
    ) -> ImportResult:
        """Revalidate an import prepared at the expected target generation."""
        package = parse_package(package)
        config = validate_import_configuration(configuration)
        identifier = validate(ID, plan_id)
        target_workspace = validate(ID, target_workspace_id)
        source = UUID(package["manifest"]["scope"]["workspace_id"])
        digest = package["manifest"]["integrity"]["digest"]
        ctx = caller_context(context)
        request = creation_fingerprint(
            {
                "package_id": package["package_id"],
                "package_digest": digest,
                "configuration": structured_document(config),
            }
        )
        key = creation_key(
            "portability.import",
            str(config["target_workspace_id"] or source),
            str(ctx.get("actor_id", "installation")),
            idempotency_key,
        )
        try:
            with self._storage.transaction(write=True) as repo:
                if (
                    key is not None
                    and (previous := previous_creation(repo, key, request)) is not None
                ):
                    prior_scope = repo.get_creation(key)
                    if prior_scope is None or len(prior_scope.resource_ids) != 1:
                        raise WorkManagerError(
                            ErrorCode.IMPORT_TRANSACTION_FAILED,
                            "Import receipt scope is unavailable",
                        )
                    scope = prior_scope.resource_ids[0]
                    resolve_caller(repo, scope, ctx)
                    return _receipt(repo, scope, previous)
                current = build_import_plan(repo, package, config, ctx, identifier)
                if (
                    current.target_workspace_id != target_workspace
                    or current.target_generation != target_generation
                ):
                    raise WorkManagerError(
                        ErrorCode.IMPORT_PLAN_STALE,
                        "The import target changed after preview",
                    )
                if not current.validation.valid:
                    raise WorkManagerError(
                        ErrorCode.IMPORT_VALIDATION_FAILED,
                        "Package graph validation failed",
                    )
                if current.conflicts:
                    raise WorkManagerError(
                        ErrorCode.IMPORT_CONFLICT, current.conflicts[0].reason
                    )
                target = current.target_workspace_id
                profile = package["manifest"]["profile"]
                now, operation = utc_now(), new_id()
                reused = {
                    (value.family, value.source_identity)
                    for value in current.identity_mapping
                    if value.reused
                }
                if profile == "definition":
                    configured = (
                        repo.get_defaults(target)
                        if current.target_generation is not None
                        else None
                    )
                    actor_before = (
                        resolve_caller(repo, target, ctx)
                        if configured is not None
                        else None
                    )
                    resources = independent_resources(
                        current,
                        now,
                        target_actor=actor_before,
                        target_status=configured.status_id
                        if configured is not None
                        else None,
                    )
                elif profile == "current_state":
                    resources = compatible_resources(current)
                else:
                    resources = {
                        family: [
                            row
                            for row in rows
                            if (family, row_identity(family, row)) not in reused
                        ]
                        for family, rows in resource_groups(package["resources"])
                    }
                repo.hydrate_portable_workspace(resources)
                actor = resolve_caller(repo, target, ctx)
                if profile != "full":
                    repo.seed_portable_history(
                        target, actor, now, independent=profile == "definition"
                    )
                if not repo.audit_history(target, 1).valid:
                    raise WorkManagerError(
                        ErrorCode.IMPORT_TRANSACTION_FAILED,
                        "Hydrated historical records failed integrity validation",
                    )
                result = ImportResult(
                    operation,
                    UUID(package["package_id"]),
                    target,
                    source,
                    actor,
                    digest,
                    True,
                    {family: len(rows) for family, rows in resources.items() if rows},
                    dict(Counter(family for family, _ in reused)),
                    dict(
                        Counter(
                            value.family
                            for value in current.identity_mapping
                            if not value.reused
                            and value.source_identity != value.target_identity
                        )
                    ),
                    current.identity_mapping,
                )
                event = DomainEvent(
                    uuid5(operation, "portability.import_completed"),
                    DomainEventType.IMPORT_COMPLETED,
                    1,
                    target,
                    ResourceRef(ResourceKind.WORKSPACE, target),
                    now,
                    now,
                    actor,
                    operation,
                    ctx.get("correlation_id"),
                    None,
                    None,
                    None,
                    EventPayload(),
                )
                repo.add_import_receipt(
                    target, result.package_id, event, structured_document(result)
                )
                if key is not None:
                    repo.add_creation(
                        key, CreationResult(request, operation, (target,))
                    )
                return result
        except (ValueError, KeyError) as error:
            raise WorkManagerError(
                ErrorCode.IMPORT_TRANSACTION_FAILED,
                "A hydrated resource failed validation",
            ) from error
        except WorkManagerError as error:
            if error.code is ErrorCode.PERSISTENCE_ERROR and not (
                error.details or {}
            ).get("retryable"):
                raise WorkManagerError(
                    ErrorCode.IMPORT_TRANSACTION_FAILED,
                    "The import transaction failed database validation",
                ) from error
            raise

    def get_import_result(
        self,
        workspace_id: UUID,
        operation_id: UUID,
        *,
        context: CallerContext | None = None,
    ) -> ImportResult:
        scope, identifier = validate(ID, workspace_id), validate(ID, operation_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            resolve_caller(repo, scope, caller_context(context))
            return _receipt(repo, scope, identifier)
