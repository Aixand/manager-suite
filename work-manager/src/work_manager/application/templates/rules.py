import re
from collections import defaultdict, deque
from dataclasses import replace
from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from pydantic import Field, TypeAdapter, ValidationError

from work_manager.application.common import canonical, require_defaults
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.outcomes.validation import CreateCriterion
from work_manager.application.planning.mutations import proposed_planning
from work_manager.application.planning.validation import PlanningPatch
from work_manager.application.ports import (
    WorkItemStore,
    WorkspaceItemStore,
)
from work_manager.application.templates.models import (
    MAX_TEMPLATE_BYTES,
    MAX_TEMPLATE_CRITERIA,
    MAX_TEMPLATE_DEPTH,
    ParameterInput,
    ParameterKind,
    TemplateCriterion,
    TemplateDefinition,
    TemplateNode,
    TemplateNodeDefinition,
    TemplateParameter,
    TemplateSpecification,
)
from work_manager.application.validation import Name, PriorityInput, Text, Timestamp
from work_manager.core.dependency_graph import find_cycle
from work_manager.core.outcome_documents import structured_document
from work_manager.core.relationships import RELATIONSHIP_SEMANTICS, RelationshipKind
from work_manager.core.shared import JsonObject, JsonValue

_PLACEHOLDER = re.compile(r"\{\{\s*([a-z][a-z0-9_-]{0,63})\s*\}\}")
_PLANNING = TypeAdapter(PlanningPatch)
_NODE = TypeAdapter(TemplateNode)
_CRITERION = TypeAdapter(CreateCriterion)
_TYPE = {
    "string": TypeAdapter(Annotated[Text, Field(strict=True, max_length=16_384)]),
    "integer": TypeAdapter(
        Annotated[int, Field(strict=True, ge=-(2**63), le=2**63 - 1)]
    ),
    "boolean": TypeAdapter(Annotated[bool, Field(strict=True)]),
    "priority": TypeAdapter(PriorityInput),
    "datetime": TypeAdapter(Timestamp),
}
_PLANNING_TYPES: dict[str, ParameterKind] = {
    "priority": "priority",
    "estimated_minutes": "integer",
    "due_at": "datetime",
    "planned_start_at": "datetime",
    "planned_end_at": "datetime",
}
_PRIVATE_METADATA = frozenset(
    {
        "apikey",
        "accesstoken",
        "refreshtoken",
        "credential",
        "credentials",
        "password",
        "privatekey",
        "secret",
        "secrets",
        "token",
        "authorization",
    }
)


def portable_metadata(data: JsonObject, keys: frozenset[str]) -> JsonObject:
    def clean(value: JsonValue) -> JsonValue:
        if isinstance(value, dict):
            return {
                key: clean(item)
                for key, item in value.items()
                if re.sub("[^a-z0-9]", "", key.casefold()) not in _PRIVATE_METADATA
            }
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    allowed = clean({key: value for key, value in data.items() if key in keys})
    return allowed if isinstance(allowed, dict) else {}


def bounded_payload(data: object, maximum: int, error: ErrorCode) -> JsonObject:
    try:
        document = structured_document(data)
        size = len(canonical(document).encode("utf-8"))
    except (TypeError, ValueError, RecursionError, UnicodeError) as exc:
        raise WorkManagerError(
            error, "Payload must be bounded and serializable"
        ) from exc
    if size > maximum:
        raise WorkManagerError(
            error, "Payload exceeds its byte limit", {"maximum_bytes": maximum}
        )
    return document


def parameter(kind: ParameterKind, value: object) -> ParameterInput:
    try:
        return _TYPE[kind].validate_python(value)
    except (ValidationError, ValueError) as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_TEMPLATE_PARAMETER, "A parameter has an invalid value"
        ) from exc


def _text_fields(node: TemplateNodeDefinition) -> list[str]:
    fields = [
        node["title"],
        node.get("description", ""),
        node.get("intent") or "",
        node.get("expected_outcome") or "",
    ]
    for criterion in node.get("criteria", []):
        fields.extend((criterion["title"], criterion.get("description", "")))
    return fields


def _validate_placeholders(
    value: str, parameters: dict[str, TemplateParameter]
) -> None:
    remainder = _PLACEHOLDER.sub("", value)
    if "{{" in remainder or "}}" in remainder:
        raise WorkManagerError(
            ErrorCode.INVALID_TEMPLATE_DEFINITION,
            "Only simple parameter placeholders are supported",
        )
    for match in _PLACEHOLDER.finditer(value):
        if match.group(1) not in parameters:
            raise WorkManagerError(
                ErrorCode.UNKNOWN_TEMPLATE_PARAMETER,
                "A placeholder uses an undeclared parameter",
            )


def _validate_binding(
    parameters: dict[str, TemplateParameter], key: str, kind: ParameterKind
) -> None:
    source = parameters.get(key)
    if source is None:
        raise WorkManagerError(
            ErrorCode.UNKNOWN_TEMPLATE_PARAMETER,
            "A binding uses an undeclared parameter",
        )
    if source["type"] != kind:
        raise WorkManagerError(
            ErrorCode.INVALID_TEMPLATE_PARAMETER,
            "A binding requires a matching parameter type",
        )


def definition_from_spec(spec: TemplateSpecification) -> TemplateDefinition:
    bounded_payload(spec, MAX_TEMPLATE_BYTES, ErrorCode.TEMPLATE_LIMIT_EXCEEDED)
    if ("nodes" in spec) == ("definition" in spec):
        raise WorkManagerError(
            ErrorCode.INVALID_TEMPLATE_DEFINITION,
            "Provide either one definition or a node hierarchy",
        )
    nodes = (
        spec["nodes"]
        if "nodes" in spec
        else [
            cast(
                TemplateNode, {**spec.get("definition", {"title": ""}), "key": "root"}
            ),
        ]
    )
    indexed = {value["key"]: value for value in nodes}
    if len(indexed) != len(nodes):
        raise WorkManagerError(
            ErrorCode.INVALID_TEMPLATE_DEFINITION, "Template node keys must be unique"
        )
    if sum(len(node.get("criteria", [])) for node in nodes) > MAX_TEMPLATE_CRITERIA:
        raise WorkManagerError(
            ErrorCode.TEMPLATE_LIMIT_EXCEEDED,
            "The template has too many acceptance criteria",
        )
    parents: dict[str, list[str]] = {}
    children: defaultdict[str, list[str]] = defaultdict(list)
    for key, node in indexed.items():
        parent = node.get("parent_key")
        if parent is not None:
            if parent not in indexed:
                raise WorkManagerError(
                    ErrorCode.UNRESOLVED_RESOURCE_REFERENCE,
                    "A template parent is unavailable",
                )
            parents[key] = [parent]
            children[parent].append(key)
    if find_cycle(parents):
        raise WorkManagerError(
            ErrorCode.TEMPLATE_HIERARCHY_CYCLE,
            "The template hierarchy contains a cycle",
        )
    roots = indexed.keys() - parents.keys()
    if len(roots) != 1:
        raise WorkManagerError(
            ErrorCode.INVALID_TEMPLATE_DEFINITION,
            "A template must have one structural root",
        )
    ordered: list[TemplateNode] = []
    remaining = deque([(next(iter(roots)), 0)])
    while remaining:
        key, depth = remaining.popleft()
        if depth > MAX_TEMPLATE_DEPTH:
            raise WorkManagerError(
                ErrorCode.TEMPLATE_LIMIT_EXCEEDED,
                "Template hierarchy exceeds the depth limit",
            )
        ordered.append(indexed[key])
        remaining.extend((child, depth + 1) for child in children[key])

    relationships = tuple(spec.get("relationships", []))
    links: set[tuple[str, str, RelationshipKind]] = set()
    dependencies: defaultdict[str, list[str]] = defaultdict(list)
    for link in relationships:
        source, target, kind = (
            link["source_key"],
            link["target_key"],
            RelationshipKind(link["kind"]),
        )
        if source not in indexed or target not in indexed or source == target:
            raise WorkManagerError(
                ErrorCode.INVALID_RELATIONSHIP_REMAP,
                "Template relationships need distinct local endpoints",
            )
        endpoints = (
            tuple(sorted((source, target)))
            if RELATIONSHIP_SEMANTICS[kind].symmetric
            else (source, target)
        )
        key = (endpoints[0], endpoints[1], kind)
        if key in links:
            raise WorkManagerError(
                ErrorCode.INVALID_TEMPLATE_DEFINITION,
                "A template relationship is repeated",
            )
        links.add(key)
        if kind is RelationshipKind.DEPENDS_ON:
            dependencies[source].append(target)
    if find_cycle(dependencies):
        raise WorkManagerError(
            ErrorCode.TEMPLATE_DEPENDENCY_CYCLE, "Template dependencies contain a cycle"
        )

    terms = tuple(spec.get("parameters", []))
    parameters = {value["key"]: value for value in terms}
    if len(parameters) != len(terms):
        raise WorkManagerError(
            ErrorCode.INVALID_TEMPLATE_PARAMETER,
            "Template parameter keys must be unique",
        )
    for value in terms:
        if "default" in value:
            parameter(value["type"], value["default"])
    for node in ordered:
        if not node.get("literal_text", False):
            for text in _text_fields(node):
                _validate_placeholders(text, parameters)
        for field, source in node.get("bindings", {}).items():
            if isinstance(source, str):
                _validate_binding(parameters, source, _PLANNING_TYPES[field])
        for criterion in node.get("criteria", []):
            if "required_parameter" in criterion:
                _validate_binding(
                    parameters, criterion["required_parameter"], "boolean"
                )
        if "planning" in node:
            proposed_planning(None, node["planning"])
    return TemplateDefinition(tuple(ordered), terms, relationships)


def validate_template_types(
    repo: WorkItemStore, scope: UUID, definition: TemplateDefinition
) -> None:
    for node in definition.nodes:
        type_id = node.get("type_id")
        if type_id is None:
            continue
        work_type = repo.get_work_type(scope, type_id)
        if work_type is None or not work_type.active:
            raise WorkManagerError(
                ErrorCode.UNRESOLVED_RESOURCE_REFERENCE,
                "The template work type is unavailable",
            )


def bound_parameters(
    definition: TemplateDefinition, supplied: dict[str, ParameterInput]
) -> dict[str, ParameterInput]:
    bounded_payload(supplied, MAX_TEMPLATE_BYTES, ErrorCode.TEMPLATE_LIMIT_EXCEEDED)
    declared = {value["key"]: value for value in definition.parameters}
    if supplied.keys() - declared.keys():
        raise WorkManagerError(
            ErrorCode.UNKNOWN_TEMPLATE_PARAMETER, "Unexpected template parameter"
        )
    resolved: dict[str, ParameterInput] = {}
    for key, spec in declared.items():
        if key in supplied:
            resolved[key] = parameter(spec["type"], supplied[key])
        elif "default" in spec:
            resolved[key] = parameter(spec["type"], spec["default"])
        elif spec.get("required", False):
            raise WorkManagerError(
                ErrorCode.TEMPLATE_PARAMETER_REQUIRED,
                "A required template parameter is missing",
                {"key": key},
            )
    return resolved


def _render_node(
    original: TemplateNode,
    values: dict[str, ParameterInput],
) -> TemplateNode:
    def bound(key: str) -> ParameterInput:
        if key not in values:
            raise WorkManagerError(
                ErrorCode.TEMPLATE_PARAMETER_REQUIRED,
                "A parameter used by the template is missing",
                {"key": key},
            )
        return values[key]

    def text(value: str) -> str:
        def display(match: re.Match[str]) -> str:
            entry = bound(match.group(1))
            if isinstance(entry, bool):
                return "true" if entry else "false"
            if isinstance(entry, datetime):
                return entry.isoformat()
            return str(entry)

        return (
            value
            if original.get("literal_text", False)
            else _PLACEHOLDER.sub(display, value)
        )

    result = original.copy()
    result.pop("bindings", None)
    result["title"] = TypeAdapter(Name).validate_python(text(original["title"]))
    if "description" in original:
        result["description"] = text(original["description"])
    if (intent := original.get("intent")) is not None:
        result["intent"] = text(intent)
    if (expected := original.get("expected_outcome")) is not None:
        result["expected_outcome"] = text(expected)
    if bindings := original.get("bindings"):
        patch = {
            **original.get("planning", {}),
            **{
                name: bound(key)
                for name, key in bindings.items()
                if isinstance(key, str)
            },
        }
        result["planning"] = _PLANNING.validate_python(patch)
    if "planning" in result:
        proposed_planning(None, result["planning"])
    criteria: list[TemplateCriterion] = []
    for source in original.get("criteria", []):
        criterion = source.copy()
        key = criterion.pop("required_parameter", None)
        criterion["title"] = text(criterion["title"])
        if "description" in criterion:
            criterion["description"] = text(criterion["description"])
        if key is not None:
            criterion["required"] = bool(bound(key))
        criteria.append(cast(TemplateCriterion, _CRITERION.validate_python(criterion)))
    if criteria:
        result["criteria"] = criteria
    return _NODE.validate_python(result)


def render_definition(
    repo: WorkspaceItemStore,
    scope: UUID,
    definition: TemplateDefinition,
    values: dict[str, ParameterInput],
) -> TemplateDefinition:
    try:
        nodes = tuple(_render_node(node, values) for node in definition.nodes)
    except ValidationError as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_TEMPLATE_PARAMETER, "A rendered definition is invalid"
        ) from exc
    validate_template_types(repo, scope, definition)
    defaults = require_defaults(repo, scope)
    if any("type_id" not in node for node in nodes):
        default_type = repo.get_work_type(scope, defaults.work_type_id)
        if default_type is None or not default_type.active:
            raise WorkManagerError(
                ErrorCode.UNRESOLVED_RESOURCE_REFERENCE,
                "The default work type is unavailable",
            )
        for node in nodes:
            node.setdefault("type_id", default_type.id)
    bounded_payload(
        {"nodes": list(nodes)}, MAX_TEMPLATE_BYTES, ErrorCode.TEMPLATE_LIMIT_EXCEEDED
    )
    return replace(definition, nodes=nodes)
