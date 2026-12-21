"""Exercise authorization and OAuth over disposable loopback listeners."""

import asyncio
import json
import logging
import socket
import ssl
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, closing
from io import StringIO
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from typing import cast
from urllib.parse import parse_qs
from uuid import UUID

import httpx
import uvicorn
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from work_manager import open_work_manager
from work_manager.access_admin import open_access_admin
from work_manager.application.access import Capability
from work_manager.interfaces.mcp_http import OAuthSettings, create_http_app
from work_manager.interfaces.rest import create_app
from work_manager.interfaces.settings import ServerSettings


def exercise_rest(
    database: Path, workspace: UUID, first: str, second: str, expired: str
) -> None:
    stream = StringIO()
    logger = logging.getLogger()
    handler = logging.StreamHandler(stream)
    logger.addHandler(handler)
    try:
        path = f"/api/v1/workspaces/{workspace}/work-items"
        with TestClient(create_app(ServerSettings(database=database))) as transport:
            client = cast(httpx.Client, transport)
            options = {"Idempotency-Key": "shared-caller-key"}
            left = {**options, "Authorization": f"Bearer {first}"}
            right = {**options, "Authorization": f"Bearer {second}"}
            first_created = client.post(
                path, headers=left, json={"title": "Caller one"}
            )
            assert first_created.status_code == 201
            second_created = client.post(
                path, headers=right, json={"title": "Caller two"}
            )
            assert second_created.status_code == 201
            assert first_created.json()["id"] != second_created.json()["id"]
            assert (
                client.post(path, headers=left, json={"title": "Caller one"}).json()[
                    "id"
                ]
                == first_created.json()["id"]
            )
            conflict = client.post(
                path, headers=left, json={"title": "Conflicting request"}
            )
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
            deny = client.get(path, headers={"Authorization": f"Bearer {expired}"})
            assert (
                deny.status_code == 401
                and deny.json()["error"]["code"] == "CREDENTIAL_EXPIRED"
            )
            assert all(
                token not in conflict.text + deny.text
                for token in (first, second, expired)
            )
    finally:
        logger.removeHandler(handler)
    assert all(token not in stream.getvalue() for token in (first, second, expired))


@asynccontextmanager
async def listener(
    app: Starlette, bound_socket: socket.socket, directory: Path
) -> AsyncGenerator[None]:
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            log_config=None,
            access_log=False,
            ssl_keyfile=str(directory / "key.pem"),
            ssl_certfile=str(directory / "cert.pem"),
        )
    )
    task = asyncio.create_task(server.serve(sockets=[bound_socket]))
    try:
        async with asyncio.timeout(15):
            while not server.started:
                if task.done():
                    task.result()
                    raise RuntimeError("Listener exited before startup")
                await asyncio.sleep(0.02)
        yield
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 20)


def local_socket() -> socket.socket:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    return listener


async def exercise_mcp(
    database: Path, workspace: UUID, principal: UUID, item: UUID, directory: Path
) -> tuple[int, str]:
    with (
        closing(local_socket()) as identity_socket,
        closing(local_socket()) as work_socket,
    ):
        issuer = f"https://127.0.0.1:{identity_socket.getsockname()[1]}"
        resource = f"https://127.0.0.1:{work_socket.getsockname()[1]}/mcp"
        observed: list[bool] = []

        async def introspection(request: Request) -> JSONResponse:
            assert request.headers["authorization"].startswith("Basic ")
            submitted = parse_qs((await request.body()).decode())["token"][0]
            observed.append(submitted == "local-probe-token")
            return JSONResponse(
                {
                    "active": observed[-1],
                    "iss": issuer + "/",
                    "sub": "local-test-user",
                    "aud": resource,
                    "exp": int(time.time()) + 120,
                    "scope": "work-manager.mcp",
                    "client_id": "test-client",
                }
            )

        identity = Starlette(
            routes=[Route("/introspect", introspection, methods=["POST"])]
        )
        settings = OAuthSettings.model_validate(
            {
                "issuer_url": issuer,
                "resource_url": resource,
                "introspection_url": issuer + "/introspect",
                "subject_principals": {"local-test-user": str(principal)},
            }
        )
        tls = ssl.create_default_context(cafile=str(directory / "cert.pem"))
        app = create_http_app(
            ServerSettings(
                database=database,
                tls_certificate=directory / "cert.pem",
                tls_private_key=directory / "key.pem",
            ),
            settings,
            "test-resource-server",
            SecretStr("synthetic-introspection-credential"),
            introspection_transport=httpx.AsyncHTTPTransport(verify=tls),
        )
        async with (
            listener(identity, identity_socket, directory),
            listener(app, work_socket, directory),
        ):
            async with httpx.AsyncClient(
                verify=tls,
                headers={"Authorization": "Bearer local-probe-token"},
                trust_env=False,
            ) as client:
                async with streamable_http_client(resource, http_client=client) as (
                    incoming,
                    outgoing,
                    _,
                ):
                    async with ClientSession(incoming, outgoing) as session:
                        external = await session.initialize()
                        assert external.protocolVersion == "2025-11-25"
                        tools = await session.list_tools()
                        assert len(tools.tools) == 49
                        args = {
                            "workspace_id": str(workspace),
                            "work_item_id": str(item),
                        }
                        result = await session.call_tool("work_get", args)
                        assert (
                            not result.isError and result.structuredContent is not None
                        )
                        assert result.structuredContent["id"] == str(item)
                        with open_access_admin(database) as admin:
                            admin.revoke_workspace(principal, workspace)
                        rejected = await session.call_tool("work_get", args)
                        assert (
                            rejected.isError and rejected.structuredContent is not None
                        )
                        assert (
                            rejected.structuredContent["error"]["code"]
                            == "WORKSPACE_ACCESS_DENIED"
                        )
        assert observed and all(observed)
        return len(tools.tools), str(external.protocolVersion)


def main() -> None:
    from datetime import UTC, datetime, timedelta

    with TemporaryDirectory(prefix="work-manager-live-security-") as directory:
        root = Path(directory)
        run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                str(root / "key.pem"),
                "-out",
                str(root / "cert.pem"),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        database = root / "security.sqlite"
        with open_work_manager(database) as manager:
            defaults = manager.initialize_storage().defaults
            item = manager.create_work_item({"title": "Read over live MCP TLS"})
        with open_access_admin(database) as admin:
            principals = [
                admin.create_principal(f"Test principal {number}")
                for number in range(2)
            ]
            credentials: list[str] = []
            for principal in principals:
                admin.grant_workspace(
                    principal.id,
                    defaults.workspace_id,
                    defaults.system_actor_id,
                    (Capability.READ, Capability.WRITE),
                )
                credentials.append(
                    admin.issue_credential(principal.id).token.get_secret_value()
                )
            expiry = datetime.now(UTC) + timedelta(seconds=2)
            expired = admin.issue_credential(
                principals[0].id, expires_at=expiry
            ).token.get_secret_value()
        time.sleep(2.1)
        exercise_rest(
            database, defaults.workspace_id, credentials[0], credentials[1], expired
        )
        tool_count, protocol = asyncio.run(
            exercise_mcp(
                database, defaults.workspace_id, principals[0].id, item.id, root
            )
        )
    print(
        json.dumps(
            {
                "local_rest": {
                    "cross_principal_idempotency": "passed",
                    "token_expiry": "passed",
                    "token_absent_from_errors_and_logs": "passed",
                },
                "live_streamable_http": {
                    "tls_verified": True,
                    "https_introspection": True,
                    "protocol": protocol,
                    "tool_count": tool_count,
                    "revoked_grant_denied": True,
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
