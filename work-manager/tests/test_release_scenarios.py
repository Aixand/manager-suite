"""End-to-end release qualification using disposable SQLite installations."""

import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from sqlite3 import SQLITE_FULL, Connection, connect
from textwrap import dedent
from typing import cast
from uuid import UUID

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError

from work_manager import WorkManager, WorkManagerError, open_work_manager
from work_manager.access_admin import open_access_admin
from work_manager.application.access import Capability
from work_manager.application.errors import ErrorCode
from work_manager.application.outputs import export_work_item
from work_manager.application.portability.codec import serialize_package
from work_manager.client import WorkManagerClient
from work_manager.config import database_url
from work_manager.core.events import DomainEventType
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.interfaces.execution import open_public_application
from work_manager.interfaces.mcp import Runtime, create_server
from work_manager.interfaces.rest import create_app
from work_manager.interfaces.settings import ServerSettings, load_server_settings
from work_manager.persistence.database import SqlAlchemyStorage, create_database_engine


def test_simple_personal_work_lifecycle(tmp_path: Path) -> None:
    db = tmp_path / "personal.sqlite"
    with open_work_manager(db) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        created = manager.create_work_item({"title": "Review expenses"})
        assert manager.get_work_item(scope, created.id) == created
        ref = ResourceRef(ResourceKind.WORK_ITEM, created.id)
        changed = manager.update_work_item(
            scope, created.id, {"description": "Check the receipts"}, created.version
        )
        prioritized = manager.set_work_priority(
            scope, created.id, "high", changed.version
        )
        completed = manager.complete_work_item(scope, created.id, prioritized.version)
        manager.archive_work_item(scope, created.id, completed.version)
    with open_work_manager(db) as manager:
        with pytest.raises(WorkManagerError) as hidden:
            manager.get_work_item(scope, created.id)
        assert hidden.value.code is ErrorCode.RESOURCE_NOT_FOUND
        assert manager.get_work_item(
            scope, created.id, include_archived=True
        ).archived_at
        assert (
            manager.get_resource_at_version(scope, ref, 1).revision.snapshot["title"]
            == "Review expenses"
        )
        assert (
            manager.get_resource_revision(scope, ref, changed.version).snapshot[
                "description"
            ]
            == "Check the receipts"
        )
        assert len(manager.list_activity(scope).items) >= 5
        events = manager.replay_domain_events(scope, visibility="historical").events
        events_for_item = [event for event in events if event.subject.id == created.id]
        assert events_for_item[0].event_type is DomainEventType.WORK_ITEM_CREATED
        assert events_for_item[-1].event_type is DomainEventType.WORK_ITEM_ARCHIVED


def test_cross_interface_work_collaboration(tmp_path: Path) -> None:
    db = tmp_path / "interfaces.sqlite"
    with open_work_manager(db) as manager:
        defaults = manager.initialize_storage().defaults
    scope = defaults.workspace_id
    with open_access_admin(db) as admin:
        principal = admin.create_principal("Cross-interface user")
        admin.grant_workspace(
            principal.id,
            scope,
            defaults.system_actor_id,
            (
                Capability.READ,
                Capability.WRITE,
                Capability.HISTORY_READ,
                Capability.EVENTS_READ,
            ),
        )
        credential = admin.issue_credential(principal.id).token
    headers = {"Authorization": f"Bearer {credential.get_secret_value()}"}
    settings = ServerSettings(database=db)
    with TestClient(create_app(settings)) as test_client:
        rest = cast(httpx.Client, test_client)
        created = rest.post(
            f"/api/v1/workspaces/{scope}/work-items",
            headers=headers,
            json={
                "title": "Review release evidence",
                "description": "Initial description",
            },
        )
        assert created.status_code == 201, created.text
        wire = created.json()
        identifier = UUID(wire["id"])

        async def read_mcp() -> None:
            with open_public_application(db) as gateway:
                server = create_server(
                    Runtime(gateway, settings), credential.get_secret_value
                )
                async with create_connected_server_and_client_session(
                    server
                ) as session:
                    result = await session.call_tool(
                        "work_get",
                        {"workspace_id": str(scope), "work_item_id": str(identifier)},
                    )
                    assert not result.isError
                    assert result.structuredContent == wire

        anyio.run(read_mcp)
        cli = subprocess.run(
            [
                sys.executable,
                "-m",
                "work_manager",
                "--database",
                str(db),
                "--workspace",
                str(scope),
                "--json",
                "work",
                "update",
                str(identifier),
                "--expected-version",
                "1",
            ],
            input='{"description":"Qualification evidence reviewed"}',
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        assert cli.returncode == 0, cli.stderr
        updated = json.loads(cli.stdout)
        with open_work_manager(db) as manager:
            item = manager.get_work_item(scope, identifier)
            assert export_work_item(item) == updated
            expected_verification = manager.get_verification_summary(
                scope, identifier
            ).status
            ref = ResourceRef(ResourceKind.WORK_ITEM, identifier)
            assert (
                manager.get_resource_revision(scope, ref, 1).snapshot["description"]
                == "Initial description"
            )
            assert (
                manager.get_resource_revision(scope, ref, 2).snapshot["description"]
                == "Qualification evidence reviewed"
            )
            events = manager.list_domain_events(
                scope, filters={"subject_ids": [identifier]}
            ).events
            assert [event.event_type for event in events] == [
                DomainEventType.WORK_ITEM_CREATED,
                DomainEventType.WORK_ITEM_DEFINITION_CHANGED,
            ]
            assert [event.resource_version for event in events] == [1, 2]

        def forward(request: httpx.Request) -> httpx.Response:
            response = rest.request(
                request.method,
                request.url.raw_path.decode(),
                headers=request.headers,
                content=request.read(),
            )
            return httpx.Response(
                response.status_code, content=response.content, headers=response.headers
            )

        with WorkManagerClient(
            "http://127.0.0.1", credential, transport=httpx.MockTransport(forward)
        ) as sdk:
            assert sdk.work.get(scope, identifier) == updated
            assert (
                sdk.outcomes.verification(scope, identifier)["status"]
                == expected_verification
            )


@pytest.mark.parametrize("operation", ["mutation", "import", "export"])
def test_process_exit_before_publication_preserves_installation(
    tmp_path: Path, operation: str
) -> None:
    db = tmp_path / "target.sqlite"
    with open_work_manager(db) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        item = manager.create_work_item({"title": "Previously committed"})
        activity = manager.list_activity(scope)
        events = manager.list_domain_events(scope)
        history = manager.get_workspace_history_summary(scope)
    package = tmp_path / "source.json"
    with open_work_manager(tmp_path / "source.sqlite") as source:
        remote = source.initialize_storage().defaults.workspace_id
        source.create_work_item({"title": "Imported work"})
        package.write_bytes(
            serialize_package(source.export_workspace(remote, {"profile": "full"}))
        )

    child = dedent("""
        from os import _exit
        from pathlib import Path
        from sys import argv
        from uuid import UUID

        from work_manager import open_work_manager
        from work_manager.persistence.events import EventRepository
        from work_manager.persistence.portability_catalog import (
            PortabilityCatalogRepository,
        )

        database, workspace, package, operation = argv[1:]
        publish = EventRepository.add_domain_event
        catalog = PortabilityCatalogRepository.portability_catalog

        def terminate_after_event(self, *args, **kwargs):
            publish(self, *args, **kwargs)
            _exit(37)

        def terminate_during_catalog_read(self, *args, **kwargs):
            catalog(self, *args, **kwargs)
            _exit(37)

        with open_work_manager(Path(database)) as manager:
            if operation == "mutation":
                EventRepository.add_domain_event = terminate_after_event
                manager.create_work_item(
                    {"title": "Interrupted"}, idempotency_key="interrupted"
                )
            elif operation == "import":
                plan = manager.prepare_import_plan(
                    Path(package),
                    {"mode": "preserve_identity", "target_workspace_id": None,
                     "conflict_policy": "reject", "configuration_mappings": []},
                )
                assert plan.executable
                EventRepository.add_domain_event = terminate_after_event
                manager.execute_import(plan, idempotency_key="interrupted")
            else:
                PortabilityCatalogRepository.portability_catalog = (
                    terminate_during_catalog_read
                )
                print(manager.export_workspace(UUID(workspace), {"profile": "full"}))
        """)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            child,
            str(db),
            str(scope),
            str(package),
            operation,
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 37, result.stderr.decode()
    assert result.stdout == b""
    with open_work_manager(db) as manager:
        assert manager.list_work_items(scope).items == [item]
        assert manager.list_activity(scope) == activity
        assert manager.list_domain_events(scope).events == events.events
        assert manager.get_workspace_history_summary(scope) == history
        assert manager.check_history_integrity(scope).valid
        assert {record.id for record in manager.list_workspaces().items} == {scope}
        assert manager.create_work_item(
            {"title": "Retry"}, idempotency_key="interrupted"
        )


def test_sqlite_capacity_failure_preserves_state(tmp_path: Path) -> None:
    db = tmp_path / "quota.sqlite"
    with open_work_manager(db) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        item = manager.create_work_item({"title": "Committed before capacity failure"})
        events = manager.list_domain_events(scope).events
        activity = manager.list_activity(scope)
    with closing(connect(db)) as connection:
        pages = int(connection.execute("PRAGMA page_count").fetchone()[0])

    engine = create_database_engine(database_url(db))

    def restrict_capacity(connection: Connection, _: object) -> None:
        connection.execute(f"PRAGMA max_page_count = {pages}")

    event.listen(engine, "connect", restrict_capacity)
    try:
        service = WorkManager(SqlAlchemyStorage(engine))
        with pytest.raises(WorkManagerError) as failure:
            service.create_work_item(
                {"title": "Large write", "description": "text" * 1024**2},
                idempotency_key="large-write",
            )
        assert failure.value.code is ErrorCode.PERSISTENCE_ERROR
        cause = failure.value.__cause__
        assert isinstance(cause, DBAPIError)
        assert getattr(cause.orig, "sqlite_errorcode", None) == SQLITE_FULL
    finally:
        engine.dispose()

    with open_work_manager(db) as manager:
        assert manager.list_work_items(scope).items == [item]
        assert manager.list_activity(scope) == activity
        assert manager.list_domain_events(scope).events == events
        assert manager.check_history_integrity(scope).valid
        assert (
            manager.create_work_item(
                {"title": "Write after restoring capacity"},
                idempotency_key="large-write",
            ).version
            == 1
        )


def test_unavailable_database_and_invalid_server_configuration(tmp_path: Path) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("Preserve the file at this path", encoding="utf-8")
    with open_work_manager(blocked / "work.sqlite") as manager:
        with pytest.raises(WorkManagerError) as failure:
            manager.initialize_storage()
        assert failure.value.code is ErrorCode.PERSISTENCE_ERROR
    assert blocked.read_text(encoding="utf-8") == "Preserve the file at this path"
    with pytest.raises(WorkManagerError) as invalid:
        load_server_settings(environment={"WORK_MANAGER_MAXIMUM_PAGE_SIZE": "101"})
    assert invalid.value.code is ErrorCode.INVALID_SERVER_CONFIGURATION
