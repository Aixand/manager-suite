from pathlib import Path
from sqlite3 import connect
from typing import cast

import pytest

from work_manager import open_work_manager
from work_manager.access_admin import open_access_admin
from work_manager.application.access import Capability
from work_manager.application.errors import ErrorCode


def test_rest_startup_requires_explicit_migration_and_disposes_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("typer")
    from subprocess import run
    from sys import executable

    from alembic import command
    from fastapi.testclient import TestClient
    from httpx import Client
    from sqlalchemy import event
    from sqlalchemy.engine import URL, Engine

    from work_manager.application.errors import WorkManagerError
    from work_manager.config import database_url
    from work_manager.interfaces import execution
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings
    from work_manager.persistence.database import (
        create_database_engine,
        migration_config,
    )

    database = tmp_path / "migration.sqlite3"
    with open_work_manager(database) as manager:
        workspace = manager.initialize_storage().defaults.workspace_id
        original = manager.create_work_item({"title": "Work created before upgrade"})
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            config = migration_config()
            config.attributes["connection"] = connection
            command.downgrade(config, "0014")
    finally:
        engine.dispose()

    opened: list[Engine] = []
    disposed: list[Engine] = []

    def track_engine(url: URL) -> Engine:
        tracked = create_database_engine(url)
        opened.append(tracked)
        event.listen(tracked, "engine_disposed", disposed.append)
        return tracked

    monkeypatch.setattr(execution, "create_database_engine", track_engine)
    settings = ServerSettings(database=database)
    before = database.read_bytes()
    with pytest.raises(WorkManagerError) as rejected, TestClient(create_app(settings)):
        pytest.fail("REST started before its database was migrated")
    assert rejected.value.code == ErrorCode.PERSISTENCE_NOT_READY
    assert database.read_bytes() == before
    assert len(opened) == 1 and disposed == opened

    migrated = run(
        [
            executable,
            "-m",
            "work_manager",
            "--database",
            str(database),
            "--json",
            "migrate",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert migrated.returncode == 0, migrated.stderr
    with TestClient(create_app(settings)) as transport:
        http = cast(Client, transport)
        assert http.get("/health/live").json() == {"status": "live"}
        assert http.get("/health/ready").json() == {"status": "ready"}
        assert len(opened) == 2 and disposed == opened[:1]
    assert disposed == opened
    with open_work_manager(database) as manager:
        assert manager.get_work_item(workspace, original.id) == original


def test_embedded_instances_run_without_public_interface_extras(tmp_path: Path) -> None:
    from subprocess import run
    from sys import executable
    from textwrap import dedent

    script = dedent("""
        import sys
        from importlib.abc import MetaPathFinder
        from pathlib import Path

        class CoreImports(MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname.partition(".")[0] in {
                    "fastapi", "uvicorn", "httpx", "mcp", "typer"
                }:
                    raise AssertionError(f"Embedded usage loaded {fullname}")
                return None

        first_path = Path(sys.argv[1])
        second_path = Path(sys.argv[2])
        sys.meta_path.insert(0, CoreImports())
        from work_manager import WorkManager, open_work_manager

        assert not first_path.exists() and not second_path.exists()
        with (
            open_work_manager(first_path) as first,
            open_work_manager(second_path) as second,
        ):
            assert isinstance(first, WorkManager) and isinstance(second, WorkManager)
            first_id = first.initialize_storage().defaults.workspace_id
            second_id = second.initialize_storage().defaults.workspace_id
            item = first.create_work_item({"title": "First installation"})
            persisted = first.get_work_item(first_id, item.id)
            assert persisted.title.value == "First installation"
            assert second.list_work_items(second_id).total == 0

        with open_work_manager(first_path) as reopened:
            assert reopened.list_work_items(first_id).total == 1
        """)
    completed = run(
        [
            executable,
            "-I",
            "-c",
            script,
            str(tmp_path / "first.sqlite3"),
            str(tmp_path / "second.sqlite3"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_rest_scope_concurrency_retry_and_actor_attribution(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from httpx import Client

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database = tmp_path / "api.sqlite3"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
        other_workspace = manager.create_workspace({"name": "Private"})
    with open_access_admin(database) as admin:
        editor = admin.create_principal("Editor")
        reader = admin.create_principal("Reader")
        for principal, capabilities in (
            (editor, (Capability.READ, Capability.WRITE)),
            (reader, (Capability.READ,)),
        ):
            admin.grant_workspace(
                principal.id,
                defaults.workspace_id,
                defaults.system_actor_id,
                capabilities,
            )
        editor_secret = admin.issue_credential(editor.id)
        reader_secret = admin.issue_credential(reader.id)

    app = create_app(ServerSettings(database=database, maximum_page_size=10))
    scope = f"/api/v1/workspaces/{defaults.workspace_id}"
    items = scope + "/work-items"
    token = editor_secret.token.get_secret_value()
    editor_headers = {
        "Authorization": f"Bearer {token}",
        "X-Correlation-ID": "test-change",
    }
    reader_headers = {
        "Authorization": f"Bearer {reader_secret.token.get_secret_value()}"
    }
    with TestClient(app) as transport:
        client = cast(Client, transport)
        assert client.get("/health/live").json() == {"status": "live"}
        assert client.get("/health/ready").json() == {"status": "ready"}
        unauthenticated = client.get(scope)
        assert unauthenticated.status_code == 401
        assert unauthenticated.headers["WWW-Authenticate"] == "Bearer"
        visible = client.get("/api/v1/workspaces", headers=reader_headers)
        assert visible.status_code == 200, visible.text
        visible_ids = [
            row["id"] for row in cast(list[dict[str, object]], visible.json()["items"])
        ]
        assert visible_ids == [str(defaults.workspace_id)]
        denied = client.get(
            f"/api/v1/workspaces/{other_workspace.id}", headers=reader_headers
        )
        assert denied.status_code == 403
        assert str(other_workspace.id) not in denied.text
        assert (
            client.post(
                items, json={"title": "No write"}, headers=reader_headers
            ).status_code
            == 403
        )

        attempt = {**editor_headers, "Idempotency-Key": "first-create"}
        created = client.post(items, json={"title": "Initial title"}, headers=attempt)
        assert created.status_code == 201, created.text
        assert created.headers["ETag"] == '"1"'
        uri = created.headers["Location"]
        item = created.json()
        assert item["created_by"] == str(defaults.system_actor_id)
        assert (
            client.post(items, json={"title": "Initial title"}, headers=attempt).json()
            == item
        )
        assert (
            client.post(
                items, json={"title": "Different title"}, headers=attempt
            ).status_code
            == 409
        )
        assert client.get(items, headers=editor_headers).json()["total"] == 1

        forbidden = client.post(
            items,
            json={"title": "False identity", "actor_id": item["created_by"]},
            headers=editor_headers,
        )
        assert forbidden.status_code == 422
        missing = client.patch(
            uri, json={"patch": {"title": "Changed"}}, headers=editor_headers
        )
        assert missing.status_code == 428
        disagreement = client.patch(
            uri,
            json={"expected_version": 2, "patch": {"title": "Changed"}},
            headers={**editor_headers, "If-Match": '"1"'},
        )
        assert disagreement.status_code == 400
        patched = client.patch(
            uri,
            json={"patch": {"title": "Changed"}},
            headers={**editor_headers, "If-Match": '"1"'},
        )
        assert patched.status_code == 200, patched.text
        assert patched.headers["ETag"] == '"2"'
        stale = client.patch(
            uri,
            json={"patch": {"title": "Stale"}},
            headers={**editor_headers, "If-Match": '"1"'},
        )
        assert stale.status_code == 412
        assert stale.json()["error"]["code"] == ErrorCode.VERSION_CONFLICT
        assert stale.json()["error"]["request_id"] == stale.headers["X-Request-ID"]
        assert (
            client.get(
                uri + "?include_deleted=true", headers=reader_headers
            ).status_code
            == 403
        )

        with open_access_admin(database) as admin:
            rotated = admin.rotate_credential(editor_secret.credential.id)
        old_token = client.post(items, json={"title": "Initial title"}, headers=attempt)
        assert old_token.status_code == 401
        assert old_token.json()["error"]["code"] == ErrorCode.CREDENTIAL_REVOKED
        replacement = rotated.token.get_secret_value()
        replacement_headers = {**attempt, "Authorization": f"Bearer {replacement}"}
        retried = client.post(
            items, json={"title": "Initial title"}, headers=replacement_headers
        )
        assert retried.status_code == 201, retried.text
        assert retried.json()["id"] == item["id"]
        assert client.get(items, headers=reader_headers).json()["total"] == 1
        with open_access_admin(database) as admin:
            admin.revoke_credential(rotated.credential.id)
        revoked = client.get(uri, headers=replacement_headers)
        assert revoked.status_code == 401
        assert revoked.json()["error"]["code"] == ErrorCode.CREDENTIAL_REVOKED

    with connect(database) as connection:
        attribution = connection.execute(
            "SELECT principal_id, credential_id FROM access_operation_attribution"
        ).fetchall()
    assert len(attribution) == 2
    assert all(
        str(editor.id).replace("-", "") == row[0].replace("-", "")
        for row in attribution
    )
    assert all(
        str(editor_secret.credential.id).replace("-", "") == row[1].replace("-", "")
        for row in attribution
    )
    persisted = database.read_bytes()
    assert token.encode() not in persisted
    assert replacement.encode() not in persisted


def test_rest_discovery_bulk_rollback_and_durable_event_delivery(
    tmp_path: Path,
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from httpx import Client

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database = tmp_path / "api.sqlite3"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
    with open_access_admin(database) as admin:
        editor = admin.create_principal("Editor")
        admin.grant_workspace(
            editor.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (
                Capability.READ,
                Capability.WRITE,
                Capability.EVENTS_READ,
                Capability.EVENTS_MANAGE,
            ),
        )
        credential = admin.issue_credential(editor.id)
    headers = {"Authorization": f"Bearer {credential.token.get_secret_value()}"}
    root = f"/api/v1/workspaces/{defaults.workspace_id}"
    app = create_app(ServerSettings(database=database, maximum_page_size=10))
    with TestClient(app) as transport:
        client = cast(Client, transport)
        subscribe = client.post(
            root + "/event-subscriptions",
            json={"name": "Current work"},
            headers=headers,
        )
        assert subscribe.status_code == 201, subscribe.text
        subscription = subscribe.headers["Location"]

        command = {
            "commands": [
                {
                    "command_type": "create_work_item",
                    "payload": {"title": "Prepared work"},
                }
            ]
        }
        preview = client.post(root + "/bulk/preview", json=command, headers=headers)
        assert preview.status_code == 200, preview.text
        assert preview.json()["valid"] is True
        failed = client.post(
            root + "/bulk/execute",
            json={
                "commands": [
                    *command["commands"],
                    {"command_type": "set_work_priority"},
                ]
            },
            headers=headers,
        )
        assert failed.status_code == 200, failed.text
        assert failed.json()["committed"] is False
        assert client.get(root + "/work-items", headers=headers).json()["total"] == 0
        empty = client.post(subscription + "/poll", headers=headers)
        assert empty.status_code == 200, empty.text
        assert empty.json()["events"] == []

        keyed = {**headers, "Idempotency-Key": "batch-key"}
        committed = client.post(root + "/bulk/execute", json=command, headers=keyed)
        assert committed.status_code == 200, committed.text
        assert committed.json()["committed"] is True
        assert (
            client.post(root + "/bulk/execute", json=command, headers=keyed).json()
            == committed.json()
        )
        invalid_payload = client.post(
            root + "/bulk/execute",
            headers=headers,
            json={
                "commands": [
                    *command["commands"],
                    {
                        "command_type": "set_work_priority",
                        "target_id": committed.json()["results"][0]["target"]["id"],
                        "expected_version": 1,
                        "payload": {"priority": "unknown"},
                    },
                ]
            },
        )
        assert invalid_payload.status_code == 200, invalid_payload.text
        diagnostics = invalid_payload.json()
        assert not diagnostics["committed"] and diagnostics["results"][1]["index"] == 1
        assert diagnostics["results"][1]["error_code"] == ErrorCode.INVALID_BULK_COMMAND
        assert [entry["state"] for entry in diagnostics["results"]] == [
            "rolled_back",
            "failed",
        ]

        query = {"query": {"family": "work_item", "grammar_version": 1}, "page_size": 1}
        current = client.post(root + "/query", json=query, headers=headers)
        assert current.status_code == 200, current.text
        assert len(current.json()["items"]) == 1
        history = client.post(
            root + "/query",
            json={"query": {"family": "revision", "grammar_version": 1}},
            headers=headers,
        )
        assert history.status_code == 403

        first = client.post(subscription + "/poll", headers=headers)
        assert first.status_code == 200, first.text
        batch = first.json()
        assert len(batch["events"]) >= 1
        repeated = client.post(subscription + "/poll", headers=headers)
        assert repeated.json()["events"] == batch["events"]
        assert repeated.json()["subscription_version"] == batch["subscription_version"]
        acknowledged = client.post(
            subscription + "/acknowledge",
            headers=headers,
            json={"acknowledgement": batch["acknowledgement"]},
        )
        assert acknowledged.status_code == 200, acknowledged.text
        assert (
            client.post(subscription + "/poll", headers=headers).json()["events"] == []
        )

    with TestClient(app) as transport:
        client = cast(Client, transport)
        saved = client.get(subscription + "/position", headers=headers).json()
        assert saved["version"] == acknowledged.json()["version"]
        assert saved["stream_generation"] == acknowledged.json()["stream_generation"]
        assert (
            client.post(subscription + "/poll", headers=headers).json()["events"] == []
        )


def test_stdio_mcp_discovery_validation_and_invocation(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    pytest.importorskip("typer")
    import sys
    from importlib.metadata import version
    from typing import get_args

    import anyio
    from jsonschema import Draft202012Validator
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from work_manager.application.bulk.models import BulkCommandType

    database = tmp_path / "mcp.sqlite3"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
        item = manager.create_work_item({"title": "Read by MCP"})
    with open_access_admin(database) as admin:
        principal = admin.create_principal("MCP reader")
        admin.grant_workspace(
            principal.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (Capability.READ,),
        )
        credential = admin.issue_credential(principal.id)

    async def exercise() -> None:
        process = StdioServerParameters(
            command=sys.executable,
            args=["-m", "work_manager", "--database", str(database), "mcp", "serve"],
            env={"WORK_MANAGER_CREDENTIAL": credential.token.get_secret_value()},
        )
        with anyio.fail_after(15):
            async with stdio_client(process) as (incoming, outgoing):
                async with ClientSession(incoming, outgoing) as session:
                    initialized = await session.initialize()
                    assert initialized.serverInfo.name == "Work Manager"
                    assert initialized.serverInfo.version == version(
                        "aixand-work-manager"
                    )
                    assert initialized.protocolVersion == "2025-11-25"
                    listing = await session.list_tools()
                    tools = {tool.name: tool for tool in listing.tools}
                    assert len(tools) == len(listing.tools)
                    for tool in tools.values():
                        assert tool.outputSchema is not None
                        Draft202012Validator.check_schema(tool.inputSchema)
                        Draft202012Validator.check_schema(tool.outputSchema)
                    assert tools["work_get"].annotations is not None
                    assert tools["work_get"].annotations.readOnlyHint is True
                    assert (
                        tools["work_get"].inputSchema["additionalProperties"] is False
                    )
                    bulk = tools["work_execute_bulk"].inputSchema
                    command_schema = bulk["$defs"]["BulkOperationRequest"][
                        "properties"
                    ]["commands"]["items"]
                    variants = command_schema["discriminator"]["mapping"]
                    assert set(variants) == set(get_args(BulkCommandType))
                    priority = bulk["$defs"][
                        variants["set_work_priority"].rsplit("/", 1)[-1]
                    ]
                    assert priority["properties"]["payload"]["$ref"].endswith(
                        "/PriorityPayload"
                    )
                    args = {
                        "workspace_id": str(defaults.workspace_id),
                        "work_item_id": str(item.id),
                    }
                    received = await session.call_tool("work_get", args)
                    assert not received.isError
                    assert received.structuredContent is not None
                    assert received.structuredContent["title"] == item.title.value
                    blocked = await session.call_tool(
                        "work_update",
                        {**args, "expected_version": 1, "patch": {"title": "Denied"}},
                    )
                    assert blocked.isError and blocked.structuredContent is not None
                    assert (
                        blocked.structuredContent["error"]["code"]
                        == ErrorCode.CAPABILITY_REQUIRED
                    )

    anyio.run(exercise)


def test_mcp_streamable_http_requires_audience_and_current_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    import time
    from importlib.metadata import version
    from urllib.parse import parse_qs

    import anyio
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from pydantic import SecretStr

    from work_manager.interfaces import http_limits
    from work_manager.interfaces.mcp_http import OAuthSettings, create_http_app
    from work_manager.interfaces.settings import ServerSettings

    database = tmp_path / "mcp-http.sqlite3"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
        item = manager.create_work_item({"title": "OAuth account access"})
    with open_access_admin(database) as admin:
        principal = admin.create_principal("OAuth actor")
        admin.grant_workspace(
            principal.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (Capability.READ, Capability.WRITE),
        )

    origin = "https://work.example.test"
    resource = f"{origin}/mcp"
    issuer = "https://identity.example.test/oauth"
    introspection = f"{issuer}/introspect"
    settings = OAuthSettings.model_validate(
        {
            "issuer_url": issuer,
            "resource_url": resource,
            "introspection_url": introspection,
            "subject_principals": {"external-user": str(principal.id)},
        }
    )

    def inspect(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == introspection and request.method == "POST"
        assert request.headers["Authorization"].startswith("Basic ")
        token = parse_qs(request.content.decode())["token"][0]
        return httpx.Response(
            200,
            json={
                "active": token != "revoked",
                "iss": issuer
                if token != "incorrect-issuer"
                else "https://elsewhere.example",
                "sub": "external-user" if token != "unmapped" else "somebody-else",
                "aud": [resource]
                if token != "wrong-audience"
                else [origin + "/another-service"],
                "exp": int(time.time()) + (-1 if token == "expired" else 60),
                "scope": "wrong-scope"
                if token == "insufficient-scope"
                else settings.required_scope,
                "client_id": "mcp-client",
            },
        )

    app = create_http_app(
        ServerSettings(database=database),
        settings,
        "resource-server",
        SecretStr("test-only"),
        introspection_transport=httpx.MockTransport(inspect),
    )

    response_ids: list[str] = []

    async def record_request_id(response: httpx.Response) -> None:
        if response.request.method == "POST" and response.request.url.path == "/mcp":
            response_ids.append(response.headers["X-Request-ID"])

    async def exercise() -> None:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url=origin,
                event_hooks={"response": [record_request_id]},
            ) as client,
        ):
            metadata = await client.get("/.well-known/oauth-protected-resource/mcp")
            assert (
                metadata.status_code == 200 and metadata.json()["resource"] == resource
            )
            denied = await client.get("/mcp")
            assert denied.status_code == 401
            assert 'resource_metadata="' in denied.headers["WWW-Authenticate"]
            for token in (
                "revoked",
                "incorrect-issuer",
                "unmapped",
                "wrong-audience",
                "expired",
            ):
                response = await client.get(
                    "/mcp", headers={"Authorization": f"Bearer {token}"}
                )
                assert response.status_code == 401
            bad_scope = await client.get(
                "/mcp", headers={"Authorization": "Bearer insufficient-scope"}
            )
            assert bad_scope.status_code == 403
            client.headers["Authorization"] = "Bearer accepted"
            async with streamable_http_client(
                resource, http_client=client, terminate_on_close=False
            ) as connection:
                incoming, outgoing, _ = connection
                async with ClientSession(incoming, outgoing) as session:
                    initialized = await session.initialize()
                    assert initialized.serverInfo.version == version(
                        "aixand-work-manager"
                    )
                    assert initialized.protocolVersion == "2025-11-25"
                    args = {
                        "workspace_id": str(defaults.workspace_id),
                        "work_item_id": str(item.id),
                    }
                    result = await session.call_tool("work_get", args)
                    assert not result.isError and result.structuredContent is not None
                    assert result.structuredContent["title"] == item.title.value
                    create = {
                        "workspace_id": str(defaults.workspace_id),
                        "command": {"title": "Started within budget"},
                        "idempotency_key": "deadline-retry",
                    }
                    with monkeypatch.context() as patch:
                        patch.setattr(
                            http_limits, "monotonic", lambda: time.monotonic() - 60
                        )
                        expired = await session.call_tool("work_create", create)
                    assert expired.isError and expired.structuredContent is not None
                    failure = expired.structuredContent["error"]
                    assert failure["code"] == ErrorCode.SERVICE_UNAVAILABLE.value
                    assert failure["request_id"] == response_ids[-1]
                    with open_work_manager(database) as manager:
                        assert manager.list_work_items(defaults.workspace_id).total == 1
                    retried = await session.call_tool("work_create", create)
                    assert not retried.isError and retried.structuredContent is not None
                    assert retried.structuredContent["title"] == "Started within budget"
                    with open_access_admin(database) as admin:
                        admin.revoke_workspace(principal.id, defaults.workspace_id)
                    removed = await session.call_tool("work_get", args)
                    assert removed.isError and removed.structuredContent is not None
                    assert (
                        removed.structuredContent["error"]["code"]
                        == ErrorCode.WORKSPACE_ACCESS_DENIED
                    )

    anyio.run(exercise)


def test_typed_sdk_rest_and_cli_share_created_resources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("typer")
    import json
    from uuid import UUID

    import httpx
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from work_manager.application.history.validation import HistoryTarget
    from work_manager.application.relationships.validation import WorkItemRef
    from work_manager.client import RemoteError, WorkManagerClient
    from work_manager.interfaces.cli import app as command_line
    from work_manager.interfaces.requests import (
        ChangeReference,
        EventQuery,
        ExportRequest,
        RestoreRevision,
        SubscribeInput,
    )
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database = tmp_path / "client.sqlite3"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
    with open_access_admin(database) as admin:
        principal = admin.create_principal("SDK editor")
        admin.grant_workspace(
            principal.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (
                Capability.READ,
                Capability.WRITE,
                Capability.HISTORY_READ,
                Capability.EXPORT,
                Capability.EVENTS_READ,
                Capability.EVENTS_MANAGE,
            ),
        )
        credential = admin.issue_credential(principal.id)

    app = create_app(ServerSettings(database=database, maximum_page_size=5))
    origin = "http://127.0.0.1:8000"
    scope = defaults.workspace_id
    embedded = ["--database", str(database), "--workspace", str(scope), "--json"]
    succeeded = CliRunner().invoke(
        command_line,
        [*embedded, "work", "create"],
        input='{"title":"CLI created this"}',
    )
    assert succeeded.exit_code == 0, succeeded.output
    local = json.loads(succeeded.stdout)
    item_id = UUID(local["id"])

    with TestClient(app) as transport:
        service = cast(httpx.Client, transport)

        def forward(request: httpx.Request) -> httpx.Response:
            assert request.url.host == "127.0.0.1"
            result = service.request(
                request.method,
                request.url.raw_path.decode(),
                content=request.read(),
                headers=request.headers,
            )
            return httpx.Response(
                result.status_code, content=result.content, headers=result.headers
            )

        tcp = httpx.MockTransport(forward)
        bearer = credential.token.get_secret_value()
        with WorkManagerClient(origin, bearer, transport=tcp) as sdk:
            assert sdk.work.get(scope, item_id) == local
            assert sdk.rest.get_liveness() == {"status": "live"}
            assert sdk.rest.get_work_item(scope, item_id) == local
            assert sdk.rest.list_work_items(scope, limit=1)["items"] == [local]
            assert sdk.work.list(scope)["limit"] == 5
            assert sdk.work.query(scope, {"limit": 1})["items"] == [local]
            assert 1 in sdk.query_capabilities(scope)["grammar_versions"]
            bulk_preview = sdk.rest.preview_bulk_operation(
                scope,
                command={
                    "commands": [
                        {
                            "command_type": "set_work_priority",
                            "target_id": item_id,
                            "expected_version": 1,
                            "payload": {"priority": "high"},
                        }
                    ]
                },
            )
            assert (
                bulk_preview["valid"]
                and bulk_preview["results"][0]["state"] == "proposed"
            )
            assert sdk.work.get(scope, item_id) == local
            revised = sdk.work.update(
                scope, item_id, {"title": "Updated through the SDK"}, 1
            )
            assert revised["version"] == 2
            with pytest.raises(RemoteError) as stale:
                sdk.work.update(scope, item_id, {"title": "Attempted stale write"}, 1)
            assert (
                stale.value.code == ErrorCode.VERSION_CONFLICT
                and stale.value.status_code == 412
            )
            with open_work_manager(database) as manager:
                revisions = manager.list_work_definition_revisions(scope, item_id)
            previous = min(
                revisions.items, key=lambda revision: revision.revision_number
            )
            latest = max(revisions.items, key=lambda revision: revision.revision_number)
            compared = sdk.compare_revisions(
                scope, {"from_revision_id": previous.id, "to_revision_id": latest.id}
            )
            assert compared["changed_field_count"] > 0
            preview = sdk.preview_restoration(scope, previous.id)
            assert preview["current_version"] == 2
            sdk.restore_revision(
                scope,
                previous.id,
                RestoreRevision(
                    target={"kind": "work_item", "id": item_id},
                    expected_version=2,
                    reason="Confirm that the prior definition can be restored",
                ),
            )
            revised = sdk.work.get(scope, item_id)
            assert revised["title"] == local["title"] and revised["version"] == 3
            target: HistoryTarget = {"kind": "work_item", "id": item_id}
            recorded = sdk.rest.get_historical_resource_state(
                scope,
                command={"kind": "revision", "target": target, "revision_number": 2},
            )
            assert (
                recorded["revision"]["snapshot"]["title"] == "Updated through the SDK"
            )
            assert (
                sdk.rest.get_history_coverage(scope, command={"target": target})
                == recorded["coverage"]
            )
            timeline = sdk.rest.get_resource_timeline(
                scope, command={"target": target, "query": {"limit": 1}}
            )
            assert timeline["entries"]["total"] >= 3 and timeline["entries"]["has_more"]
            package = sdk.export_package(scope, ExportRequest())
            assert "access_credentials" not in package["resources"]
            assert bearer not in json.dumps(package)

            bounds = sdk.events.boundaries(scope)
            replay = sdk.events.replay(
                scope, EventQuery(filters={"subject_ids": [item_id]}, limit=1)
            )
            assert len(replay.events) == 1
            assert sdk.events.get(scope, replay.events[0].event_id) == replay.events[0]
            subscription = sdk.events.subscribe(
                scope,
                SubscribeInput(
                    name="SDK consumer",
                    filters={"subject_ids": [item_id]},
                    start="earliest",
                ),
            )
            assert sdk.events.get_subscription(scope, subscription.id) == subscription
            assert sdk.events.list_subscriptions(scope, state="active") == (
                subscription,
            )
            before = sdk.events.position(scope, subscription.id)
            assert before.stream_generation == bounds.stream_generation
            batch = sdk.events.poll(scope, subscription.id)
            assert batch.events and batch.acknowledgement is not None
            assert sdk.events.position(scope, subscription.id).version == before.version
            assert sdk.events.poll(scope, subscription.id).events == batch.events
            after = sdk.events.acknowledge(
                scope, subscription.id, batch.acknowledgement
            )
            assert after.version > before.version
            assert sdk.events.position(scope, subscription.id).version == after.version
            paused = sdk.events.change_subscription_state(
                scope, subscription.id, "pause", subscription.version
            )
            assert paused.state == "paused"
            label = sdk.labels.create(scope, {"name": "SDK catalog"})
            label_id = UUID(label["id"])
            label_target: WorkItemRef = {"kind": "work_item", "id": item_id}
            link = sdk.rest.attach_label(scope, label_id, target=label_target)
            assert sdk.labels.targets(scope, label_id)["items"] == [
                {"kind": "work_item", "id": str(item_id)}
            ]
            sdk.labels.detach(scope, label_id, label_target, link["version"])
            assert sdk.rest.list_labeled_resources(scope, label_id)["items"] == []
            lifecycle = sdk.lifecycle.configuration(scope)
            assert sdk.rest.get_workspace_lifecycle(scope) == lifecycle
            related_work = sdk.work.create(scope, {"title": "Reference target"})
            related_id = UUID(related_work["id"])
            reference = ChangeReference(
                reference={"uri": "https://example.invalid/spec"}
            )
            related = sdk.rest.add_work_reference(
                scope,
                related_id,
                command=reference,
                expected_version=related_work["version"],
            )
            assert (
                sdk.rest.list_work_references(scope, related_id)["items"][0]["uri"]
                == reference.reference["uri"]
            )
            sdk.rest.remove_work_reference(
                scope,
                related_id,
                command=reference,
                expected_version=related["version"],
            )
            assert sdk.rest.list_work_references(scope, related_id)["total"] == 0

        def client_for_cli(url: str, secret: str) -> WorkManagerClient:
            return WorkManagerClient(
                url, secret, transport=httpx.MockTransport(forward)
            )

        monkeypatch.setattr("work_manager.client.WorkManagerClient", client_for_cli)
        monkeypatch.setenv("WORK_MANAGER_CREDENTIAL", bearer)
        remote_args = [
            "--mode",
            "remote",
            "--url",
            origin,
            "--workspace",
            str(scope),
            "--json",
        ]
        remote = CliRunner().invoke(
            command_line,
            [*remote_args, "work", "get", str(item_id)],
        )
        assert remote.exit_code == 0, remote.output
        assert json.loads(remote.stdout) == revised
        export_request = ExportRequest(
            kind="work_item", identifier=item_id, options={"profile": "definition"}
        ).model_dump_json()
        command = ["export", "--input", "-"]
        local_export = CliRunner().invoke(
            command_line, [*embedded, *command], input=export_request
        )
        remote_export = CliRunner().invoke(
            command_line, [*remote_args, *command], input=export_request
        )
        assert local_export.exit_code == 0, local_export.output
        assert remote_export.exit_code == 0, remote_export.output
        local_package = json.loads(local_export.stdout)
        remote_package = json.loads(remote_export.stdout)
        assert local_package["manifest"]["scope"] == remote_package["manifest"]["scope"]
        assert local_package["resources"] == remote_package["resources"]
        assert local_package["manifest"]["scope"]["roots"] == [
            {"kind": "work_item", "id": str(item_id)}
        ]

        headers = {"Authorization": f"Bearer {bearer}"}
        collections = f"/api/v1/workspaces/{scope}/collections"
        created = service.post(collections, headers=headers, json={"name": "Release"})
        assert created.status_code == 201, created.text
        uri = created.headers["Location"]
        member = service.post(
            f"{uri}/members", headers=headers, json={"work_item_id": str(item_id)}
        )
        assert member.status_code == 201, member.text
        listed = service.get(f"{uri}/members", headers=headers).json()
        assert listed["items"][0]["item"] == revised
        deletion = service.delete(
            member.headers["Location"],
            headers={**headers, "If-Match": member.headers["ETag"]},
        )
        assert deletion.status_code == 200, deletion.text
        assert service.get(f"{uri}/members", headers=headers).json()["total"] == 0
        with open_work_manager(database) as manager:
            assert manager.list_work_item_memberships(scope, item_id).total == 0
            prerequisite = manager.create_work_item(
                {"title": "Dependency shared with REST", "workspace_id": scope}
            )
        dependencies = f"/api/v1/workspaces/{scope}/dependencies"
        linked = service.post(
            dependencies,
            headers=headers,
            json={
                "dependent_id": str(item_id),
                "prerequisite_id": str(prerequisite.id),
            },
        )
        assert linked.status_code == 201, linked.text
        queue = f"/api/v1/workspaces/{scope}/work-items/{item_id}"
        readiness = service.get(queue + "/readiness", headers=headers)
        assert readiness.status_code == 200, readiness.text
        assert readiness.json()["unsatisfied_count"] == 1
        parents = service.get(queue + "/prerequisites", headers=headers)
        assert parents.status_code == 200, parents.text
        assert parents.json()["items"][0]["relationship"] == linked.json()
        cycle = service.post(
            dependencies,
            headers=headers,
            json={
                "dependent_id": str(prerequisite.id),
                "prerequisite_id": str(item_id),
            },
        )
        assert cycle.status_code == 409
        assert cycle.json()["error"]["code"] == ErrorCode.DEPENDENCY_CYCLE


def test_checked_in_openapi_matches_versioned_routes() -> None:
    pytest.importorskip("fastapi")
    import ast
    import json
    from subprocess import run
    from sys import executable
    from typing import get_args

    from fastapi.openapi.models import OpenAPI, PathItem

    from work_manager.application.bulk.models import BulkCommandType, BulkWorkAction
    from work_manager.interfaces.generate_rest_client import ClientSource
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    path = Path(__file__).resolve().parents[1] / "work-manager.openapi.json"
    published: object = json.loads(path.read_bytes())
    server = create_app(ServerSettings()).openapi()
    assert published == server
    validation = run(
        [executable, "-m", "openapi_spec_validator", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert validation.returncode == 0, validation.stdout + validation.stderr
    contract = OpenAPI.model_validate(published)
    assert contract.openapi == "3.1.0"
    schemas = server["components"]["schemas"]
    bulk_command = schemas["BulkOperationRequest"]["properties"]["commands"]["items"]
    assert set(bulk_command["discriminator"]["mapping"]) == set(
        get_args(BulkCommandType)
    )
    selection = schemas["BulkWorkMutationRequest"]
    assert set(selection["discriminator"]["mapping"]) == set(get_args(BulkWorkAction))
    identifiers: set[str] = set()
    for route, value in (contract.paths or {}).items():
        item = PathItem.model_validate(value)
        for operation in (item.get, item.post, item.patch, item.delete):
            if operation is None:
                continue
            assert (
                operation.operationId is not None
                and operation.operationId not in identifiers
            )
            identifiers.add(operation.operationId)
            assert operation.summary and operation.description, operation.operationId
            for status in ("413", "415", "429", "500", "503"):
                assert status in (operation.responses or {}), operation.operationId
            if route.startswith("/api/v1/"):
                assert operation.security == [{"WorkManagerBearer": []}]

    bindings = path.parent / "src/work_manager/interfaces/rest_client.py"

    def non_imports(source: str) -> list[str]:
        return [
            ast.dump(node)
            for node in ast.parse(source).body
            if not isinstance(node, (ast.Import, ast.ImportFrom))
        ]

    checked_in = bindings.read_text()
    assert non_imports(checked_in) == non_imports(ClientSource().render())
    from work_manager.interfaces.rest_client import RESTOperations

    assert identifiers == {
        name for name in vars(RESTOperations) if not name.startswith("_")
    }


def test_rest_body_limits_and_cli_recovery_confirmation(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("typer")
    import json
    import subprocess
    import sys

    from fastapi.testclient import TestClient
    from httpx import Client

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database = tmp_path / "original.sqlite3"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
    with open_access_admin(database) as admin:
        principal = admin.create_principal("Work editor")
        admin.grant_workspace(
            principal.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (Capability.READ, Capability.WRITE),
        )
        issued = admin.issue_credential(principal.id)

    resources = f"/api/v1/workspaces/{defaults.workspace_id}/work-items"
    headers = {"Authorization": f"Bearer {issued.token.get_secret_value()}"}
    app = create_app(ServerSettings(database=database, maximum_request_bytes=128))
    with TestClient(app) as transport:
        http = cast(Client, transport)
        assert http.get("/health/live").status_code == 200
        assert http.get("/health/ready").status_code == 200
        too_large = http.post(resources, headers=headers, json={"title": "a" * 256})
        assert too_large.status_code == 413, too_large.text
        assert too_large.json()["error"]["code"] == ErrorCode.REQUEST_PAYLOAD_TOO_LARGE
        assert (
            too_large.headers["X-Request-ID"] == too_large.json()["error"]["request_id"]
        )
        media = http.post(
            resources, headers={**headers, "Content-Type": "text/plain"}, content="{}"
        )
        assert media.status_code == 415, media.text
        assert media.json()["error"]["code"] == ErrorCode.UNSUPPORTED_MEDIA_TYPE
        assert http.get(resources, headers=headers).json()["total"] == 0

    snapshot = tmp_path / "backup.wmbackup"
    target = tmp_path / "restored.sqlite3"
    command = [
        sys.executable,
        "-m",
        "work_manager",
        "--database",
        str(database),
        "--json",
        "backup",
    ]

    def backup_command(
        action: str, *arguments: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*command, action, str(snapshot), *arguments],
            input="",
            capture_output=True,
            text=True,
            check=False,
        )

    created = backup_command("create")
    assert created.returncode == 0, created.stderr
    manifest = json.loads(created.stdout)
    inspected = backup_command("inspect")
    assert inspected.returncode == 0 and json.loads(inspected.stdout) == manifest
    validated = backup_command("validate")
    assert (
        validated.returncode == 0
        and json.loads(validated.stdout)["manifest"] == manifest
    )

    rejected = backup_command("restore", str(target))
    assert rejected.returncode != 0 and rejected.stdout == ""
    assert json.loads(rejected.stderr)["error"]["code"] == ErrorCode.INVALID_REQUEST
    assert not target.exists()

    restored = backup_command("restore", str(target), "--confirm")
    assert restored.returncode == 0, restored.stderr
    assert (
        json.loads(restored.stdout)["restored_stream_generation"]
        != manifest["stream_generation"]
    )
    with open_work_manager(target) as manager:
        assert manager.get_workspace(defaults.workspace_id).id == defaults.workspace_id
        assert manager.list_work_items(defaults.workspace_id).total == 0


def test_workspace_access_reports_the_callers_capabilities(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from httpx import Client

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database = tmp_path / "access.sqlite3"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
    with open_access_admin(database) as admin:
        reader = admin.create_principal("Reader")
        admin.grant_workspace(
            reader.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (Capability.READ, Capability.HISTORY_READ),
        )
        secret = admin.issue_credential(reader.id)

    app = create_app(ServerSettings(database=database))
    headers = {"Authorization": f"Bearer {secret.token.get_secret_value()}"}
    with TestClient(app) as transport:
        client = cast(Client, transport)
        response = client.get(
            f"/api/v1/workspaces/{defaults.workspace_id}/access", headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.json() == {
            "workspace_id": str(defaults.workspace_id),
            "capabilities": ["workspace.history.read", "workspace.read"],
        }
        unauthenticated = client.get(
            f"/api/v1/workspaces/{defaults.workspace_id}/access"
        )
        assert unauthenticated.status_code == 401
