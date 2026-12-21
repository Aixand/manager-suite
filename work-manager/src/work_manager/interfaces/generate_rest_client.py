"""Generate typed SDK methods from the registered REST routes."""

import re
from dataclasses import dataclass
from types import UnionType
from typing import Annotated, Literal, NotRequired, Union, cast, get_args, get_origin

from fastapi.routing import APIRoute
from pydantic import BaseModel
from typing_extensions import TypeAliasType, TypedDict

from work_manager.interfaces.rest import API_VERSION, VERSIONED_ROUTERS, create_app
from work_manager.interfaces.settings import ServerSettings

_PREFIX = f"/api/{API_VERSION}"


class ParameterSchema(TypedDict, total=False):
    type: str
    format: str
    anyOf: list["ParameterSchema"]
    enum: list[str]
    default: str | int | bool | None


_LocatedParameter = TypedDict(
    "_LocatedParameter",
    {
        "in": Literal["query", "path", "header"],
        "name": str,
        "schema": ParameterSchema,
        "required": NotRequired[bool],
    },
)


class OperationDocument(TypedDict):
    operationId: str
    parameters: NotRequired[list[_LocatedParameter]]


class OpenAPI(TypedDict):
    paths: dict[str, dict[str, OperationDocument]]


_HEADERS = {
    "if-match": "expected_version",
    "idempotency-key": "idempotency_key",
    "x-correlation-id": "correlation_id",
    "x-change-reason": "change_reason",
}
_SCALARS = {
    "string": "str",
    "integer": "int",
    "boolean": "bool",
    "number": "float",
    "null": "None",
}


def _parameter_type(document: ParameterSchema) -> str:
    if "anyOf" in document:
        return " | ".join(_parameter_type(kind) for kind in document["anyOf"])
    if "enum" in document:
        return "Literal[" + ", ".join(repr(value) for value in document["enum"]) + "]"
    if document.get("format") == "uuid":
        return "UUID"
    kind = document.get("type")
    if kind is None or kind not in _SCALARS:
        raise ValueError(f"Unsupported REST parameter schema {document}")
    return _SCALARS[kind]


@dataclass(frozen=True, slots=True)
class RestRoute:
    path: str
    method: str
    route: APIRoute
    document: OperationDocument


def _routes() -> list[RestRoute]:
    app = create_app(ServerSettings())
    document = cast(OpenAPI, app.openapi())
    registered = [
        ("", route)
        for route in app.routes
        if isinstance(route, APIRoute) and not route.path.startswith(_PREFIX + "/")
    ]
    registered.extend(
        (_PREFIX, route)
        for router in VERSIONED_ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute)
    )
    routes = [
        RestRoute(
            prefix + route.path,
            method,
            route,
            document["paths"][prefix + route.path][method.lower()],
        )
        for prefix, route in registered
        for method in sorted(route.methods or ())
    ]
    published = {
        item["operationId"]
        for operations in document["paths"].values()
        for item in operations.values()
    }
    observed = {point.document["operationId"] for point in routes}
    if observed != published or len(observed) != len(routes):
        raise ValueError(
            "Every published operation must match one registered REST route"
        )
    return sorted(routes, key=lambda row: row.document["operationId"])


class ClientSource:
    def __init__(self) -> None:
        self.imports: set[tuple[str, str]] = set()
        self.adapters: dict[str, str] = {}

    def annotation(self, value: object) -> str:
        origin: object = get_origin(value)
        args: tuple[object, ...] = get_args(value)
        if origin is Annotated:
            return self.annotation(args[0])
        if origin is Union or origin is UnionType:
            return " | ".join(self.annotation(arg) for arg in args)
        if origin is Literal:
            return "Literal[" + ", ".join(repr(arg) for arg in args) + "]"
        if origin is not None:
            base = self.annotation(origin)
            return base + "[" + ", ".join(self.annotation(arg) for arg in args) + "]"
        if value is None or value is type(None):
            return "None"
        if value is Ellipsis:
            return "..."
        if isinstance(value, TypeAliasType):
            return self.reference(value.__module__ or "", value.__name__)
        if not isinstance(value, type):
            raise ValueError(f"Unsupported annotation {value!r}")
        if issubclass(value, BaseModel):
            metadata = value.__pydantic_generic_metadata__
            generic = metadata["origin"]
            if generic is not None:
                arguments = ", ".join(self.annotation(arg) for arg in metadata["args"])
                return f"{self.annotation(generic)}[{arguments}]"
        return self.reference(value.__module__, value.__qualname__)

    def reference(self, module: str, name: str) -> str:
        if module == "builtins" or module == "uuid" and name == "UUID":
            return name
        if not module.startswith("work_manager.") or ".rest" in module:
            raise ValueError(
                f"SDK contract {module}.{name} must be transport independent"
            )
        parent, _, leaf = module.rpartition(".")
        alias = "schema" if module == "work_manager.schema" else leaf
        if parent.startswith("work_manager.application."):
            feature = parent.rsplit(".", 1)[1]
            # Several capabilities own a module named validation, queries or models.
            alias = feature + "_" + leaf
            leaf = f"{leaf} as {alias}"
        self.imports.add((parent, leaf))
        return f"{alias}.{name}"

    def adapter(self, annotation: str) -> str:
        if annotation not in self.adapters:
            segments = re.findall(r"[\w.]+", annotation)
            base = "_" + "_".join(
                value.rsplit(".", 1)[-1].upper() for value in segments
            )
            if len(base) > 60:
                base = "_" + segments[0].rsplit(".", 1)[-1].upper() + "_UNION"
            name = base
            if name in self.adapters.values():
                name = f"{base}_{len(self.adapters) + 1}"
            self.adapters[annotation] = name
        return self.adapters[annotation]

    def method(self, point: RestRoute) -> str:
        parameters = point.document.get("parameters", [])
        positional: list[str] = []
        keywords: list[str] = []
        query: list[str] = []
        options: list[str] = []
        path = point.path.removeprefix(_PREFIX)
        for parameter in parameters:
            name, schema = parameter["name"], parameter["schema"]
            category = parameter["in"]
            if category == "path":
                positional.append(f"{name}: {_parameter_type(schema)}")
                path = path.replace("{" + name + "}", "{path_segment(" + name + ")}")
            elif category == "query":
                annotation = _parameter_type(schema)
                default = (
                    "" if parameter.get("required") else f" = {schema.get('default')!r}"
                )
                if default == " = None" and "None" not in annotation.split(" | "):
                    annotation += " | None"
                keywords.append(f"{name}: {annotation}{default}")
                query.append(f"{name!r}: {name}")
            elif category == "header":
                keyword = _HEADERS[name.lower()]
                annotation = "int" if keyword == "expected_version" else "str"
                keywords.append(f"{keyword}: {annotation} | None = None")
                options.append(f"{keyword}={keyword}")

        if not point.route.response_model:
            raise ValueError(f"{point.document['operationId']} has no typed response")
        response = self.annotation(point.route.response_model)
        output = self.adapter(response)
        body = point.route.dependant.body_params
        if len(body) > 1:
            raise ValueError(
                f"{point.document['operationId']} needs an explicit body model"
            )
        if body:
            field = body[0]
            input_type = self.annotation(field.field_info.annotation)
            argument = field.name
            required = field.field_info.is_required()
            default = "" if required else " = None"
            if not required and "None" not in input_type.split(" | "):
                input_type += " | None"
            keywords.insert(0, f"{argument}: {input_type}{default}")
            dumped = (
                f"request_document({self.adapter(input_type)}, {argument}, "
                "exclude_unset=True)"
            )
            options.insert(
                0,
                f"document={dumped}"
                if required
                else f"document={dumped} if {argument} is not None else None",
            )
        if query:
            options.insert(0, "params=query_params({" + ", ".join(query) + "})")
        if point.path.startswith(_PREFIX):
            path = path.removeprefix("/")
        path_expression = ("f" if "{" in path else "") + repr(path)
        name = point.document["operationId"]
        arguments = ["self", *positional, *(["*", *keywords] if keywords else [])]
        declaration = ",\n".join("        " + signature for signature in arguments)
        invocation = [repr(point.method), path_expression, output, *options]
        call = "\n".join("            " + parameter + "," for parameter in invocation)
        return (
            f"    def {name}(\n{declaration},\n    ) -> {response}:\n"
            f"        return self._transport.send(\n{call}\n        )"
        )

    def render(self) -> str:
        methods = "\n\n".join(self.method(point) for point in _routes())
        imports = "\n".join(
            f"from {owner} import {name}" for owner, name in sorted(self.imports)
        )
        adapters = "\n".join(
            f"{name} = TypeAdapter({annotation})"
            for annotation, name in self.adapters.items()
        )
        return (
            '"""Typed REST bindings generated by generate_rest_client."""\n\n'
            "from typing import Literal\n"
            "from uuid import UUID\n\n"
            "from pydantic import TypeAdapter\n\n"
            f"{imports}\n"
            "from work_manager.interfaces.client_transport import (\n"
            "    Transport, path_segment, query_params, request_document,\n"
            ")\n\n"
            f"{adapters}\n\n\n"
            "class RESTOperations:\n"
            '    """Methods match the published operation IDs."""\n\n'
            "    def __init__(self, transport: Transport) -> None:\n"
            "        self._transport = transport\n\n"
            f"{methods}"
        )


def main() -> None:
    print(ClientSource().render())


if __name__ == "__main__":
    main()
