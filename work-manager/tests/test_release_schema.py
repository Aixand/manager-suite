"""Compare documented JSON Schema with actual resource and portability exports."""

import json
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError
from jsonschema.protocols import Validator
from pydantic import TypeAdapter

from work_manager import open_work_manager
from work_manager import schema as public_schema
from work_manager.application import (
    export_activity,
    export_actor,
    export_work_item,
    export_workspace,
)
from work_manager.application.portability.codec import serialize_package
from work_manager.application.portability.export import ExportConfiguration
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind
from work_manager.schema import work_manager_export_adapter

LOGICAL_SCHEMA = Path(__file__).resolve().parents[1] / "work-manager.schema.json"


def validate_document(schema: JsonObject, document: JsonValue) -> None:
    validator = cast(
        Validator, Draft202012Validator(schema, format_checker=FormatChecker())
    )
    validator.validate(document)


def test_release_logical_schema_matches_canonical_exports(tmp_path: Path) -> None:
    schema = json.loads(LOGICAL_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    generated = work_manager_export_adapter.json_schema()
    Draft202012Validator.check_schema(generated)
    assert set(schema["required"]) == set(generated["required"])
    assert set(schema["properties"]) == set(generated["properties"])
    assert set(schema["$defs"]["ResourceRef"]["properties"]["kind"]["enum"]) == {
        item.value for item in ResourceKind
    }

    with open_work_manager(tmp_path / "schema.sqlite3") as manager:
        defaults = manager.initialize_storage().defaults
        scope = defaults.workspace_id
        work = manager.create_work_item({"title": "Qualified work"})
        manager.create_child_work_item(scope, work.id, {"title": "Qualified child"})
        actor = manager.get_actor(scope, defaults.system_actor_id)

        logical: JsonObject = json.loads(
            json.dumps(
                {
                    "schema_version": "0.1.0",
                    "workspaces": [export_workspace(manager.get_workspace(scope))],
                    "actors": [export_actor(actor)],
                    "work_items": [export_work_item(work)],
                    "activity_events": [
                        export_activity(event)
                        for event in manager.list_activity(scope).items
                    ],
                }
            )
        )
        validate_document(schema, logical)
        validate_document(generated, logical)
        with pytest.raises(ValidationError):
            validate_document(schema, {**logical, "schema_version": "999.0.0"})

        portable: JsonObject = {
            "$schema": schema["$schema"],
            "$defs": schema["$defs"],
            "$ref": "#/$defs/PortabilityPackage",
        }
        for profile in ("definition", "current_state", "full"):
            configuration: ExportConfiguration = {"profile": profile}
            package = manager.export_workspace(scope, configuration)
            validate_document(portable, json.loads(serialize_package(package)))
            assert manager.validate_import_package(package).valid


def test_named_logical_definitions_match_public_python_models() -> None:
    documented = json.loads(LOGICAL_SCHEMA.read_text(encoding="utf-8"))["$defs"]
    compared: set[str] = set()
    for name, definition in documented.items():
        python_type = getattr(public_schema, name, None)
        if python_type is None:
            continue
        generated = TypeAdapter[Any](python_type).json_schema()
        generated_definitions = generated.get("$defs", {})
        ref = generated.get("$ref", "").removeprefix("#/$defs/")
        rendered = generated_definitions.get(ref, generated)
        for keyword in ("required", "properties", "enum"):
            assert set(definition.get(keyword, ())) == set(rendered.get(keyword, ())), (
                name,
                keyword,
            )
        fields = rendered.get("properties", {})
        for field, model in fields.items():
            contract = definition["properties"][field]
            assert set(contract.get("enum", ())) == set(model.get("enum", ())), (
                name,
                field,
            )
            assert ("default" in contract, contract.get("default")) == (
                "default" in model,
                model.get("default"),
            ), (name, field)
            logical_validator = cast(
                Validator, Draft202012Validator({"$defs": documented, **contract})
            )
            python_validator = cast(
                Validator,
                Draft202012Validator({"$defs": generated_definitions, **model}),
            )
            assert logical_validator.is_valid(None) == python_validator.is_valid(
                None
            ), (
                name,
                field,
            )
        compared.add(name)
    assert {
        "IntakeQuery",
        "LifecycleQuery",
        "PlanningQuery",
        "RelationshipQuery",
    } <= compared
