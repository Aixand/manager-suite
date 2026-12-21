from pathlib import Path
from typing import cast
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from work_manager import ErrorCode, WorkManagerError, open_work_manager
from work_manager.access_admin import open_access_admin
from work_manager.application.access import Capability
from work_manager.interfaces.rest import create_app
from work_manager.interfaces.settings import ServerSettings, load_server_settings


def test_installation_admin_bypasses_neither_workspace_grants_nor_reauthorization(
    tmp_path: Path,
) -> None:
    database = tmp_path / "security.sqlite"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
        old = manager.create_work_item({"title": "Workspace work"})
    with open_access_admin(database) as admin:
        local = admin.create_principal("Workspace editor")
        admin.grant_workspace(
            local.id,
            defaults.workspace_id,
            old.created_by,
            (Capability.READ, Capability.WRITE),
        )
        first = admin.create_principal(
            "Installation administrator", installation_admin=True
        )
        second = admin.create_principal(
            "Independent administrator", installation_admin=True
        )
        credentials = [
            admin.issue_credential(principal.id).token.get_secret_value()
            for principal in (local, first, second)
        ]
        ordinary, creator, other = [
            {"Authorization": f"Bearer {token}", "Idempotency-Key": "same-request"}
            for token in credentials
        ]
    path = "/api/v1/workspaces"
    with TestClient(create_app(ServerSettings(database=database))) as test_client:
        client = cast(httpx.Client, test_client)
        forbidden = client.post(path, headers=ordinary, json={"name": "Cannot create"})
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == ErrorCode.CAPABILITY_REQUIRED
        assert (
            client.get(f"{path}/{defaults.workspace_id}", headers=creator).status_code
            == 403
        )
        created = client.post(
            path, headers=creator, json={"name": "Authorized creation"}
        )
        assert created.status_code == 201, created.text
        workspace = UUID(created.json()["id"])
        replay = client.post(
            path, headers=creator, json={"name": "Authorized creation"}
        )
        assert replay.json()["id"] == str(workspace)
        assert client.get(f"{path}/{workspace}", headers=creator).status_code == 200
        assert client.get(f"{path}/{workspace}", headers=other).status_code == 403
        independent = client.post(
            path, headers=other, json={"name": "Independent creation"}
        )
        assert independent.status_code == 201 and independent.json()["id"] != str(
            workspace
        )

        with open_access_admin(database) as admin:
            assert admin.revoke_workspace(first.id, workspace)
            admin.set_principal_active(second.id, False)
        revoked = client.post(
            path, headers=creator, json={"name": "Authorized creation"}
        )
        assert revoked.status_code == 403
        assert revoked.json()["error"]["code"] == ErrorCode.WORKSPACE_ACCESS_DENIED
        inactive = client.get(path, headers=other)
        assert inactive.status_code == 401


def test_deployment_settings_validate_tls_and_origin_and_override_order(
    tmp_path: Path,
) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(
        '{"maximum_page_size": 9, "host": "localhost"}', encoding="utf-8"
    )
    selected = load_server_settings(
        config_file=settings,
        environment={"WORK_MANAGER_MAXIMUM_PAGE_SIZE": "10"},
        overrides={"maximum_page_size": 11},
    )
    assert selected.maximum_page_size == 11 and selected.host == "localhost"
    for invalid in (
        {"host": "0.0.0.0"},
        {"tls_certificate": str(tmp_path / "only-cert.pem")},
        {"cors_origins": ["*"]},
    ):
        with pytest.raises(WorkManagerError) as failure:
            load_server_settings(overrides=invalid, environment={})
        assert failure.value.code == ErrorCode.INVALID_SERVER_CONFIGURATION
