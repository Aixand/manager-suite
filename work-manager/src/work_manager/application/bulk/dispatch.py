from typing import TypeVar
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from work_manager.application.assignments.validation import CreateAssignment
from work_manager.application.bulk.models import (
    BulkCommandInput,
    CollectionPayload,
    DeferPayload,
    DependencyPayload,
    DispositionPayload,
    MovePayload,
    PriorityPayload,
    ReasonPayload,
    TransitionPayload,
)
from work_manager.application.common import check_version
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.validation import (
    RefinementPatch,
    TriageCommand,
)
from work_manager.application.knowledge.validation import CreateKnowledgeRecord
from work_manager.application.outcomes.validation import (
    AssessCriterion,
    AssessOutcome,
    RegisterEvidence,
)
from work_manager.application.planning.validation import PlanningPatch
from work_manager.application.ports import WorkRepository
from work_manager.application.productivity import BoundStorage
from work_manager.application.validation import (
    CallerContext,
    CreateWorkItem,
    WorkItemPatch,
)
from work_manager.core.shared import ResourceKind, ResourceRef

P = TypeVar("P")


_PRIORITY = TypeAdapter(PriorityPayload)
_REASON = TypeAdapter(ReasonPayload)
_DEFER = TypeAdapter(DeferPayload)
_MOVE = TypeAdapter(MovePayload)
_TRANSITION = TypeAdapter(TransitionPayload)
_COLLECTION = TypeAdapter(CollectionPayload)
_DEPENDENCY = TypeAdapter(DependencyPayload)
_DISPOSITION = TypeAdapter(DispositionPayload)
_CREATE_WORK = TypeAdapter(CreateWorkItem)
_WORK_PATCH = TypeAdapter(WorkItemPatch)
_REFINE = TypeAdapter(RefinementPatch)
_TRIAGE = TypeAdapter(TriageCommand)
_PLANNING = TypeAdapter(PlanningPatch)
_ASSIGNMENT = TypeAdapter(CreateAssignment)
_KNOWLEDGE = TypeAdapter(CreateKnowledgeRecord)
_EVIDENCE = TypeAdapter(RegisterEvidence)
_CRITERION = TypeAdapter(AssessCriterion)
_OUTCOME = TypeAdapter(AssessOutcome)

_CREATION = frozenset(
    {
        "create_work_item",
        "create_assignment",
        "create_knowledge_record",
        "register_evidence",
        "assess_acceptance_criterion",
        "assess_work_outcome",
    }
)


def checked_payload(adapter: TypeAdapter[P], payload: object) -> P:
    try:
        return adapter.validate_python(payload)
    except ValidationError as exc:
        path = exc.errors(include_input=False)[0]["loc"]
        raise WorkManagerError(
            ErrorCode.INVALID_BULK_COMMAND,
            "Invalid command payload",
            {"path": [str(key) for key in path]},
        ) from exc


def command_target(command: BulkCommandInput) -> ResourceRef | None:
    kind = command["command_type"]
    if kind in _CREATION:
        if "expected_version" in command or "target_id" in command:
            raise WorkManagerError(
                ErrorCode.INVALID_BULK_COMMAND,
                "Supply creation preconditions in the canonical command payload",
            )
        return None
    if "target_id" not in command or "expected_version" not in command:
        raise WorkManagerError(
            ErrorCode.INVALID_BULK_COMMAND,
            "The command requires an explicit target and version",
        )
    resource = {
        "remove_dependency": ResourceKind.RELATIONSHIP,
        "remove_collection_membership": ResourceKind.MEMBERSHIP,
        "end_assignment": ResourceKind.ASSIGNMENT,
    }.get(kind, ResourceKind.WORK_ITEM)
    return ResourceRef(resource, command["target_id"])


def apply_command(
    repo: WorkRepository,
    scope: UUID,
    command: BulkCommandInput,
    ctx: CallerContext,
    target: ResourceRef | None,
) -> ResourceRef:
    from work_manager.application.service import WorkManager

    service = WorkManager(BoundStorage(repo, writable=True))
    scoped: CallerContext = {**ctx, "workspace_id": scope}
    payload = command.get("payload", {})
    name = command["command_type"]
    if target is None:
        match name:
            case "create_work_item":
                return ResourceRef(
                    ResourceKind.WORK_ITEM,
                    service.create_work_item(
                        checked_payload(_CREATE_WORK, payload), scoped
                    ).id,
                )
            case "create_assignment":
                return ResourceRef(
                    ResourceKind.ASSIGNMENT,
                    service.create_assignment(
                        checked_payload(_ASSIGNMENT, payload), scoped
                    ).id,
                )
            case "create_knowledge_record":
                return ResourceRef(
                    ResourceKind.KNOWLEDGE_RECORD,
                    service.create_knowledge_record(
                        checked_payload(_KNOWLEDGE, payload), scoped
                    ).id,
                )
            case "register_evidence":
                return ResourceRef(
                    ResourceKind.EVIDENCE,
                    service.register_evidence(
                        checked_payload(_EVIDENCE, payload), scoped
                    ).id,
                )
            case "assess_acceptance_criterion":
                return ResourceRef(
                    ResourceKind.CRITERION_ASSESSMENT,
                    service.assess_acceptance_criterion(
                        checked_payload(_CRITERION, payload), scoped
                    ).id,
                )
            case "assess_work_outcome":
                return ResourceRef(
                    ResourceKind.OUTCOME_ASSESSMENT,
                    service.assess_work_outcome(
                        checked_payload(_OUTCOME, payload), scoped
                    ).id,
                )
            case _:
                raise WorkManagerError(
                    ErrorCode.UNSUPPORTED_BULK_COMMAND, "Unsupported creation command"
                )
    identifier, expected = target.id, command.get("expected_version")
    if expected is None:
        raise WorkManagerError(
            ErrorCode.INVALID_BULK_COMMAND, "The command requires an explicit version"
        )
    match name:
        case "update_work_item":
            service.update_work_item(
                scope,
                identifier,
                checked_payload(_WORK_PATCH, payload),
                expected,
                scoped,
            )
        case "refine_work_item":
            service.refine_work_item(
                scope, identifier, checked_payload(_REFINE, payload), expected, scoped
            )
        case "triage_work_item":
            service.triage_work_item(
                scope, identifier, checked_payload(_TRIAGE, payload), expected, scoped
            )
        case "set_work_priority":
            priority = checked_payload(_PRIORITY, payload)
            service.set_work_priority(
                scope,
                identifier,
                priority["priority"],
                expected,
                scoped,
                reason=priority.get("reason"),
            )
        case "update_work_planning":
            service.update_work_planning(
                scope, identifier, checked_payload(_PLANNING, payload), expected, scoped
            )
        case "set_work_disposition":
            disposition = checked_payload(_DISPOSITION, payload)
            service.set_work_disposition(
                scope,
                identifier,
                disposition["disposition"],
                expected,
                scoped,
                reason=disposition.get("reason"),
            )
        case "move_to_backlog":
            note = checked_payload(_REASON, payload)
            service.move_to_backlog(
                scope, identifier, expected, scoped, reason=note.get("reason")
            )
        case "select_work":
            note = checked_payload(_REASON, payload)
            service.select_work_item(
                scope, identifier, expected, scoped, reason=note.get("reason")
            )
        case "defer_work":
            deferral = checked_payload(_DEFER, payload)
            service.defer_work_item(
                scope,
                identifier,
                expected,
                scoped,
                reason=deferral.get("reason"),
                review_at=deferral.get("review_at"),
            )
        case "move_work":
            service.move_work_item(
                scope,
                identifier,
                checked_payload(_MOVE, payload)["parent_id"],
                expected,
                scoped,
            )
        case "transition_work":
            transition = checked_payload(_TRANSITION, payload)
            service.transition_work_item(
                scope,
                identifier,
                transition["status_id"],
                expected,
                scoped,
                reason=transition.get("reason"),
            )
        case "add_dependency":
            fields = checked_payload(_DEPENDENCY, payload)
            created = service.add_dependency(
                scope,
                identifier,
                fields["prerequisite_id"],
                scoped,
                description=fields.get("description", ""),
                reason=fields.get("reason"),
                metadata=fields.get("metadata"),
            )
            return ResourceRef(ResourceKind.RELATIONSHIP, created.id)
        case "remove_dependency":
            note = checked_payload(_REASON, payload)
            service.remove_dependency(
                scope, identifier, expected, scoped, reason=note.get("reason")
            )
        case "add_collection_membership":
            member = checked_payload(_COLLECTION, payload)
            created = service.add_collection_member(
                scope,
                member["collection_id"],
                identifier,
                scoped,
                metadata=member.get("metadata"),
            )
            return ResourceRef(ResourceKind.MEMBERSHIP, created.id)
        case "remove_collection_membership":
            checked_payload(_REASON, payload)
            service.remove_collection_member(scope, identifier, expected, scoped)
        case "end_assignment":
            note = checked_payload(_REASON, payload)
            service.end_assignment(
                scope, identifier, expected, scoped, reason=note.get("reason")
            )
        case _:
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_BULK_COMMAND, "Unsupported mutation command"
            )
    return target


def check_bulk_version(command: BulkCommandInput, observed_version: int | None) -> None:
    expected = command.get("expected_version")
    if expected is not None:
        if observed_version is None:
            raise WorkManagerError(
                ErrorCode.RESOURCE_NOT_FOUND, "The bulk target is unavailable"
            )
        check_version(expected, observed_version)
