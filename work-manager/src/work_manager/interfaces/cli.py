import json
import os
import sys
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, TypeVar, cast
from uuid import UUID

import typer
from pydantic import SecretStr, TypeAdapter, ValidationError

from work_manager import InstallationAdmin, open_work_manager
from work_manager.access_admin import open_access_admin
from work_manager.application.access import Capability
from work_manager.application.assignments.validation import CreateAssignment
from work_manager.application.discovery.context_models import ContextRequest
from work_manager.application.discovery.outputs import (
    export_context_package,
    export_query_page,
    export_search_page,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.outputs import (
    export_revision,
    export_revision_comparison,
)
from work_manager.application.intake.validation import QuickCapture
from work_manager.application.knowledge.outputs import export_knowledge_record
from work_manager.application.knowledge.validation import (
    CreateKnowledgeRecord,
    KnowledgeQueryInput,
)
from work_manager.application.organization.validation import CreateCollection
from work_manager.application.outcomes.outputs import (
    export_evidence,
    export_verification_summary,
)
from work_manager.application.outcomes.validation import RegisterEvidence
from work_manager.application.outputs import (
    export_assignment,
    export_collection,
    export_dependency_readiness,
    export_organization_context,
    export_relationship,
    export_work_item,
    export_workspace,
    page_document,
)
from work_manager.application.planning.validation import PlanningPatch
from work_manager.application.portability.codec import MAX_PACKAGE_BYTES
from work_manager.application.productivity_outputs import (
    export_due_recurrences,
    export_recurrence_occurrence,
    export_template_instantiation,
    export_template_plan,
)
from work_manager.application.recurrences.models import RecurrenceWindow
from work_manager.application.relationships.validation import AddDependency
from work_manager.application.service import WorkManager
from work_manager.application.templates.models import TemplateInstantiationInput
from work_manager.application.validation import (
    CallerContext,
    CreateWorkItem,
    CreateWorkspace,
    WorkItemPatch,
)
from work_manager.core.backup import RecoveryValidationResult
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import new_id
from work_manager.interfaces.contracts import (
    RemoteError,
    error_status,
    public_error,
    validation_error,
)
from work_manager.interfaces.execution import ensure_command_scope
from work_manager.interfaces.knowledge import transition_decision
from work_manager.interfaces.planning import export_planning_context
from work_manager.interfaces.portability import export_from_scope
from work_manager.interfaces.productivity import SettleOccurrence
from work_manager.interfaces.requests import (
    CompareHistory,
    ExportRequest,
    ImportExecution,
    ImportRequest,
    QueryRequest,
    SearchRequest,
)
from work_manager.interfaces.settings import ServerSettings, load_server_settings

if TYPE_CHECKING:
    from starlette.types import ASGIApp

    from work_manager.client import WorkManagerClient

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
workspace_app = typer.Typer(no_args_is_help=True)
work_app = typer.Typer(no_args_is_help=True)
events_app = typer.Typer(no_args_is_help=True)
imports_app = typer.Typer(no_args_is_help=True)
access_app = typer.Typer(no_args_is_help=True)
backup_app = typer.Typer(no_args_is_help=True)
history_app = typer.Typer(no_args_is_help=True)
mcp_app = typer.Typer(no_args_is_help=True)
knowledge_app = typer.Typer(no_args_is_help=True)
decision_app = typer.Typer(no_args_is_help=True)
outcome_app = typer.Typer(no_args_is_help=True)
template_app = typer.Typer(no_args_is_help=True)
recurrence_app = typer.Typer(no_args_is_help=True)
organization_app = typer.Typer(no_args_is_help=True)
dependencies_app = typer.Typer(no_args_is_help=True)
planning_app = typer.Typer(no_args_is_help=True)
accountability_app = typer.Typer(no_args_is_help=True)
for name, group in (
    ("workspace", workspace_app),
    ("work", work_app),
    ("events", events_app),
    ("import", imports_app),
    ("access", access_app),
    ("backup", backup_app),
    ("history", history_app),
    ("mcp", mcp_app),
    ("knowledge", knowledge_app),
    ("decision", decision_app),
    ("outcome", outcome_app),
    ("template", template_app),
    ("recurrence", recurrence_app),
    ("organization", organization_app),
    ("dependencies", dependencies_app),
    ("planning", planning_app),
    ("accountability", accountability_app),
):
    app.add_typer(group, name=name)

T = TypeVar("T")
_INPUT = Annotated[
    Path,
    typer.Option(
        "--input", "-i", help="Read JSON from a file or use - for standard input."
    ),
]
_VERSION = Annotated[int, typer.Option("--expected-version", min=1, max=2**63 - 1)]
_KEY = Annotated[str | None, typer.Option("--idempotency-key")]
_RECOVERY_RESULT = TypeAdapter(RecoveryValidationResult)


class Mode(StrEnum):
    EMBEDDED = "embedded"
    REMOTE = "remote"


class McpTransport(StrEnum):
    STDIO = "stdio"
    HTTP = "streamable-http"


@dataclass(frozen=True, slots=True)
class Invocation:
    mode: Mode
    database: Path | None
    base_url: str | None
    workspace_id: UUID | None
    json_output: bool
    correlation_id: str | None

    @property
    def scope(self) -> UUID:
        if self.workspace_id is None:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Specify --workspace or WORK_MANAGER_WORKSPACE",
            )
        return self.workspace_id

    @property
    def local_context(self) -> CallerContext:
        value: CallerContext = {"workspace_id": self.scope}
        if self.correlation_id is not None:
            value["correlation_id"] = self.correlation_id
        return value

    def local_only(self) -> None:
        if self.mode is not Mode.EMBEDDED:
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_INTERFACE_OPERATION,
                "This command requires embedded mode",
            )

    def local_database(self) -> Path:
        self.local_only()
        if self.database is None:
            raise WorkManagerError(
                ErrorCode.INVALID_SERVER_CONFIGURATION,
                "Select the local database explicitly",
            )
        return self.database

    def run(
        self,
        local: Callable[[WorkManager], object],
        remote: Callable[["WorkManagerClient"], object],
    ) -> None:
        if self.mode is Mode.EMBEDDED:
            with open_work_manager(self.database) as manager:
                result = local(manager)
        else:
            if self.base_url is None:
                raise WorkManagerError(
                    ErrorCode.INVALID_SERVER_CONFIGURATION,
                    "Specify --url or WORK_MANAGER_URL",
                )
            credential = os.environ.get("WORK_MANAGER_CREDENTIAL")
            if not credential:
                raise WorkManagerError(
                    ErrorCode.AUTHENTICATION_REQUIRED, "Set WORK_MANAGER_CREDENTIAL"
                )
            try:
                from work_manager.client import WorkManagerClient
            except ModuleNotFoundError:
                raise WorkManagerError(
                    ErrorCode.UNSUPPORTED_INTERFACE_OPERATION,
                    "Install the client extra for remote mode",
                ) from None
            try:
                client = WorkManagerClient(self.base_url, credential)
            except ValueError:
                raise WorkManagerError(
                    ErrorCode.INVALID_SERVER_CONFIGURATION, "Invalid remote server URL"
                ) from None
            with client:
                result = remote(client)
        self.output(result)

    def output(self, value: object) -> None:
        typer.echo(
            json.dumps(
                structured_document(value),
                indent=None if self.json_output else 2,
                ensure_ascii=False,
                allow_nan=False,
            )
        )


def _invocation(ctx: typer.Context) -> Invocation:
    return cast(Invocation, ctx.obj)


def _read(path: Path, adapter: TypeAdapter[T]) -> T:
    maximum = MAX_PACKAGE_BYTES
    try:
        if path == Path("-"):
            raw = sys.stdin.buffer.read(maximum + 1)
        else:
            with path.open("rb") as source:
                raw = source.read(maximum + 1)
    except OSError:
        raise WorkManagerError(
            ErrorCode.INVALID_REQUEST, "Could not read the input document"
        ) from None
    if len(raw) > maximum:
        raise WorkManagerError(
            ErrorCode.REQUEST_PAYLOAD_TOO_LARGE, "Input document exceeds its byte limit"
        )
    try:
        return adapter.validate_json(raw)
    except ValidationError as exc:
        raise validation_error(exc) from None


@app.callback()
def configure(
    ctx: typer.Context,
    mode: Annotated[Mode, typer.Option(envvar="WORK_MANAGER_MODE")] = Mode.EMBEDDED,
    database: Annotated[
        Path | None, typer.Option(envvar="WORK_MANAGER_DATABASE")
    ] = None,
    url: Annotated[str | None, typer.Option(envvar="WORK_MANAGER_URL")] = None,
    workspace: Annotated[
        UUID | None, typer.Option(envvar="WORK_MANAGER_WORKSPACE")
    ] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    correlation_id: Annotated[str | None, typer.Option()] = None,
) -> None:
    """Manage work locally or connect to a Work Manager REST service."""
    ctx.obj = Invocation(mode, database, url, workspace, json_output, correlation_id)


@app.command("init")
@app.command("migrate")
def initialize(ctx: typer.Context) -> None:
    state = _invocation(ctx)
    state.local_only()
    with open_work_manager(state.database) as manager:
        state.output(manager.initialize_storage())


@workspace_app.command("list")
def list_workspaces(
    ctx: typer.Context,
    limit: Annotated[int | None, typer.Option(min=1, max=100)] = None,
    offset: Annotated[int, typer.Option(min=0)] = 0,
) -> None:
    _invocation(ctx).run(
        lambda manager: page_document(
            manager.list_workspaces({"limit": limit or 50, "offset": offset}),
            export_workspace,
        ),
        lambda client: client.list_workspaces(limit=limit, offset=offset),
    )


@workspace_app.command("create")
def create_workspace(
    ctx: typer.Context, document: _INPUT = Path("-"), key: _KEY = None
) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(CreateWorkspace))
    context: CallerContext = {}
    if state.correlation_id is not None:
        context["correlation_id"] = state.correlation_id
    state.run(
        lambda manager: export_workspace(
            manager.create_workspace(command, context, idempotency_key=key)
        ),
        lambda client: client.create_workspace(
            command, idempotency_key=key, correlation_id=state.correlation_id
        ),
    )


@work_app.command("create")
def create_work(
    ctx: typer.Context,
    document: _INPUT = Path("-"),
    key: _KEY = None,
) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(CreateWorkItem))
    scope = state.scope
    if command.get("workspace_id", scope) != scope:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_MISMATCH, "Command workspace must match --workspace"
        )
    state.run(
        lambda manager: export_work_item(
            manager.create_work_item(command, state.local_context, idempotency_key=key)
        ),
        lambda client: client.work.create(
            scope, command, idempotency_key=key, correlation_id=state.correlation_id
        ),
    )


@work_app.command("capture")
def capture_work(
    ctx: typer.Context, document: _INPUT = Path("-"), key: _KEY = None
) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(QuickCapture))
    scope = state.scope
    if command.get("workspace_id", scope) != scope:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_MISMATCH, "Command workspace must match --workspace"
        )
    state.run(
        lambda manager: export_work_item(
            manager.quick_capture(command, state.local_context, idempotency_key=key)
        ),
        lambda client: client.work.capture(
            scope, command, idempotency_key=key, correlation_id=state.correlation_id
        ),
    )


@work_app.command("get")
def get_work(ctx: typer.Context, work_item_id: UUID) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_work_item(
            manager.get_work_item(state.scope, work_item_id)
        ),
        lambda client: client.work.get(state.scope, work_item_id),
    )


@work_app.command("update")
def update_work(
    ctx: typer.Context,
    work_item_id: UUID,
    version: _VERSION,
    document: _INPUT = Path("-"),
) -> None:
    state = _invocation(ctx)
    patch = _read(document, TypeAdapter(WorkItemPatch))
    state.run(
        lambda manager: export_work_item(
            manager.update_work_item(
                state.scope,
                work_item_id,
                patch,
                version,
                state.local_context,
            )
        ),
        lambda client: client.work.update(
            state.scope,
            work_item_id,
            patch,
            version,
            correlation_id=state.correlation_id,
        ),
    )


@work_app.command("delete")
def delete_work(ctx: typer.Context, work_item_id: UUID, version: _VERSION) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_work_item(
            manager.delete_work_item(
                state.scope,
                work_item_id,
                version,
                state.local_context,
            )
        ),
        lambda client: client.work.delete(
            state.scope,
            work_item_id,
            version,
            correlation_id=state.correlation_id,
        ),
    )


@work_app.command("list")
def list_work(
    ctx: typer.Context,
    limit: Annotated[int | None, typer.Option(min=1, max=100)] = None,
    offset: Annotated[int, typer.Option(min=0)] = 0,
) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: page_document(
            manager.list_work_items(
                state.scope, {"limit": limit or 50, "offset": offset}
            ),
            export_work_item,
        ),
        lambda client: client.work.list(state.scope, limit=limit, offset=offset),
    )


@work_app.command("transition")
def transition_work(
    ctx: typer.Context, work_item_id: UUID, target_status_id: UUID, version: _VERSION
) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_work_item(
            manager.transition_work_item(
                state.scope,
                work_item_id,
                target_status_id,
                version,
                state.local_context,
            )
        ),
        lambda client: client.work.transition(
            state.scope,
            work_item_id,
            target_status_id,
            version,
            correlation_id=state.correlation_id,
        ),
    )


@work_app.command("move")
def move_work(
    ctx: typer.Context,
    work_item_id: UUID,
    version: _VERSION,
    parent_id: UUID | None = None,
) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_work_item(
            manager.move_work_item(
                state.scope,
                work_item_id,
                parent_id,
                version,
                state.local_context,
            )
        ),
        lambda client: client.work.move(
            state.scope,
            work_item_id,
            parent_id,
            version,
            correlation_id=state.correlation_id,
        ),
    )


@app.command("query")
def query(ctx: typer.Context, document: _INPUT = Path("-")) -> None:
    state = _invocation(ctx)
    request = _read(document, TypeAdapter(QueryRequest))
    state.run(
        lambda manager: export_query_page(
            manager.query_resources(
                state.scope,
                request["query"],
                page_size=request.get("page_size"),
                cursor=request.get("cursor"),
                as_of=request.get("as_of"),
                context=state.local_context,
            )
        ),
        lambda client: client.query(state.scope, request),
    )


@knowledge_app.command("list")
def list_knowledge(
    ctx: typer.Context,
    limit: Annotated[int | None, typer.Option(min=1, max=100)] = None,
    offset: Annotated[int, typer.Option(min=0)] = 0,
) -> None:
    state = _invocation(ctx)
    query: KnowledgeQueryInput = {"offset": offset}
    if limit is not None:
        query["limit"] = limit
    state.run(
        lambda manager: page_document(
            manager.list_knowledge_records(state.scope, query),
            export_knowledge_record,
        ),
        lambda client: client.knowledge.list(state.scope, query),
    )


@knowledge_app.command("create")
def create_knowledge(
    ctx: typer.Context,
    document: _INPUT = Path("-"),
    key: _KEY = None,
) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(CreateKnowledgeRecord))
    ensure_command_scope(state.scope, command.get("workspace_id"))
    state.run(
        lambda manager: export_knowledge_record(
            manager.create_knowledge_record(
                command,
                state.local_context,
                idempotency_key=key,
            )
        ),
        lambda client: client.knowledge.create(
            state.scope,
            command,
            idempotency_key=key,
            correlation_id=state.correlation_id,
        ),
    )


@decision_app.command("accept")
def accept_decision(
    ctx: typer.Context,
    decision_id: UUID,
    version: _VERSION,
    reason: str | None = None,
) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: transition_decision(
            manager,
            state.local_context,
            state.scope,
            decision_id,
            "accept",
            version,
            reason,
        ),
        lambda client: client.knowledge.transition_decision(
            state.scope,
            decision_id,
            "accept",
            version,
            reason=reason,
            correlation_id=state.correlation_id,
        ),
    )


@outcome_app.command("register-evidence")
def register_evidence(
    ctx: typer.Context,
    document: _INPUT = Path("-"),
    key: _KEY = None,
) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(RegisterEvidence))
    ensure_command_scope(state.scope, command.get("workspace_id"))
    state.run(
        lambda manager: export_evidence(
            manager.register_evidence(
                command,
                state.local_context,
                idempotency_key=key,
            )
        ),
        lambda client: client.outcomes.register_evidence(
            state.scope,
            command,
            idempotency_key=key,
            correlation_id=state.correlation_id,
        ),
    )


@outcome_app.command("verification")
def outcome_verification(ctx: typer.Context, work_item_id: UUID) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_verification_summary(
            manager.get_verification_summary(state.scope, work_item_id)
        ),
        lambda client: client.outcomes.verification(state.scope, work_item_id),
    )


@template_app.command("preview")
def preview_template(
    ctx: typer.Context,
    template_id: UUID,
    document: Annotated[Path | None, typer.Option("--input", "-i")] = None,
) -> None:
    state = _invocation(ctx)
    command: TemplateInstantiationInput = (
        {}
        if document is None
        else _read(document, TypeAdapter(TemplateInstantiationInput))
    )
    state.run(
        lambda manager: export_template_plan(
            manager.preview_template_instantiation(
                state.scope,
                template_id,
                command,
                context=state.local_context,
            )
        ),
        lambda client: client.templates.preview(state.scope, template_id, command),
    )


@template_app.command("instantiate")
def instantiate_template(
    ctx: typer.Context,
    template_id: UUID,
    document: Annotated[Path | None, typer.Option("--input", "-i")] = None,
    key: _KEY = None,
) -> None:
    state = _invocation(ctx)
    command: TemplateInstantiationInput = (
        {}
        if document is None
        else _read(document, TypeAdapter(TemplateInstantiationInput))
    )
    state.run(
        lambda manager: export_template_instantiation(
            manager.instantiate_work_template(
                state.scope,
                template_id,
                command,
                idempotency_key=key,
                context=state.local_context,
            )
        ),
        lambda client: client.templates.instantiate(
            state.scope,
            template_id,
            command,
            idempotency_key=key,
            correlation_id=state.correlation_id,
        ),
    )


@recurrence_app.command("preview")
def preview_recurrence(
    ctx: typer.Context,
    recurrence_id: UUID,
    document: Annotated[Path | None, typer.Option("--input", "-i")] = None,
) -> None:
    state = _invocation(ctx)
    window: RecurrenceWindow = (
        {} if document is None else _read(document, TypeAdapter(RecurrenceWindow))
    )
    state.run(
        lambda manager: export_due_recurrences(
            manager.preview_recurrence_occurrences(
                state.scope,
                recurrence_id,
                window,
                context=state.local_context,
            )
        ),
        lambda client: client.recurrences.preview(state.scope, recurrence_id, window),
    )


@recurrence_app.command("materialize")
def materialize_recurrence(
    ctx: typer.Context, recurrence_id: UUID, document: _INPUT = Path("-")
) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(SettleOccurrence))
    state.run(
        lambda manager: export_recurrence_occurrence(
            manager.materialize_recurrence_occurrence(
                state.scope,
                recurrence_id,
                command["scheduled_for"],
                as_of=command.get("as_of"),
                context=state.local_context,
            )
        ),
        lambda client: client.recurrences.materialize(
            state.scope,
            recurrence_id,
            command,
            correlation_id=state.correlation_id,
        ),
    )


@organization_app.command("show")
def show_organization(ctx: typer.Context, work_item_id: UUID) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_organization_context(
            manager.get_organization_context(state.scope, work_item_id)
        ),
        lambda client: client.organization.context(state.scope, work_item_id),
    )


@organization_app.command("create-collection")
def create_collection(
    ctx: typer.Context, document: _INPUT = Path("-"), key: _KEY = None
) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(CreateCollection))
    ensure_command_scope(state.scope, command.get("workspace_id"))
    state.run(
        lambda manager: export_collection(
            manager.create_collection(
                {**command, "workspace_id": state.scope},
                state.local_context,
                idempotency_key=key,
            )
        ),
        lambda client: client.organization.create_collection(
            state.scope,
            command,
            idempotency_key=key,
            correlation_id=state.correlation_id,
        ),
    )


@dependencies_app.command("add")
def add_dependency(
    ctx: typer.Context, document: _INPUT = Path("-"), key: _KEY = None
) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(AddDependency))
    state.run(
        lambda manager: export_relationship(
            manager.add_dependency(
                state.scope,
                command["dependent_id"],
                command["prerequisite_id"],
                state.local_context,
                description=command.get("description", ""),
                reason=command.get("reason"),
                metadata=command.get("metadata"),
                idempotency_key=key,
            )
        ),
        lambda client: client.dependencies.add(
            state.scope,
            command,
            idempotency_key=key,
            correlation_id=state.correlation_id,
        ),
    )


@dependencies_app.command("readiness")
def show_readiness(ctx: typer.Context, work_item_id: UUID) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_dependency_readiness(
            manager.get_dependency_readiness(state.scope, work_item_id)
        ),
        lambda client: client.dependencies.readiness(state.scope, work_item_id),
    )


@planning_app.command("show")
def show_planning(ctx: typer.Context, work_item_id: UUID) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_planning_context(
            manager.get_planning_context(state.scope, work_item_id)
        ),
        lambda client: client.planning.context(state.scope, work_item_id),
    )


@planning_app.command("update")
def update_planning(
    ctx: typer.Context,
    work_item_id: UUID,
    expected_version: _VERSION,
    document: _INPUT = Path("-"),
) -> None:
    state = _invocation(ctx)
    patch = _read(document, TypeAdapter(PlanningPatch))
    state.run(
        lambda manager: export_work_item(
            manager.update_work_planning(
                state.scope,
                work_item_id,
                patch,
                expected_version,
                state.local_context,
            )
        ),
        lambda client: client.planning.update(
            state.scope,
            work_item_id,
            patch,
            expected_version,
            correlation_id=state.correlation_id,
        ),
    )


@accountability_app.command("assign")
def assign(ctx: typer.Context, document: _INPUT = Path("-"), key: _KEY = None) -> None:
    state = _invocation(ctx)
    command = _read(document, TypeAdapter(CreateAssignment))
    ensure_command_scope(state.scope, command.get("workspace_id"))
    state.run(
        lambda manager: export_assignment(
            manager.create_assignment(
                {**command, "workspace_id": state.scope},
                state.local_context,
                idempotency_key=key,
            )
        ),
        lambda client: client.accountability.create_assignment(
            state.scope,
            command,
            idempotency_key=key,
            correlation_id=state.correlation_id,
        ),
    )


@accountability_app.command("show-assignment")
def show_assignment(ctx: typer.Context, assignment_id: UUID) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_assignment(
            manager.get_assignment(state.scope, assignment_id)
        ),
        lambda client: client.accountability.get_assignment(state.scope, assignment_id),
    )


@history_app.command("show")
def show_revision(ctx: typer.Context, revision_id: UUID) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: export_revision(manager.get_revision(state.scope, revision_id)),
        lambda client: client.get_revision(state.scope, revision_id),
    )


@history_app.command("compare")
def compare_revisions(ctx: typer.Context, document: _INPUT = Path("-")) -> None:
    state = _invocation(ctx)
    request = _read(document, TypeAdapter(CompareHistory))
    state.run(
        lambda manager: export_revision_comparison(
            manager.compare_resource_revisions(
                state.scope,
                request["from_revision_id"],
                request["to_revision_id"],
                request.get("options"),
            )
        ),
        lambda client: client.compare_revisions(state.scope, request),
    )


@app.command("search")
def search(ctx: typer.Context, document: _INPUT = Path("-")) -> None:
    state = _invocation(ctx)
    request = _read(document, TypeAdapter(SearchRequest))
    state.run(
        lambda manager: export_search_page(
            manager.search_resources(
                state.scope,
                request["text"],
                request["families"],
                request.get("filters"),
                page_size=request.get("page_size"),
                cursor=request.get("cursor"),
                as_of=request.get("as_of"),
                visibility=request.get("visibility", "available"),
                include_excerpt=request.get("include_excerpt", False),
                historical=request.get("historical", False),
                context=state.local_context,
            )
        ),
        lambda client: client.search(state.scope, request),
    )


@app.command("context")
def build_context(ctx: typer.Context, document: _INPUT = Path("-")) -> None:
    state = _invocation(ctx)
    request = _read(document, TypeAdapter(ContextRequest))
    state.run(
        lambda manager: export_context_package(
            manager.build_context(state.scope, request, context=state.local_context)
        ),
        lambda client: client.context(state.scope, request),
    )


@app.command("export")
def export_package(
    ctx: typer.Context,
    document: Annotated[Path | None, typer.Option("--input", "-i")] = None,
) -> None:
    state = _invocation(ctx)
    request = (
        ExportRequest()
        if document is None
        else _read(document, TypeAdapter(ExportRequest))
    )
    state.run(
        lambda manager: export_from_scope(
            manager, state.scope, request, request.options, context=state.local_context
        ),
        lambda client: client.export_package(state.scope, request),
    )


@imports_app.command("preview")
def preview_import(ctx: typer.Context, document: _INPUT = Path("-")) -> None:
    state = _invocation(ctx)
    request = _read(document, TypeAdapter(ImportRequest))
    if request.configuration["target_workspace_id"] != state.scope:
        raise WorkManagerError(
            ErrorCode.INVALID_IMPORT_CONFIGURATION,
            "Import target must match --workspace",
        )

    def embedded(manager: WorkManager) -> dict[str, object]:
        plan = manager.preview_import(
            request.package, request.configuration, context=state.local_context
        )
        return {
            "plan_id": plan.id,
            "target_workspace_id": plan.target_workspace_id,
            "target_generation": plan.target_generation,
            "executable": plan.executable,
            "validation": plan.validation,
            "identity_mapping": plan.identity_mapping,
            "conflicts": plan.conflicts,
        }

    state.run(
        embedded,
        lambda client: client.preview_import(state.scope, request).model_dump(
            mode="json"
        ),
    )


@imports_app.command("execute")
def execute_import(
    ctx: typer.Context, document: _INPUT = Path("-"), key: _KEY = None
) -> None:
    state = _invocation(ctx)
    request = _read(document, TypeAdapter(ImportExecution))
    if request.configuration["target_workspace_id"] != state.scope:
        raise WorkManagerError(
            ErrorCode.INVALID_IMPORT_CONFIGURATION,
            "Import target must match --workspace",
        )
    state.run(
        lambda manager: manager.apply_import(
            request.package,
            request.configuration,
            request.plan_id,
            state.scope,
            request.target_generation,
            context=state.local_context,
            idempotency_key=key,
        ),
        lambda client: client.execute_import(
            state.scope,
            request,
            idempotency_key=key,
            correlation_id=state.correlation_id,
        ),
    )


@events_app.command("poll")
def poll_events(
    ctx: typer.Context,
    subscription_id: UUID,
    limit: Annotated[int | None, typer.Option(min=1, max=100)] = None,
) -> None:
    state = _invocation(ctx)
    state.run(
        lambda manager: manager.poll_event_subscription(
            state.scope, subscription_id, state.local_context, limit=limit or 50
        ),
        lambda client: client.events.poll(state.scope, subscription_id, limit=limit),
    )


@events_app.command("acknowledge")
def acknowledge_events(
    ctx: typer.Context, subscription_id: UUID, document: _INPUT = Path("-")
) -> None:
    from work_manager.interfaces.requests import AcknowledgeInput

    state = _invocation(ctx)
    value = _read(document, TypeAdapter(AcknowledgeInput))
    state.run(
        lambda manager: manager.acknowledge_event_batch(
            state.scope, subscription_id, value.acknowledgement, state.local_context
        ),
        lambda client: client.events.acknowledge(
            state.scope, subscription_id, value.acknowledgement
        ),
    )


@access_app.command("create-principal")
def create_principal(
    ctx: typer.Context, name: str, installation_admin: bool = False
) -> None:
    state = _invocation(ctx)
    with open_access_admin(state.local_database()) as access:
        state.output(
            access.create_principal(name, installation_admin=installation_admin)
        )


@access_app.command("grant")
def grant(
    ctx: typer.Context,
    principal_id: UUID,
    actor_id: UUID,
    capabilities: list[Capability],
) -> None:
    state = _invocation(ctx)
    with open_access_admin(state.local_database()) as access:
        state.output(
            access.grant_workspace(
                principal_id, state.scope, actor_id, tuple(capabilities)
            )
        )


@access_app.command("issue")
def issue_credential(ctx: typer.Context, principal_id: UUID) -> None:
    """Print the new bearer credential once to standard output."""
    state = _invocation(ctx)
    with open_access_admin(state.local_database()) as access:
        issued = access.issue_credential(principal_id)
    typer.echo(issued.token.get_secret_value())
    typer.echo(f"Credential {issued.credential.id} issued", err=True)


@access_app.command("revoke")
def revoke_credential(ctx: typer.Context, credential_id: UUID) -> None:
    state = _invocation(ctx)
    with open_access_admin(state.local_database()) as access:
        state.output(access.revoke_credential(credential_id))


@access_app.command("rotate")
def rotate_credential(ctx: typer.Context, credential_id: UUID) -> None:
    """Replace a credential and print the new bearer token once."""
    state = _invocation(ctx)
    with open_access_admin(state.local_database()) as access:
        issued = access.rotate_credential(credential_id)
    typer.echo(issued.token.get_secret_value())
    typer.echo(f"Credential {issued.credential.id} issued", err=True)


@access_app.command("revoke-grant")
def revoke_grant(ctx: typer.Context, principal_id: UUID) -> None:
    state = _invocation(ctx)
    with open_access_admin(state.local_database()) as access:
        state.output({"removed": access.revoke_workspace(principal_id, state.scope)})


@backup_app.command("create")
def backup(ctx: typer.Context, destination: Path) -> None:
    state = _invocation(ctx)
    manifest = InstallationAdmin(state.local_database()).create_backup(destination)
    state.output(manifest.model_dump(mode="json"))


@backup_app.command("inspect")
def inspect_backup(ctx: typer.Context, package: Path) -> None:
    state = _invocation(ctx)
    manifest = InstallationAdmin(state.local_database()).inspect_backup(package)
    state.output(manifest.model_dump(mode="json"))


@backup_app.command("validate")
def validate_backup(ctx: typer.Context, package: Path) -> None:
    state = _invocation(ctx)
    result = InstallationAdmin(state.local_database()).validate_backup(package)
    state.output(_RECOVERY_RESULT.dump_python(result, mode="json"))


@backup_app.command("restore")
def restore(
    ctx: typer.Context, package: Path, target: Path, confirm: bool = False
) -> None:
    state = _invocation(ctx)
    installation = InstallationAdmin(state.local_database())
    if not confirm and (
        not sys.stdin.isatty()
        or not typer.confirm("Restore the backup to the selected target?")
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_REQUEST, "Restore requires explicit confirmation"
        )
    result = installation.restore_backup(package, target)
    state.output(_RECOVERY_RESULT.dump_python(result, mode="json"))


@app.command("serve")
def serve(
    ctx: typer.Context,
    config: Annotated[Path | None, typer.Option("--config")] = None,
    host: str | None = None,
    port: int | None = None,
    web_dist: Annotated[
        Path | None, typer.Option("--web-dist", help="Serve a built web app directory.")
    ] = None,
) -> None:
    state = _invocation(ctx)
    state.local_only()
    try:
        from work_manager.interfaces.rest import create_app
    except ModuleNotFoundError:
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_INTERFACE_OPERATION,
            "Install the server extra to serve REST",
        ) from None
    settings = load_server_settings(
        config_file=config,
        overrides={
            key: value
            for key, value in {
                "database": state.database,
                "host": host,
                "port": port,
            }.items()
            if value is not None
        },
    )
    if web_dist is None:
        bundled = Path(__file__).resolve().parents[1] / "web_dist"
        if bundled.is_dir():
            web_dist = bundled
    _run_http(create_app(settings, web_dist=web_dist), settings)


def _run_http(application: "ASGIApp", settings: ServerSettings) -> None:
    try:
        import uvicorn
        from uvicorn.config import LOGGING_CONFIG
    except ModuleNotFoundError:
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_INTERFACE_OPERATION,
            "Install the server extra to serve HTTP",
        ) from None
    log_config = deepcopy(LOGGING_CONFIG)
    log_config["formatters"]["work_manager_json"] = {"format": "%(message)s"}
    log_config["handlers"]["work_manager_requests"] = {
        "class": "logging.StreamHandler",
        "formatter": "work_manager_json",
        "stream": "ext://sys.stderr",
    }
    log_config["loggers"]["work_manager.request"] = {
        "handlers": ["work_manager_requests"],
        "level": settings.log_level,
        "propagate": False,
    }
    uvicorn.run(
        application,
        host=settings.host,
        port=settings.port,
        ssl_certfile=str(settings.tls_certificate)
        if settings.tls_certificate
        else None,
        ssl_keyfile=str(settings.tls_private_key) if settings.tls_private_key else None,
        log_level=settings.log_level.lower(),
        log_config=log_config,
        proxy_headers=False,
        access_log=False,
        workers=1,
        timeout_graceful_shutdown=int(settings.request_timeout) + 5,
    )


@mcp_app.command("serve")
def serve_mcp(
    ctx: typer.Context,
    config: Annotated[Path | None, typer.Option("--config")] = None,
    transport: McpTransport = McpTransport.STDIO,
    oauth_config: Annotated[Path | None, typer.Option("--oauth-config")] = None,
) -> None:
    """Serve the curated MCP tools over stdio or OAuth-protected HTTP."""
    state = _invocation(ctx)
    state.local_only()
    settings = load_server_settings(
        config_file=config,
        overrides={} if state.database is None else {"database": state.database},
    )
    if transport is McpTransport.HTTP:
        if oauth_config is None or settings.tls_certificate is None:
            raise WorkManagerError(
                ErrorCode.INVALID_SERVER_CONFIGURATION,
                "Streamable HTTP requires --oauth-config and a TLS certificate and key",
            )
        try:
            from work_manager.interfaces.mcp_http import (
                create_http_app,
                load_oauth_settings,
            )
        except ModuleNotFoundError:
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_INTERFACE_OPERATION,
                "Install the mcp extra to serve MCP",
            ) from None
        client_id = os.environ.get("WORK_MANAGER_MCP_INTROSPECTION_CLIENT_ID", "")
        secret = SecretStr(
            os.environ.get("WORK_MANAGER_MCP_INTROSPECTION_CLIENT_SECRET", "")
        )
        _run_http(
            create_http_app(
                settings, load_oauth_settings(oauth_config), client_id, secret
            ),
            settings,
        )
        return
    if oauth_config is not None:
        raise WorkManagerError(
            ErrorCode.INVALID_SERVER_CONFIGURATION,
            "OAuth configuration requires Streamable HTTP",
        )
    credential = os.environ.get("WORK_MANAGER_CREDENTIAL")
    if not credential:
        raise WorkManagerError(
            ErrorCode.AUTHENTICATION_REQUIRED, "Set WORK_MANAGER_CREDENTIAL"
        )
    try:
        import anyio

        from work_manager.interfaces.mcp import serve_stdio
    except ModuleNotFoundError:
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_INTERFACE_OPERATION,
            "Install the mcp extra to serve MCP",
        ) from None
    anyio.run(serve_stdio, settings, credential)


def main() -> None:
    try:
        app()
    except RemoteError as exc:
        typer.echo(
            json.dumps(
                {
                    "error": {
                        "code": exc.code,
                        "message": str(exc),
                        "details": exc.details,
                        "request_id": exc.request_id,
                        "retryable": exc.retryable,
                    }
                }
            ),
            err=True,
        )
        raise SystemExit(_exit_status(exc.status_code)) from None
    except WorkManagerError as exc:
        typer.echo(json.dumps(public_error(exc, new_id())), err=True)
        raise SystemExit(_exit_status(error_status(exc))) from None


def _exit_status(status: int) -> int:
    if status in (401, 403):
        return 3
    if status in (409, 412, 428):
        return 4
    if 400 <= status < 500:
        return 2
    return 1
