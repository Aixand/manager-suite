from pathlib import Path
from typing import cast

import pytest

from work_manager import ErrorCode, WorkManagerError, open_work_manager


def test_web_build_serves_on_the_same_origin_as_the_rest_api(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from httpx import Client

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database = tmp_path / "installation.sqlite"
    with open_work_manager(database) as manager:
        manager.initialize_storage()
    web_dist = tmp_path / "dist"
    assets = web_dist / "assets"
    assets.mkdir(parents=True)
    index = '<html><script src="/app/assets/main.js"></script></html>'
    (web_dist / "index.html").write_text(index, encoding="utf-8")
    (assets / "main.js").write_text("console.log('Work Manager');", encoding="utf-8")
    settings = ServerSettings(database=database)
    api = create_app(settings)
    app = create_app(settings, web_dist=web_dist)

    assert app.openapi() == api.openapi()
    with TestClient(app) as transport:
        client = cast(Client, transport)
        redirect = client.get("/", follow_redirects=False)
        assert redirect.status_code == 307
        assert redirect.headers["location"] == "/app/"
        assert client.get("/app/").text == index
        assert client.get("/app/assets/main.js").text == "console.log('Work Manager');"
        assert client.get("/app/assets/missing.js").status_code == 404
        assert client.get("/api/v1/workspaces").status_code == 401
        assert client.get("/health/ready").json() == {"status": "ready"}

    with TestClient(api) as transport:
        assert cast(Client, transport).get("/").status_code == 404

    with pytest.raises(WorkManagerError) as invalid:
        create_app(settings, web_dist=tmp_path / "missing-build")
    assert invalid.value.code is ErrorCode.INVALID_SERVER_CONFIGURATION


def test_browser_assets_do_not_compete_for_api_capacity(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from fastapi.testclient import TestClient
    from httpx import Client

    from work_manager.interfaces.http_limits import RequestLimits
    from work_manager.interfaces.settings import ServerSettings

    (tmp_path / "main.js").write_text("export default 42", encoding="utf-8")
    app = FastAPI()
    app.mount("/app", StaticFiles(directory=tmp_path))
    limits = RequestLimits(
        app, ServerSettings(maximum_concurrent_requests=1), serve_web=True
    )
    with TestClient(limits) as transport, limits.capacity:
        client = cast(Client, transport)
        assert client.get("/api/v1/workspaces").status_code == 429
        assert client.get("/app/main.js").text == "export default 42"
        assert client.get("/api/v1/workspaces").status_code == 429
