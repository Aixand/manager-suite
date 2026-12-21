from inspect import getmembers, getmodule, isfunction, ismethod, unwrap
from pathlib import Path

import pytest

from qualification.baseline import architecture_findings
from work_manager import WorkManager
from work_manager.application.context import ServiceContext
from work_manager.persistence.repository import SqlAlchemyWorkRepository


def test_layer_dependencies() -> None:
    findings, cycle, count = architecture_findings()
    assert count > 0
    assert not findings
    assert not cycle


def test_nested_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("mcp")
    pytest.importorskip("fastapi")
    pytest.importorskip("typer")
    from qualification import inventory

    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    directory = tmp_path / "mcp" / "operations"
    directory.mkdir(parents=True)
    source = directory / "events.py"
    source.write_text("class Event: pass\ndef test_events(): pass\n")
    assert inventory.mcp_modules(tmp_path) == ["mcp.operations.events"]
    assert inventory.source_inventory(tmp_path, "domain")[0]["name"] == "Event"
    assert inventory.source_inventory(tmp_path, "test")[0]["name"] == "test_events"


def test_facade_inheritance(manager: WorkManager) -> None:
    assert WorkManager.__mro__[1:] == (ServiceContext, object)
    assert SqlAlchemyWorkRepository.__bases__ == (object,)
    # A flat facade alone would miss a chain hidden inside a delegated service.
    services: set[type[object]] = set()
    for name, binding in getmembers(WorkManager, isfunction):
        if name.startswith("_"):
            continue
        implementation = unwrap(binding)
        assert implementation is not binding
        module = getmodule(implementation)
        assert module is not None
        service = getattr(module, implementation.__qualname__.split(".")[0])
        assert isinstance(service, type)
        services.add(service)
    assert services
    for service in services:
        assert service.__bases__ == (object,), service

    with manager.storage.transaction() as transaction:
        owners = {
            type(method.__self__)
            for name, method in getmembers(transaction, ismethod)
            if not name.startswith("_")
        }
        assert SqlAlchemyWorkRepository in owners
        for owner in owners:
            assert owner.__bases__ == (object,), owner
