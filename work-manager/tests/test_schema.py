from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter, ValidationError

from work_manager import WorkManager
from work_manager.application import (
    export_bulk_operation,
    export_bulk_operation_context,
    export_bulk_preview,
    export_recurrence,
    export_recurrence_context,
    export_recurrence_occurrence,
    export_saved_view,
    export_saved_view_context,
    export_template_context,
    export_template_instantiation,
    export_work_template,
)
from work_manager.schema import (
    KnowledgeRecord,
    Progress,
    QuickCapture,
    WorkManagerExport,
    work_manager_export_adapter,
)


def test_productivity_records_and_previews_use_the_logical_schema(
    manager: WorkManager,
) -> None:
    scope = manager.initialize_storage().defaults.workspace_id
    template = manager.create_work_template(
        scope,
        {
            "name": "Recurring release",
            "definition": {"title": "Build", "planning": {"estimated_minutes": 10}},
        },
    )
    assert export_work_template(template)["definition"]["nodes"][0]["title"] == "Build"
    instance = manager.instantiate_work_template(scope, template.id)
    assert export_template_instantiation(instance)["template_id"] == str(template.id)
    assert (
        export_template_context(manager.get_template_context(scope, template.id))[
            "recent_instantiations"
        ]["total"]
        == 1
    )
    recurrence = manager.create_recurrence(
        scope,
        {
            "name": "Daily release",
            "template_id": template.id,
            "starts_at": datetime(2025, 1, 2, tzinfo=UTC),
            "schedule": {
                "frequency": "daily",
                "timezone": "UTC",
                "local_time": "09:00",
            },
        },
    )
    due = manager.preview_recurrence_occurrences(
        scope,
        recurrence.id,
        {
            "window_start": datetime(2025, 1, 2, tzinfo=UTC),
            "window_end": datetime(2025, 1, 2, 23, tzinfo=UTC),
        },
    )
    assert export_recurrence(recurrence)["epochs"][0]["template_content_revision"] == 1
    assert export_recurrence_occurrence(due.items[0])["recurrence_id"] == str(
        recurrence.id
    )
    assert (
        export_recurrence_context(
            manager.get_recurrence_context(
                scope,
                recurrence.id,
                as_of=datetime(2025, 1, 2, tzinfo=UTC),
            )
        )["next_occurrence"]
        is not None
    )
    view = manager.create_saved_view(
        scope,
        {"name": "Current", "filter": {"grammar_version": 1, "family": "work_item"}},
    )
    assert export_saved_view(view)["filter"]["grammar_version"] == 1
    assert (
        export_saved_view_context(manager.get_saved_view_context(scope, view.id))[
            "query"
        ]
        is not None
    )
    preview = manager.preview_bulk_operation(
        scope,
        {
            "commands": [
                {
                    "command_type": "set_work_priority",
                    "target_id": instance.root_id,
                    "expected_version": 1,
                    "payload": {"priority": "high"},
                }
            ]
        },
    )
    operation = manager.execute_bulk_operation(
        scope,
        {
            "commands": [
                {
                    "command_type": "set_work_priority",
                    "target_id": instance.root_id,
                    "expected_version": 1,
                    "payload": {"priority": "high"},
                }
            ]
        },
    )
    assert export_bulk_preview(preview)["results"][0]["changes"]
    assert export_bulk_operation(operation)["results"][0]["state"] == "committed"
    assert operation.id is not None
    assert (
        export_bulk_operation_context(
            manager.get_bulk_operation_context(scope, operation.id)
        )["activity"]["total"]
        == 2
    )
    validated = work_manager_export_adapter.validate_python(
        {
            "schema_version": "0.1.0",
            "workspaces": [],
            "actors": [],
            "work_items": [],
            "work_templates": [export_work_template(template)],
            "recurrence_definitions": [export_recurrence(recurrence)],
            "saved_views": [export_saved_view(view)],
        }
    )
    assert validated.get("work_templates", [])[0]["id"] == str(template.id)


def test_export_keeps_defaults_as_annotations() -> None:
    minimal: WorkManagerExport = {
        "schema_version": "0.1.0",
        "workspaces": [],
        "actors": [],
        "work_items": [],
    }
    validated = work_manager_export_adapter.validate_python(minimal)
    assert validated == minimal
    properties = work_manager_export_adapter.json_schema()["properties"]
    assert properties["collections"]["default"] == []
    assert properties["actors"]["default"] == []

    with pytest.raises(ValidationError, match=r"actors\s+Field required"):
        work_manager_export_adapter.validate_python(
            {"schema_version": "0.1.0", "workspaces": [], "work_items": []}
        )


def test_capture_distinguishes_omission_from_null() -> None:
    adapter = TypeAdapter(QuickCapture)
    assert adapter.validate_python({"content": "  capture this\n"}) == {
        "content": "  capture this\n"
    }
    assert adapter.validate_json('{"content":"capture this","parent_id":null}') == {
        "content": "capture this",
        "parent_id": None,
    }
    with pytest.raises(ValidationError):
        adapter.validate_python({"content": "capture this", "title": None})
    with pytest.raises(ValidationError):
        adapter.validate_python({"content": "capture this", "unexpected": True})


def test_only_decision_records_accept_decision_details() -> None:
    adapter: TypeAdapter[KnowledgeRecord] = TypeAdapter(KnowledgeRecord)
    common = {
        "id": "record-id",
        "workspace_id": "workspace-id",
        "created_by": "actor-id",
        "created_at": "2026-12-08T02:00:00+01:00",
        "updated_at": "2026-12-08T02:00:00+01:00",
        "version": 1,
        "title": "Storage",
        "provenance": {"origin": "manual"},
        "content_revision": 1,
        "scope": {"kind": "workspace"},
    }
    details = {
        "decision_type": "technical",
        "decision": "Use SQLite",
        "status": "proposed",
    }
    decision = {**common, "kind": "decision", "details": details}
    note = {**common, "kind": "note"}
    assert adapter.validate_python(decision) == decision
    assert adapter.validate_python(note) == note
    with pytest.raises(ValidationError, match=r"decision\.details\s+Field required"):
        adapter.validate_python({**common, "kind": "decision"})
    with pytest.raises(ValidationError, match=r"note\.details\s+Extra inputs"):
        adapter.validate_python({**note, "details": details})


@pytest.mark.parametrize("percent", [101, -1, "20", 2.5, True])
def test_progress_enforces_numeric_constraints(percent: object) -> None:
    adapter = TypeAdapter(Progress)
    with pytest.raises(ValidationError):
        adapter.validate_python(
            {
                "percent": percent,
                "reported_at": "2026-12-08T01:00:00Z",
                "reported_by": "actor-id",
            }
        )
    assert (
        adapter.validate_python(
            {
                "percent": 0,
                "reported_at": "2026-12-08T01:00:00Z",
                "reported_by": "actor-id",
            }
        )["percent"]
        == 0
    )
