from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.access import Capability, RequestContext
from work_manager.application.assignments.validation import (
    AssignmentPatch,
    CreateAssignment,
)
from work_manager.application.intake.validation import TriageCommand
from work_manager.application.outputs import (
    export_assignment,
    export_dependency_readiness,
    export_relationship,
    export_work_item,
)
from work_manager.application.planning.validation import PlanningPatch
from work_manager.application.relationships.validation import (
    CreateRelationship,
    RelationshipPatch,
)
from work_manager.application.validation import (
    IdempotencyKey,
    Identifier,
    ProgressPercent,
    Text,
    Version,
)
from work_manager.interfaces.discovery import HISTORY, READ
from work_manager.interfaces.execution import ensure_command_scope
from work_manager.interfaces.mcp.registration import (
    Credential,
    Runtime,
    Scope,
    register_tool,
)

_WRITE = frozenset({Capability.WRITE})
_STRICT = ConfigDict(extra="forbid", strict=True)


@with_config(_STRICT)
class CreateRelation(TypedDict):
    action: Literal["create"]
    values: CreateRelationship
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT)
class RelationshipTarget(TypedDict):
    relationship_id: Identifier
    expected_version: Version


class UpdateRelation(RelationshipTarget):
    action: Literal["update"]
    patch: RelationshipPatch


class ChangeRelation(RelationshipTarget):
    action: Literal["remove", "restore"]


class ManageRelationship(Scope):
    command: Annotated[
        CreateRelation | UpdateRelation | ChangeRelation, Field(discriminator="action")
    ]


@with_config(_STRICT)
class AddAssignment(TypedDict):
    action: Literal["create"]
    values: CreateAssignment
    idempotency_key: NotRequired[IdempotencyKey]


@with_config(_STRICT)
class AssignmentTarget(TypedDict):
    assignment_id: Identifier
    expected_version: Version


class EditAssignment(AssignmentTarget):
    action: Literal["update"]
    patch: AssignmentPatch


class EndAssignment(AssignmentTarget):
    action: Literal["end"]


class ManageAssignment(Scope):
    command: Annotated[
        AddAssignment | EditAssignment | EndAssignment, Field(discriminator="action")
    ]


class WorkTarget(Scope):
    work_item_id: Identifier


class ReadDependencies(WorkTarget):
    limit: NotRequired[Annotated[int, Field(ge=1, le=100)]]
    historical: NotRequired[bool]


class ChangePlanning(WorkTarget):
    patch: PlanningPatch
    expected_version: Version


class ReportProgress(WorkTarget):
    percent: ProgressPercent
    expected_version: Version
    note: NotRequired[Text | None]


class TriageWork(WorkTarget):
    command: TriageCommand
    expected_version: Version


def work_manage_relationship(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: ManageRelationship,
) -> schema.Relationship:
    workspace, command = data["workspace_id"], data["command"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        if command["action"] == "create":
            values = command["values"]
            ensure_command_scope(workspace, values.get("workspace_id"))
            result = op.manager.create_relationship(
                values,
                op.context,
                idempotency_key=op.idempotency_key(command.get("idempotency_key")),
            )
        elif command["action"] == "update":
            result = op.manager.update_relationship(
                workspace,
                command["relationship_id"],
                command["patch"],
                command["expected_version"],
                op.context,
            )
        else:
            mutate = (
                op.manager.remove_relationship
                if command["action"] == "remove"
                else op.manager.restore_relationship
            )
            result = mutate(
                workspace,
                command["relationship_id"],
                command["expected_version"],
                op.context,
            )
        return export_relationship(result)


def work_manage_assignment(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: ManageAssignment,
) -> schema.Assignment:
    workspace, command = data["workspace_id"], data["command"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        if command["action"] == "create":
            values = command["values"]
            ensure_command_scope(workspace, values.get("workspace_id"))
            result = op.manager.create_assignment(
                values,
                op.context,
                idempotency_key=op.idempotency_key(command.get("idempotency_key")),
            )
        elif command["action"] == "update":
            result = op.manager.update_assignment(
                workspace,
                command["assignment_id"],
                command["patch"],
                command["expected_version"],
                op.context,
            )
        else:
            result = op.manager.end_assignment(
                workspace,
                command["assignment_id"],
                command["expected_version"],
                op.context,
            )
        return export_assignment(result)


def work_get_dependencies(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: ReadDependencies,
) -> schema.DependencyReadiness:
    workspace, work = data["workspace_id"], data["work_item_id"]
    historical = data.get("historical", False)
    with runtime.gateway.workspace(
        token, workspace, HISTORY if historical else READ, context
    ) as op:
        op.manager.get_work_item(
            workspace, work, include_archived=historical, include_deleted=historical
        )
        value = op.manager.get_dependency_readiness(
            workspace,
            work,
            {"limit": runtime.page_size(data.get("limit"))},
            available_only=not historical,
        )
        return export_dependency_readiness(value)


def work_update_planning(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: ChangePlanning,
) -> schema.WorkItem:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        return export_work_item(
            op.manager.update_work_planning(
                workspace,
                data["work_item_id"],
                data["patch"],
                data["expected_version"],
                op.context,
            )
        )


def work_report_progress(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: ReportProgress,
) -> schema.WorkItem:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        return export_work_item(
            op.manager.report_work_progress(
                workspace,
                data["work_item_id"],
                data["percent"],
                data["expected_version"],
                op.context,
                note=data.get("note"),
            )
        )


def work_triage(
    runtime: Runtime,
    token: Credential,
    context: RequestContext,
    data: TriageWork,
) -> schema.WorkItem:
    workspace = data["workspace_id"]
    with runtime.gateway.workspace(token, workspace, _WRITE, context, write=True) as op:
        return export_work_item(
            op.manager.triage_work_item(
                workspace,
                data["work_item_id"],
                data["command"],
                data["expected_version"],
                op.context,
            )
        )


WORK_DETAIL_TOOLS = (
    register_tool(
        work_manage_relationship,
        ManageRelationship,
        schema.Relationship,
        "Create, edit, remove, or restore a typed work relationship.",
        write=True,
    ),
    register_tool(
        work_manage_assignment,
        ManageAssignment,
        schema.Assignment,
        "Create, edit, or end an assignment period.",
        write=True,
    ),
    register_tool(
        work_get_dependencies,
        ReadDependencies,
        schema.DependencyReadiness,
        "Read readiness and bounded blockers for visible work.",
    ),
    register_tool(
        work_update_planning,
        ChangePlanning,
        schema.WorkItem,
        "Update planning fields at the current work version.",
        write=True,
    ),
    register_tool(
        work_report_progress,
        ReportProgress,
        schema.WorkItem,
        "Report progress at the current work version.",
        write=True,
    ),
    register_tool(
        work_triage,
        TriageWork,
        schema.WorkItem,
        "Triage one work item at its current version.",
        write=True,
    ),
)
