from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import connect
from typing import cast

import httpx
from alembic import command
from fastapi.testclient import TestClient

from work_manager import InstallationAdmin, open_work_manager
from work_manager.access_admin import open_access_admin
from work_manager.application.access import Capability
from work_manager.config import database_url
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.interfaces.rest import create_app
from work_manager.interfaces.settings import ServerSettings
from work_manager.persistence.database import create_database_engine, migration_config


def test_migration_preserves_populated_installation(tmp_path: Path) -> None:
    database = tmp_path / "previous.sqlite"
    with open_work_manager(database) as manager:
        scope = manager.initialize_storage().defaults.workspace_id
        work = manager.create_work_item({"title": "Populated migration"})
        subscription = manager.create_event_subscription(scope, "Upgrade consumer")
        trigger = manager.create_saved_view(
            scope,
            {
                "name": "Before upgrading",
                "filter": {"grammar_version": 1, "family": "work_item"},
            },
        )
        current = manager.update_work_item(
            scope, work.id, {"description": "Before upgrading"}, work.version
        )
        decision = manager.create_adr(
            {
                "title": "Original adoption",
                "details": {
                    "decision": "Keep history",
                    "rationale": "Support migration",
                },
            }
        )
        decision = manager.accept_decision(scope, decision.id, decision.version)
        evidence = manager.register_evidence(
            {
                "work_item_id": current.id,
                "definition_revision": current.definition_revision,
                "kind": "review",
                "title": "Recorded migration evidence",
                "summary": "Known before upgrade",
            }
        )
        assessment = manager.assess_work_outcome(
            {
                "work_item_id": current.id,
                "definition_revision": current.definition_revision,
                "result": "achieved",
                "rationale": "Reviewed",
                "evidence_ids": [evidence.id],
                "expected_assessment_id": None,
            }
        )
        template = manager.create_work_template(
            scope, {"name": "Maintenance", "definition": {"title": "Review history"}}
        )
        scheduled = datetime(2030, 1, 1, tzinfo=UTC)
        recurrence = manager.create_recurrence(
            scope,
            {
                "name": "Maintenance",
                "template_id": template.id,
                "starts_at": scheduled,
                "schedule": {
                    "frequency": "daily",
                    "timezone": "UTC",
                    "local_time": "00:00",
                },
            },
        )
        occurrence = manager.materialize_recurrence_occurrence(
            scope, recurrence.id, scheduled, as_of=scheduled
        )
        pending = manager.poll_event_subscription(scope, subscription.id)
        assert pending.acknowledgement is not None
        checkpoint = manager.acknowledge_event_batch(
            scope, subscription.id, pending.acknowledgement
        )
        events = manager.list_domain_events(scope).events
        ref = ResourceRef(ResourceKind.WORK_ITEM, work.id)
        old_revision = manager.get_resource_revision(scope, ref, work.version)
    engine = create_database_engine(database_url(database))
    try:
        with engine.begin() as connection:
            previous = migration_config()
            previous.attributes["connection"] = connection
            command.downgrade(previous, "0014")
    finally:
        engine.dispose()
    with open_work_manager(database) as manager:
        manager.initialize_storage()
        assert manager.get_work_item(scope, work.id) == current
        assert manager.get_resource_revision(scope, ref, work.version) == old_revision
        assert manager.get_saved_view(scope, trigger.id) == trigger
        assert manager.get_decision(scope, decision.id) == decision
        assert manager.get_evidence(scope, evidence.id) == evidence
        assert manager.get_outcome_assessment(scope, assessment.id) == assessment
        assert manager.list_recurrence_occurrences(scope, recurrence.id).items == [
            occurrence
        ]
        assert manager.list_domain_events(scope).events == events
        after = manager.get_subscription_position(scope, subscription.id)
        assert after.version == checkpoint.version
        assert after.stream_generation == checkpoint.stream_generation
        assert manager.poll_event_subscription(scope, subscription.id).events == ()
        assert manager.check_history_integrity(scope).valid
    with closing(connect(database)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()


def test_backup_restores_access_state_at_backup_time(tmp_path: Path) -> None:
    database = tmp_path / "source.sqlite"
    recovered = tmp_path / "recovered.sqlite"
    backup = tmp_path / "backup"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
        item = manager.create_work_item({"title": "Protected content"})
    with open_access_admin(database) as admin:
        reader = admin.create_principal("Backup reader")
        admin.grant_workspace(
            reader.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (Capability.READ,),
        )
        issued = admin.issue_credential(reader.id)
    installation = InstallationAdmin(database)
    installation.create_backup(backup)
    with open_access_admin(database) as admin:
        admin.revoke_credential(issued.credential.id)
    installation.restore_backup(backup, recovered)
    path = f"/api/v1/workspaces/{defaults.workspace_id}/work-items/{item.id}"
    headers = {"Authorization": f"Bearer {issued.token.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as prior:
        assert cast(httpx.Client, prior).get(path, headers=headers).status_code == 401
    with TestClient(create_app(ServerSettings(database=recovered))) as restored:
        response = cast(httpx.Client, restored).get(path, headers=headers)
        assert response.status_code == 200 and response.json()["id"] == str(item.id)
