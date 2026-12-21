from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.access import Capability, RequestContext
from work_manager.application.knowledge.outputs import export_knowledge_record
from work_manager.application.knowledge.validation import (
    CreateKnowledgeRecord,
    KnowledgePatch,
    KnowledgeQueryInput,
)
from work_manager.application.outcomes.outputs import (
    export_acceptance_criterion,
    export_criterion_assessment,
    export_evidence,
    export_outcome_assessment,
    export_work_result,
)
from work_manager.application.outcomes.validation import (
    AssessCriterion,
    AssessOutcome,
    CreateCriterion,
    CriterionPatch,
    OutcomeAcceptanceInput,
    RegisterEvidence,
    WorkResultInput,
)
from work_manager.application.outputs import page_document
from work_manager.application.validation import IdempotencyKey, Identifier, Version
from work_manager.interfaces.execution import ensure_command_scope
from work_manager.interfaces.knowledge import (
    DecisionAction,
    export_decision_supersession,
    knowledge_access,
    transition_decision,
)
from work_manager.interfaces.mcp.registration import (
    Credential,
    Runtime,
    Scope,
    register_tool,
)
from work_manager.interfaces.outcomes import OutcomeAction, decide_outcome

_WRITE = frozenset({Capability.WRITE})
_KNOWLEDGE_PAGE = TypeAdapter(schema.KnowledgePage)
_KNOWLEDGE_RECORD = TypeAdapter[schema.KnowledgeRecord](schema.KnowledgeRecord)
_STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class KnowledgeCreate(Scope):
    command: CreateKnowledgeRecord
    idempotency_key: NotRequired[IdempotencyKey]


class KnowledgeUpdate(Scope):
    record_id: Identifier
    patch: KnowledgePatch
    expected_version: Version


class KnowledgeQuery(Scope):
    query: KnowledgeQueryInput


class TransitionDecision(Scope):
    decision_id: Identifier
    action: DecisionAction
    expected_version: Version


class SupersedeDecision(Scope):
    previous_decision_id: Identifier
    replacement_decision_id: Identifier
    expected_previous_version: Version
    expected_replacement_version: Version


@with_config(_STRICT)
class AddCriterionAction(TypedDict):
    action: Literal["create"]
    work_item_id: Identifier
    criterion: CreateCriterion
    expected_definition_revision: Version


@with_config(_STRICT)
class CriterionTarget(TypedDict):
    criterion_id: Identifier
    expected_version: Version
    expected_definition_revision: Version


class UpdateCriterionAction(CriterionTarget):
    action: Literal["update"]
    patch: CriterionPatch


class ChangeCriterionAction(CriterionTarget):
    action: Literal["remove", "restore"]


class ManageCriterion(Scope):
    command: Annotated[
        AddCriterionAction | UpdateCriterionAction | ChangeCriterionAction,
        Field(discriminator="action"),
    ]


class RecordResult(Scope):
    command: WorkResultInput
    idempotency_key: NotRequired[IdempotencyKey]


class RegisterWorkEvidence(Scope):
    command: RegisterEvidence
    idempotency_key: NotRequired[IdempotencyKey]


class AssessWorkCriterion(Scope):
    command: AssessCriterion


class AssessWorkOutcome(Scope):
    command: AssessOutcome


class DecideWorkOutcome(Scope):
    work_item_id: Identifier
    action: OutcomeAction
    command: OutcomeAcceptanceInput


def knowledge_create(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: KnowledgeCreate,
) -> schema.KnowledgeRecord:
    workspace, command = data["workspace_id"], data["command"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        ensure_command_scope(workspace, command.get("workspace_id"))
        return export_knowledge_record(
            op.manager.create_knowledge_record(
                command,
                op.context,
                idempotency_key=op.idempotency_key(data.get("idempotency_key")),
            )
        )


def knowledge_update(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: KnowledgeUpdate,
) -> schema.KnowledgeRecord:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        return export_knowledge_record(
            op.manager.update_knowledge_record(
                workspace,
                data["record_id"],
                data["patch"],
                data["expected_version"],
                op.context,
            )
        )


def knowledge_query(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: KnowledgeQuery,
) -> schema.KnowledgePage:
    workspace, query = data["workspace_id"], data["query"]
    limited: KnowledgeQueryInput = {
        **query,
        "limit": runtime.page_size(query.get("limit")),
    }
    with runtime.gateway.workspace(
        token, workspace, knowledge_access(limited), context
    ) as op:
        page = op.manager.list_knowledge_records(workspace, limited)
        return _KNOWLEDGE_PAGE.validate_python(
            page_document(page, export_knowledge_record)
        )


def decision_transition(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: TransitionDecision,
) -> schema.KnowledgeRecord:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        return transition_decision(
            op.manager,
            op.context,
            workspace,
            data["decision_id"],
            data["action"],
            data["expected_version"],
            context.reason,
        )


def decision_supersede(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: SupersedeDecision,
) -> schema.DecisionSupersessionResult:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        return export_decision_supersession(
            op.manager.supersede_decision(
                workspace,
                data["previous_decision_id"],
                data["replacement_decision_id"],
                data["expected_previous_version"],
                data["expected_replacement_version"],
                op.context,
            )
        )


def work_manage_criterion(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: ManageCriterion,
) -> schema.AcceptanceCriterion:
    workspace, command = data["workspace_id"], data["command"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        revision = command["expected_definition_revision"]
        if command["action"] == "create":
            result = op.manager.create_acceptance_criterion(
                workspace,
                command["work_item_id"],
                command["criterion"],
                revision,
                op.context,
            )
        elif command["action"] == "update":
            result = op.manager.update_acceptance_criterion(
                workspace,
                command["criterion_id"],
                command["patch"],
                command["expected_version"],
                revision,
                op.context,
            )
        else:
            mutate = (
                op.manager.remove_acceptance_criterion
                if command["action"] == "remove"
                else op.manager.restore_acceptance_criterion
            )
            result = mutate(
                workspace,
                command["criterion_id"],
                command["expected_version"],
                revision,
                op.context,
            )
        return export_acceptance_criterion(result)


def work_record_result(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: RecordResult,
) -> schema.WorkResult:
    workspace, command = data["workspace_id"], data["command"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        ensure_command_scope(workspace, command.get("workspace_id"))
        return export_work_result(
            op.manager.record_work_result(
                command,
                op.context,
                idempotency_key=op.idempotency_key(data.get("idempotency_key")),
            )
        )


def work_register_evidence(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: RegisterWorkEvidence,
) -> schema.Evidence:
    workspace, command = data["workspace_id"], data["command"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        ensure_command_scope(workspace, command.get("workspace_id"))
        return export_evidence(
            op.manager.register_evidence(
                command,
                op.context,
                idempotency_key=op.idempotency_key(data.get("idempotency_key")),
            )
        )


def work_assess_criterion(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: AssessWorkCriterion,
) -> schema.CriterionAssessment:
    workspace, command = data["workspace_id"], data["command"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        ensure_command_scope(workspace, command.get("workspace_id"))
        return export_criterion_assessment(
            op.manager.assess_acceptance_criterion(command, op.context)
        )


def work_assess_outcome(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: AssessWorkOutcome,
) -> schema.OutcomeAssessment:
    workspace, command = data["workspace_id"], data["command"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        ensure_command_scope(workspace, command.get("workspace_id"))
        return export_outcome_assessment(
            op.manager.assess_work_outcome(command, op.context)
        )


def work_accept_outcome(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: DecideWorkOutcome,
) -> schema.OutcomeAcceptance:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        return decide_outcome(
            op.manager,
            op.context,
            workspace,
            data["work_item_id"],
            data["action"],
            data["command"],
        )


DOMAIN_TOOLS = (
    register_tool(
        knowledge_create,
        KnowledgeCreate,
        _KNOWLEDGE_RECORD,
        "Create a typed knowledge record.",
        write=True,
        destructive=False,
    ),
    register_tool(
        knowledge_update,
        KnowledgeUpdate,
        _KNOWLEDGE_RECORD,
        "Edit a record at its current version.",
        write=True,
    ),
    register_tool(
        knowledge_query,
        KnowledgeQuery,
        schema.KnowledgePage,
        "List knowledge matching bounded filters.",
    ),
    register_tool(
        decision_transition,
        TransitionDecision,
        _KNOWLEDGE_RECORD,
        "Accept, reject, or reopen one versioned decision.",
        write=True,
    ),
    register_tool(
        decision_supersede,
        SupersedeDecision,
        schema.DecisionSupersessionResult,
        "Replace an accepted decision using both current versions.",
        write=True,
    ),
    register_tool(
        work_manage_criterion,
        ManageCriterion,
        schema.AcceptanceCriterion,
        "Create, edit, remove, or restore a versioned acceptance criterion.",
        write=True,
    ),
    register_tool(
        work_record_result,
        RecordResult,
        schema.WorkResult,
        "Record an immutable work result against its definition.",
        write=True,
        destructive=False,
    ),
    register_tool(
        work_register_evidence,
        RegisterWorkEvidence,
        schema.Evidence,
        "Register immutable evidence against a work definition.",
        write=True,
        destructive=False,
    ),
    register_tool(
        work_assess_criterion,
        AssessWorkCriterion,
        schema.CriterionAssessment,
        "Record a criterion assessment at the expected baseline.",
        write=True,
    ),
    register_tool(
        work_assess_outcome,
        AssessWorkOutcome,
        schema.OutcomeAssessment,
        "Record a work outcome assessment at the expected baseline.",
        write=True,
    ),
    register_tool(
        work_accept_outcome,
        DecideWorkOutcome,
        schema.OutcomeAcceptance,
        "Accept, reject, or record an explicit exception for a work outcome.",
        write=True,
    ),
)
