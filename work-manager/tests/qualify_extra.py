"""Exercise one optional interface from a clean wheel installation."""

import os
from importlib.util import find_spec
from pathlib import Path
from sys import argv

from work_manager import open_work_manager


def qualify_extra(extra: str) -> None:
    database = Path("smoke.sqlite")
    assert not database.exists()
    with open_work_manager(database) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        item = manager.create_work_item({"title": "Installed extra package smoke"})

    if extra == "server":
        import uvicorn

        from work_manager.interfaces.rest import create_app
        from work_manager.interfaces.settings import ServerSettings

        assert find_spec("httpx") is None and find_spec("mcp") is None
        app = create_app(ServerSettings(database=database))
        assert any("/work-items" in path for path in app.openapi()["paths"])
        assert uvicorn.Config(app).app is app
    elif extra == "client":
        import httpx

        from work_manager.access_admin import open_access_admin
        from work_manager.application.outputs import export_work_item
        from work_manager.client import WorkManagerClient

        assert find_spec("fastapi") is None and find_spec("mcp") is None

        def forward(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith(f"/work-items/{item.id}")
            return httpx.Response(200, json=export_work_item(item))

        with open_access_admin(database) as admin:
            principal = admin.create_principal("Client package reader")
            credential = admin.issue_credential(principal.id).token
        with WorkManagerClient(
            "http://127.0.0.1", credential, transport=httpx.MockTransport(forward)
        ) as client:
            assert client.work.get(scope, item.id)["id"] == str(item.id)
    elif extra == "mcp":
        import anyio
        from mcp.shared.memory import create_connected_server_and_client_session

        from work_manager.access_admin import open_access_admin
        from work_manager.application.access import Capability
        from work_manager.interfaces.execution import open_public_application
        from work_manager.interfaces.mcp import Runtime, create_server
        from work_manager.interfaces.settings import ServerSettings

        assert find_spec("typer") is None
        with open_access_admin(database) as admin:
            principal = admin.create_principal("Installed package reader")
            admin.grant_workspace(
                principal.id, scope, item.created_by, (Capability.READ,)
            )
            credential = admin.issue_credential(principal.id).token

        async def run_probe() -> None:
            with open_public_application(database) as gateway:
                runtime = Runtime(gateway, ServerSettings(database=database))
                server = create_server(runtime, credential.get_secret_value)
                async with create_connected_server_and_client_session(
                    server
                ) as session:
                    result = await session.call_tool(
                        "work_get",
                        {"workspace_id": str(scope), "work_item_id": str(item.id)},
                    )
                    assert not result.isError and result.structuredContent is not None
                    assert result.structuredContent["id"] == str(item.id)

        anyio.run(run_probe)
    elif extra == "cli":
        from subprocess import run
        from sys import executable

        assert find_spec("fastapi") is None and find_spec("mcp") is None
        check = run(
            [
                str(
                    Path(executable).with_name(
                        "work-manager.exe" if os.name == "nt" else "work-manager"
                    )
                ),
                "--database",
                str(database),
                "--workspace",
                str(scope),
                "--json",
                "work",
                "get",
                str(item.id),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert check.returncode == 0, check.stderr
        assert str(item.id) in check.stdout
    else:
        raise ValueError(extra)
    print(extra, "installed smoke passed")


if __name__ == "__main__":
    qualify_extra(argv[1])
