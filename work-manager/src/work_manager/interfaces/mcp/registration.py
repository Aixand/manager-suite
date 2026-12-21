"""Validate and register explicitly selected operations for MCP."""

import json
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import Annotated, NotRequired, Protocol, TypeVar, cast
from uuid import UUID

from mcp import types
from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.access import Capability, RequestContext
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.validation import Identifier, Text
from work_manager.core.shared import JsonObject
from work_manager.interfaces.contracts import CORRELATION_PATTERN
from work_manager.interfaces.execution import (
    AuthorizedApplication,
    VerifiedOAuthIdentity,
)
from work_manager.interfaces.settings import ServerSettings

_STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
InputT = TypeVar("InputT", bound="Scope")
OutputT = TypeVar("OutputT")
Credential = str | VerifiedOAuthIdentity
ToolContent = tuple[list[types.ContentBlock], JsonObject]


@with_config(_STRICT)
class Scope(TypedDict):
    workspace_id: Identifier
    correlation_id: NotRequired[Annotated[Text, Field(pattern=CORRELATION_PATTERN)]]
    reason: NotRequired[Annotated[Text, Field(max_length=4000)]]


@dataclass(frozen=True, slots=True)
class _ToolWorkspace:
    application: AuthorizedApplication
    credential: Credential = field(repr=False)
    request: RequestContext
    writable: bool

    @contextmanager
    def workspace(
        self,
        token: Credential,
        workspace_id: UUID,
        required: frozenset[Capability],
        request: RequestContext,
        *,
        write: bool = False,
        deadline: float | None = None,
    ) -> Generator[AuthorizedApplication, None, None]:
        if (
            workspace_id != self.application.grant.workspace_id
            or token != self.credential
            or request != self.request
            or write != self.writable
            or deadline is not None
        ):
            raise WorkManagerError(ErrorCode.INTERNAL_ERROR, "Tool scope changed")
        self.application.require(*required)
        yield self.application


class WorkspaceGateway(Protocol):
    def workspace(
        self,
        token: Credential,
        workspace_id: UUID,
        required: frozenset[Capability],
        request: RequestContext,
        *,
        write: bool = False,
        deadline: float | None = None,
    ) -> AbstractContextManager[AuthorizedApplication]: ...


@dataclass(frozen=True, slots=True)
class Runtime:
    gateway: WorkspaceGateway
    settings: ServerSettings

    def page_size(self, selected: int | None = None) -> int:
        maximum = self.settings.maximum_page_size
        if selected is None:
            return min(50, maximum)
        if not 1 <= selected <= maximum:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Page exceeds the server limit",
                {"limit": maximum},
            )
        return selected


@dataclass(frozen=True, slots=True)
class Registration:
    tool: types.Tool
    execute: Callable[
        [Runtime, Credential, UUID, dict[str, object], float], ToolContent
    ]


def result_size(result: types.CallToolResult) -> int:
    return len(result.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8"))


def register_tool(
    operation: Callable[[Runtime, Credential, RequestContext, InputT], OutputT],
    input_type: type[InputT],
    output_type: type[OutputT] | TypeAdapter[OutputT],
    description: str,
    *,
    write: bool = False,
    destructive: bool | None = None,
) -> Registration:
    input_model = TypeAdapter(input_type)
    output_model = (
        output_type
        if isinstance(output_type, TypeAdapter)
        else TypeAdapter(output_type)
    )
    output_schema = output_model.json_schema(mode="serialization")
    output_schema.setdefault("type", "object")
    tool = types.Tool(
        name=operation.__name__,
        description=description,
        inputSchema=input_model.json_schema(),
        outputSchema=output_schema,
        annotations=types.ToolAnnotations(
            readOnlyHint=not write,
            destructiveHint=write if destructive is None else destructive,
            idempotentHint=not write,
            openWorldHint=False,
        ),
    )

    def execute(
        runtime: Runtime,
        token: Credential,
        request_id: UUID,
        arguments: dict[str, object],
        deadline: float,
    ) -> ToolContent:
        data = input_model.validate_python(arguments)
        context = RequestContext(
            request_id, data.get("correlation_id"), data.get("reason")
        )
        with runtime.gateway.workspace(
            token,
            data["workspace_id"],
            frozenset(),
            context,
            write=write,
            deadline=deadline,
        ) as authorized:
            scoped = Runtime(
                _ToolWorkspace(authorized, token, context, write), runtime.settings
            )
            result = operation(scoped, token, context, data)
            encoded: object = output_model.dump_python(result, mode="json")
            if not isinstance(encoded, dict):
                raise WorkManagerError(
                    ErrorCode.INTERNAL_ERROR, "Tool response must be an object"
                )
            content = cast(JsonObject, encoded)
            blocks: list[types.ContentBlock] = [
                types.TextContent(
                    type="text",
                    text=json.dumps(content, ensure_ascii=False, separators=(",", ":")),
                )
            ]
            maximum = runtime.settings.maximum_mcp_response_bytes
            response = types.CallToolResult(
                content=blocks, structuredContent=content, isError=False
            )
            if result_size(response) > maximum:
                raise WorkManagerError(
                    ErrorCode.RESPONSE_LIMIT_EXCEEDED,
                    "Tool response exceeds the configured byte limit",
                    {"limit": maximum},
                )
            # The SDK validates the structured output for this return form.
            return blocks, content

    return Registration(tool, execute)
