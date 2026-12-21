"""Record release operations, schema resources, storage and tests from the checkout."""

import argparse
import ast
import json
from importlib import import_module
from inspect import getmembers, getsourcefile, getsourcelines, isfunction, unwrap
from pathlib import Path
from typing import cast

from alembic.script import ScriptDirectory
from fastapi.routing import APIRoute
from typer import Typer

from work_manager import AccessAdmin, InstallationAdmin, WorkManager
from work_manager.client import WorkManagerClient
from work_manager.interfaces.cli import app
from work_manager.interfaces.mcp import _CATALOG  # pyright: ignore[reportPrivateUsage]
from work_manager.interfaces.rest import VERSIONED_ROUTERS, create_app
from work_manager.interfaces.rest_client import RESTOperations
from work_manager.interfaces.settings import ServerSettings
from work_manager.persistence.database import migration_config
from work_manager.persistence.models import Base

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "work_manager"


def location(value: object) -> dict[str, str | int]:
    if not isfunction(value):
        raise TypeError(f"Expected a Python operation, received {type(value).__name__}")
    value = unwrap(value)
    if not isfunction(value):
        raise TypeError("A public operation must wrap a Python function")
    path = getsourcefile(value)
    if path is None:
        raise TypeError(f"No Python source for {value!r}")
    _, line = getsourcelines(value)
    return {"file": Path(path).resolve().relative_to(ROOT).as_posix(), "line": line}


def operations(cls: type[object]) -> dict[str, dict[str, str | int]]:
    return {
        name: location(value)
        for name, value in getmembers(cls, isfunction)
        if not name.startswith("_")
    }


def route_inventory() -> list[dict[str, object]]:
    server = create_app()
    routers = (server, *VERSIONED_ROUTERS)
    records: list[dict[str, object]] = []
    for router in routers:
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue
            records.append(
                {
                    "operation_id": route.operation_id,
                    "methods": sorted(route.methods or ()),
                    "path": route.path if router is server else f"/api/v1{route.path}",
                    **location(route.endpoint),
                }
            )
    return sorted(records, key=lambda row: str(row["operation_id"]))


def cli_inventory(group: Typer, prefix: str = "") -> dict[str, dict[str, str | int]]:
    entries: dict[str, dict[str, str | int]] = {}
    for command in group.registered_commands:
        callback = command.callback
        if callback is not None:
            name = command.name or callback.__name__.replace("_", "-")
            entries[f"{prefix}{name}"] = location(callback)
    for commands in group.registered_groups:
        if commands.name is not None and commands.typer_instance is not None:
            entries.update(
                cli_inventory(commands.typer_instance, prefix + commands.name + " ")
            )
    return entries


def mcp_modules(root: Path) -> list[str]:
    modules: list[str] = []
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        if parts[0].startswith("mcp"):
            modules.append(".".join(parts).removesuffix(".__init__"))
    return modules


def mcp_inventory() -> dict[str, dict[str, object]]:
    handlers: dict[str, object] = {}
    for module_name in mcp_modules(SOURCE / "interfaces"):
        module = import_module(f"work_manager.interfaces.{module_name}")
        for name, function in getmembers(module, isfunction):
            if function.__module__ == module.__name__:
                handlers[name] = function
    tools: dict[str, dict[str, object]] = {}
    for registration in _CATALOG:
        tool = registration.tool
        tools[tool.name] = {
            "read_only": tool.annotations.readOnlyHint if tool.annotations else None,
            **location(handlers[tool.name]),
        }
    return tools


def source_inventory(root: Path, mode: str) -> list[dict[str, str | int]]:
    records: list[dict[str, str | int]] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            domain_type = isinstance(node, ast.ClassDef) and mode == "domain"
            automated_test = (
                isinstance(node, ast.FunctionDef)
                and mode == "test"
                and node.name.startswith("test_")
            )
            if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and (
                domain_type or automated_test
            ):
                records.append(
                    {
                        "name": node.name,
                        "file": path.relative_to(ROOT).as_posix(),
                        "line": node.lineno,
                    }
                )
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    schema = json.loads((ROOT / "work-manager.schema.json").read_bytes())
    scripts = ScriptDirectory.from_config(migration_config())
    fields = cast(dict[str, object], ServerSettings.model_fields)
    inventory = {
        "logical_schema_exports": sorted(schema["properties"]),
        "logical_schema_definitions": sorted(schema["$defs"]),
        "domain_declarations": source_inventory(SOURCE / "core", "domain"),
        "application_operations": operations(WorkManager),
        "local_access_administration": operations(AccessAdmin),
        "installation_administration": operations(InstallationAdmin),
        "persistence_tables": {
            table.name: list(table.columns.keys())
            for table in Base.metadata.sorted_tables
        },
        "migrations": [
            {
                "revision": item.revision,
                "preceding_revision": item.down_revision,
                "file": Path(item.path).resolve().relative_to(ROOT).as_posix(),
            }
            for item in reversed(list(scripts.walk_revisions()))
        ],
        "rest_operations": route_inventory(),
        "mcp_tools": mcp_inventory(),
        "cli_commands": cli_inventory(app),
        "typed_client_operations": operations(WorkManagerClient),
        "generated_rest_client_operations": operations(RESTOperations),
        "server_configuration": sorted(fields),
        "automated_test_functions": source_inventory(ROOT / "tests", "test"),
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(inventory, stream, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
