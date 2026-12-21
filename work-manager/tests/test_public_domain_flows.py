import json
import subprocess
import sys
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from pydantic import SecretStr

from work_manager import open_work_manager
from work_manager.access_admin import open_access_admin
from work_manager.application.access import Capability
from work_manager.application.errors import ErrorCode
from work_manager.application.outcomes.validation import RegisterEvidence
from work_manager.application.validation import Pagination


@pytest.fixture
def installation(tmp_path: Path) -> tuple[Path, UUID, SecretStr, SecretStr]:
    database = tmp_path / "domain-interfaces.sqlite3"
    with open_work_manager(database) as manager:
        defaults = manager.initialize_storage().defaults
    with open_access_admin(database) as admin:
        editor = admin.create_principal("Domain editor")
        reader = admin.create_principal("Domain reader")
        admin.grant_workspace(
            editor.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (Capability.READ, Capability.WRITE, Capability.HISTORY_READ),
        )
        admin.grant_workspace(
            reader.id,
            defaults.workspace_id,
            defaults.system_actor_id,
            (Capability.READ,),
        )
        write_credential = admin.issue_credential(editor.id).token
        read_credential = admin.issue_credential(reader.id).token
    return database, defaults.workspace_id, write_credential, read_credential


def test_decision_contracts_across_rest_mcp_cli_and_sdk(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    pytest.importorskip("typer")
    import anyio
    import httpx
    from fastapi.testclient import TestClient
    from mcp.shared.memory import create_connected_server_and_client_session

    from work_manager.client import RemoteError, WorkManagerClient
    from work_manager.interfaces.execution import open_public_application
    from work_manager.interfaces.knowledge import DecisionSupersession
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, write_credential, read_credential = installation
    editor, reader = (
        write_credential.get_secret_value(),
        read_credential.get_secret_value(),
    )
    settings = ServerSettings(database=database)
    base = f"/api/v1/workspaces/{workspace}"
    with open_work_manager(database) as manager:
        other = manager.create_document(
            {"title": "Document outside the decision route"}
        )
    with TestClient(create_app(settings)) as transport:
        rest = cast(httpx.Client, transport)
        created = rest.post(
            f"{base}/knowledge",
            headers={"Authorization": f"Bearer {editor}"},
            json={
                "kind": "decision",
                "title": "Database choice",
                "details": {"decision": "SQLite", "rationale": "One local database"},
            },
        )
        assert created.status_code == 201, created.text
        identifier = UUID(created.json()["id"])
        assert created.headers["ETag"] == '"1"'
        patch = {"patch": {"title": "SQLite database choice"}}
        wrong = rest.patch(
            f"{base}/decisions/{other.id}",
            headers={"Authorization": f"Bearer {editor}", "If-Match": '"1"'},
            json=patch,
        )
        assert wrong.status_code == 404
        assert wrong.json()["error"]["code"] == ErrorCode.KNOWLEDGE_RECORD_NOT_FOUND
        updated = rest.patch(
            f"{base}/decisions/{identifier}",
            headers={"Authorization": f"Bearer {editor}", "If-Match": '"1"'},
            json=patch,
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["title"] == "SQLite database choice"
        version = updated.json()["version"]

        async def accept_with_mcp() -> None:
            with open_public_application(database) as gateway:
                runtime = Runtime(gateway, settings)
                server = create_server(runtime, lambda: editor)
                async with create_connected_server_and_client_session(server) as mcp:
                    args = {
                        "workspace_id": str(workspace),
                        "decision_id": str(identifier),
                        "action": "accept",
                        "expected_version": version,
                    }
                    accepted = await mcp.call_tool("decision_transition", args)
                    assert not accepted.isError, accepted
                    assert accepted.structuredContent is not None
                    assert accepted.structuredContent["details"]["status"] == "accepted"
                    repeated = await mcp.call_tool("decision_transition", args)
                    assert repeated.isError
                    assert repeated.structuredContent is not None
                    assert (
                        repeated.structuredContent["error"]["code"]
                        == ErrorCode.VERSION_CONFLICT
                    )

        anyio.run(accept_with_mcp)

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
            "http://127.0.0.1", editor, transport=httpx.MockTransport(forward)
        ) as client:
            original = client.knowledge.accepted_snapshot(workspace, identifier)
            with pytest.raises(RemoteError) as immutable:
                client.knowledge.update(
                    workspace,
                    identifier,
                    {"details": {"decision": "Replace implicitly"}},
                    version + 1,
                )
            assert immutable.value.code == ErrorCode.ACCEPTED_DECISION_IMMUTABLE

            replacement = client.knowledge.propose_decision(
                workspace,
                {
                    "title": "Storage revision",
                    "details": {
                        "decision": "SQLite with separate backups",
                        "rationale": "Keep a recoverable copy",
                    },
                },
            )
            replacement_id = UUID(replacement["id"])
            cli = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "work_manager",
                    "--database",
                    str(database),
                    "--workspace",
                    str(workspace),
                    "--json",
                    "decision",
                    "accept",
                    str(replacement_id),
                    "--expected-version",
                    "1",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            assert not cli.stderr
            assert json.loads(cli.stdout)["details"]["status"] == "accepted"
            superseded = client.knowledge.supersede_decision(
                workspace,
                identifier,
                DecisionSupersession(
                    replacement_decision_id=replacement_id,
                    expected_version=version + 1,
                    expected_replacement_version=2,
                    reason="Backup strategy is now explicit",
                ),
            )
            assert superseded["previous_decision"]["details"]["status"] == "superseded"
            assert client.knowledge.accepted_snapshot(workspace, identifier) == original
            current = client.rest.get_current_decision(workspace, identifier)
            assert current is not None and current["id"] == str(replacement_id)
            chain = client.rest.get_decision_supersession_chain(
                workspace, identifier, limit=2
            )
            assert [row["id"] for row in chain["records"]] == [
                str(identifier),
                str(replacement_id),
            ]
            successors = client.rest.list_decision_supersession_links(
                workspace, identifier, "successors"
            )
            assert successors["items"] == chain["relationships"]

        no_history = rest.get(
            f"{base}/decisions/{identifier}/accepted-snapshot",
            headers={"Authorization": f"Bearer {reader}"},
        )
        assert no_history.status_code == 403
        assert (
            rest.get(
                f"{base}/decisions/{identifier}/chain",
                headers={"Authorization": f"Bearer {reader}"},
            ).status_code
            == 403
        )


def test_adr_markdown_preserves_related_work_pages_and_history_access(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.client import WorkManagerClient
    from work_manager.interfaces.reporting import ADRMarkdownRequest
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    titles = ("Local database", "Managed database")
    with open_work_manager(database) as manager:
        decision = manager.create_adr(
            {"title": "Storage", "details": {"decision": "Use SQLite"}}
        )
        items = [manager.create_work_item({"title": title}) for title in titles]
        for work in items:
            manager.create_relationship(
                {
                    "kind": "relates_to",
                    "source": {"kind": "knowledge_record", "id": decision.id},
                    "target": {"kind": "work_item", "id": work.id},
                }
            )
        manager.archive_work_item(workspace, items[1].id, items[1].version)
        pages: list[Pagination] = [{"limit": 1, "offset": offset} for offset in (0, 1)]
        embedded = [
            manager.render_adr_markdown(workspace, decision.id, related_work_page=page)
            for page in pages
        ]
        expected_titles = [
            {title for title in titles if title in text} for text in embedded
        ]
        assert expected_titles[0] | expected_titles[1] == set(titles)
        assert all(len(titles_on_page) == 1 for titles_on_page in expected_titles)

    requests = [
        ADRMarkdownRequest(
            decision_id=decision.id, include_archived=False, related_work_page=page
        )
        for page in pages
    ]
    endpoint = f"/api/v1/workspaces/{workspace}/reports/adr/markdown"
    with TestClient(create_app(ServerSettings(database=database))) as listener:
        transport = cast(httpx.Client, listener)

        def forward(request: httpx.Request) -> httpx.Response:
            return transport.request(
                request.method,
                request.url.raw_path.decode(),
                headers=request.headers,
                content=request.read(),
            )

        denied = transport.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {reader.get_secret_value()}",
                "Content-Type": "application/json",
            },
            content=requests[0].model_dump_json(),
        )
        assert denied.status_code == 403, denied.text
        assert denied.json()["error"]["code"] == ErrorCode.CAPABILITY_REQUIRED

        with WorkManagerClient(
            "http://127.0.0.1", editor, transport=httpx.MockTransport(forward)
        ) as client:
            assert client.reports.adr_markdown(workspace, requests[0]) == embedded[0]
            assert (
                client.rest.render_adr_markdown(workspace, command=requests[1])
                == embedded[1]
            )

    with TestClient(
        create_app(ServerSettings(database=database, maximum_export_bytes=16))
    ) as listener:
        bounded = cast(httpx.Client, listener).post(
            endpoint,
            headers={
                "Authorization": f"Bearer {editor.get_secret_value()}",
                "Content-Type": "application/json",
            },
            content=requests[0].model_dump_json(),
        )
        assert bounded.json()["error"]["code"] == ErrorCode.EXPORT_LIMIT_EXCEEDED


def test_rest_and_mcp_share_work_lifecycle_graph_validation_and_committed_events(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    import anyio
    import httpx
    from fastapi.testclient import TestClient
    from mcp.shared.memory import create_connected_server_and_client_session

    from work_manager.core.events import DomainEventType
    from work_manager.interfaces.execution import open_public_application
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        lifecycle = manager.get_workspace_lifecycle(workspace).defaults
        actor = manager.get_workspace_defaults(workspace).system_actor_id
        private_workspace = manager.create_workspace({"name": "Private"})
        private = manager.create_work_item(
            {"title": "Private work", "workspace_id": private_workspace.id}
        )
    settings = ServerSettings(database=database)
    base = f"/api/v1/workspaces/{workspace}"
    scope = {"workspace_id": str(workspace)}
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    reason = "Begin qualification"
    target = str(lifecycle.start_status_id)

    with TestClient(create_app(settings)) as listener:
        http = cast(httpx.Client, listener)
        first = http.post(
            f"{base}/work-items",
            headers={**write, "Idempotency-Key": "rest-create"},
            json={"title": "Created through REST"},
        )
        assert first.status_code == 201, first.text
        primary = first.json()
        first_action = f"{base}/work-items/{primary['id']}/actions/transition"
        rest_transition = {"target_status_id": target, "expected_version": 1}
        started = http.post(
            first_action, headers=write, json={**rest_transition, "reason": reason}
        )
        assert started.status_code == 200, started.text
        assert started.json()["status_id"] == target
        rest_stale = http.post(first_action, headers=write, json=rest_transition)
        assert rest_stale.status_code == 409, rest_stale.text
        assert rest_stale.json()["error"]["code"] == ErrorCode.VERSION_CONFLICT

        async def exercise() -> UUID:
            with open_public_application(database) as gateway:
                runtime = Runtime(gateway, settings)
                server = create_server(runtime, editor.get_secret_value)
                async with create_connected_server_and_client_session(server) as mcp:
                    create = {
                        **scope,
                        "command": {"title": "Created through MCP"},
                        "idempotency_key": "mcp-create",
                    }
                    created = await mcp.call_tool("work_create", create)
                    assert not created.isError and created.structuredContent is not None
                    second = created.structuredContent
                    assert second["created_by"] == primary["created_by"] == str(actor)
                    repetition = http.post(
                        f"{base}/work-items",
                        headers={**write, "Idempotency-Key": "mcp-create"},
                        json=create["command"],
                    )
                    assert repetition.status_code == 201
                    assert repetition.json() == second

                    advanced = await mcp.call_tool(
                        "work_transition",
                        {
                            **scope,
                            **rest_transition,
                            "reason": reason,
                            "work_item_id": second["id"],
                        },
                    )
                    assert (
                        not advanced.isError and advanced.structuredContent is not None
                    )
                    assert advanced.structuredContent["status_id"] == target
                    stale = await mcp.call_tool(
                        "work_transition",
                        {**scope, **rest_transition, "work_item_id": primary["id"]},
                    )
                    assert stale.isError and stale.structuredContent is not None
                    assert (
                        stale.structuredContent["error"]["code"]
                        == (rest_stale.json()["error"]["code"])
                    )
                    restricted = await mcp.call_tool(
                        "work_get", {**scope, "work_item_id": str(private.id)}
                    )
                    assert (
                        restricted.isError and restricted.structuredContent is not None
                    )
                    assert restricted.structuredContent["error"]["code"] == (
                        ErrorCode.RESOURCE_NOT_FOUND
                    )

                    left = {"kind": "work_item", "id": primary["id"]}
                    right = {"kind": "work_item", "id": second["id"]}
                    dependency = {"kind": "depends_on", "source": left, "target": right}
                    edge = http.post(
                        f"{base}/relationships", headers=write, json=dependency
                    )
                    assert edge.status_code == 201, edge.text
                    inverse = {**dependency, "source": right, "target": left}
                    cycle = http.post(
                        f"{base}/relationships", headers=write, json=inverse
                    )
                    assert cycle.status_code == 409
                    assert cycle.json()["error"]["code"] == ErrorCode.DEPENDENCY_CYCLE
                    rejected = await mcp.call_tool(
                        "work_manage_relationship",
                        {**scope, "command": {"action": "create", "values": inverse}},
                    )
                    assert rejected.isError and rejected.structuredContent is not None
                    assert (
                        rejected.structuredContent["error"]["code"]
                        == (cycle.json()["error"]["code"])
                    )
                    query = {
                        "root": left,
                        "query": {
                            "relationship_kinds": ["depends_on"],
                            "maximum_nodes": 2,
                            "maximum_edges": 1,
                            "maximum_depth": 1,
                            "include_paths": True,
                        },
                    }
                    rest_traversal = http.post(
                        f"{base}/relationships/traverse", headers=write, json=query
                    )
                    assert rest_traversal.status_code == 200, rest_traversal.text
                    observed = await mcp.call_tool(
                        "work_traverse_relationships", {**scope, "traversal": query}
                    )
                    assert not observed.isError
                    assert observed.structuredContent == rest_traversal.json()
                    assert rest_traversal.json()["paths"]

                with open_work_manager(database) as manager:
                    revision = manager.get_latest_resource_revision(
                        workspace, {"kind": "work_item", "id": UUID(primary["id"])}
                    )
                historical_root = {"root": {"kind": "revision", "id": str(revision.id)}}
                history_denied = http.post(
                    f"{base}/relationships/traverse",
                    headers={"Authorization": f"Bearer {reader.get_secret_value()}"},
                    json=historical_root,
                )
                assert history_denied.status_code == 403
                denied_code = history_denied.json()["error"]["code"]
                assert denied_code == ErrorCode.CAPABILITY_REQUIRED
                read_only = create_server(runtime, reader.get_secret_value)
                async with create_connected_server_and_client_session(read_only) as mcp:
                    denied = await mcp.call_tool(
                        "work_traverse_relationships",
                        {**scope, "traversal": historical_root},
                    )
                    assert denied.isError and denied.structuredContent is not None
                    assert denied.structuredContent["error"]["code"] == denied_code
                return UUID(second["id"])

        identifiers = [UUID(primary["id"]), anyio.run(exercise)]

    with open_work_manager(database) as manager:
        for identifier in identifiers:
            history = manager.list_lifecycle_history(workspace, identifier)
            assert history.total == 1
            entry = history.items[0]
            assert entry.reason == reason and entry.actor_id == actor
            assert entry.version == 2
        assert manager.list_relationships(workspace, {"kind": "depends_on"}).total == 1
        events = manager.list_domain_events(
            workspace, filters={"subject_ids": identifiers}
        )
        for identifier in identifiers:
            emitted = [
                event for event in events.events if event.subject.id == identifier
            ]
            assert [
                (event.event_type, event.resource_version) for event in emitted
            ] == [
                (DomainEventType.WORK_ITEM_CREATED, 1),
                (DomainEventType.WORK_ITEM_LIFECYCLE_CHANGED, 2),
            ]
            assert all(event.actor_id == actor for event in emitted)


def test_evidence_and_outcome_contracts_preserve_baselines(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    import anyio
    import httpx
    from fastapi.testclient import TestClient
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import CallToolResult
    from pydantic import TypeAdapter

    from work_manager.application.discovery.context_models import ContextRequest
    from work_manager.application.outcomes.validation import AssessOutcome
    from work_manager.client import RemoteError, WorkManagerClient
    from work_manager.interfaces.execution import open_public_application
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.outcomes import AddCriterion
    from work_manager.interfaces.reporting import ResourceReportRequest
    from work_manager.interfaces.requests import QueryRequest, VerificationRequest
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, write_credential, read_credential = installation
    editor, reader = (
        write_credential.get_secret_value(),
        read_credential.get_secret_value(),
    )
    settings = ServerSettings(database=database)
    with TestClient(create_app(settings)) as transport:
        rest = cast(httpx.Client, transport)

        def forward(request: httpx.Request) -> httpx.Response:
            response = rest.request(
                request.method,
                request.url.raw_path.decode(),
                content=request.read(),
                headers=request.headers,
            )
            return httpx.Response(
                response.status_code, content=response.content, headers=response.headers
            )

        with WorkManagerClient(
            "http://127.0.0.1", editor, transport=httpx.MockTransport(forward)
        ) as client:
            work = client.work.create(workspace, {"title": "Evidence-backed work"})
            work_id = UUID(work["id"])
            criterion = client.outcomes.create_criterion(
                workspace,
                work_id,
                AddCriterion(
                    criterion={"title": "Pass integration checks"},
                    expected_definition_revision=1,
                ),
            )
            criterion_id = UUID(criterion["id"])
            with pytest.raises(RemoteError) as stale:
                client.outcomes.create_criterion(
                    workspace,
                    work_id,
                    AddCriterion(
                        criterion={"title": "Stale definition"},
                        expected_definition_revision=1,
                    ),
                )
            assert stale.value.code == ErrorCode.DEFINITION_REVISION_MISMATCH
            definition = client.work.get(workspace, work_id).get("definition_revision")
            assert definition == 2
            result = client.outcomes.record_result(
                workspace,
                {
                    "work_item_id": work_id,
                    "definition_revision": definition,
                    "summary": "Done",
                },
            )
            evidence_data: RegisterEvidence = {
                "work_item_id": work_id,
                "definition_revision": definition,
                "title": "Integration output",
                "summary": "All integration checks passed",
                "kind": "test_result",
                "claim": "supporting",
                "work_result_id": UUID(result["id"]),
                "criterion_ids": [criterion_id],
            }
            evidence = client.outcomes.register_evidence(
                workspace,
                evidence_data,
                idempotency_key="integration-output",
            )
            assert (
                client.outcomes.register_evidence(
                    workspace,
                    evidence_data,
                    idempotency_key="integration-output",
                )
                == evidence
            )
            read_only = rest.post(
                f"/api/v1/workspaces/{workspace}/outcome-assessments",
                headers={"Authorization": f"Bearer {reader}"},
                json={
                    "work_item_id": str(work_id),
                    "definition_revision": definition,
                    "result": "achieved",
                    "rationale": "Checked",
                    "expected_assessment_id": None,
                },
            )
            assert read_only.status_code == 403
            assessment_command: AssessOutcome = {
                "work_item_id": work_id,
                "definition_revision": definition,
                "result": "achieved",
                "rationale": "Checks passed",
                "expected_assessment_id": None,
                "work_result_id": UUID(result["id"]),
            }

            async def assess_with_mcp() -> CallToolResult:
                with open_public_application(database) as gateway:
                    runtime = Runtime(gateway, settings)
                    server = create_server(runtime, write_credential.get_secret_value)
                    async with create_connected_server_and_client_session(
                        server
                    ) as mcp:
                        return await mcp.call_tool(
                            "work_assess_outcome",
                            {
                                "workspace_id": str(workspace),
                                "command": TypeAdapter(AssessOutcome).dump_python(
                                    assessment_command, mode="json"
                                ),
                            },
                        )

            with pytest.raises(RemoteError) as premature:
                client.outcomes.assess_outcome(workspace, assessment_command)
            assert premature.value.code == ErrorCode.REQUIRED_CRITERIA_UNSATISFIED
            blocked = anyio.run(assess_with_mcp)
            assert blocked.isError and blocked.structuredContent is not None
            assert blocked.structuredContent["error"]["code"] == premature.value.code
            assessed_criterion = client.outcomes.assess_criterion(
                workspace,
                {
                    "work_item_id": work_id,
                    "definition_revision": definition,
                    "criterion_id": criterion_id,
                    "criterion_revision": criterion["criterion_revision"],
                    "result": "satisfied",
                    "rationale": "Checks passed",
                    "expected_assessment_id": None,
                    "evidence_ids": [UUID(evidence["id"])],
                },
            )
            assessment = anyio.run(assess_with_mcp)
            assert not assessment.isError and assessment.structuredContent is not None
            achieved = client.rest.get_outcome_assessment(
                workspace, UUID(assessment.structuredContent["id"])
            )
            assert achieved == assessment.structuredContent
            accepted = client.outcomes.decide(
                workspace,
                work_id,
                "accept",
                {
                    "definition_revision": definition,
                    "expected_acceptance_id": None,
                    "outcome_assessment_id": UUID(achieved["id"]),
                },
            )
            assert (
                client.outcomes.current_acceptance(workspace, work_id)["record"]
                == accepted
            )
            assert (
                client.outcomes.verification(workspace, work_id)["status"] == "verified"
            )
            evidence_id = UUID(evidence["id"])
            impact = client.outcomes.evidence_invalidation_impact(
                workspace, evidence_id
            )
            assert impact["evidence"] == evidence
            assert impact["assessments"]["total"] >= 1
            canonical = client.outcomes.verification_impact(workspace, work_id)
            assert canonical["definition_revision"] == definition
            assert canonical["verification"]["status"] == "verified"
            assert canonical["stale_assessments"]["items"] == []
            assert client.outcomes.work_view(workspace, "verified")["items"][0][
                "id"
            ] == str(work_id)
            outcome = client.outcomes.work_summary(workspace, work_id, "project")
            assert outcome["by_verification"]["verified"] == 1
            trace = client.reports.outcome(
                workspace, "traceability", VerificationRequest(work_item_id=work_id)
            )
            assert "Pass integration checks" in trace["markdown"]
            assert "criterion_id" in (trace.get("csv") or "")
            with open_work_manager(database) as manager:
                local = manager.export_traceability_matrix(workspace, work_id)
                assert (
                    trace["markdown"] == local.markdown
                    and trace.get("csv") == local.csv
                )
            with WorkManagerClient(
                "http://127.0.0.1", reader, transport=httpx.MockTransport(forward)
            ) as read_client:
                work_report = read_client.reports.resource(
                    workspace, "work", ResourceReportRequest(identifier=work_id)
                )
                assert "Evidence-backed work" in work_report["markdown"]
                with pytest.raises(RemoteError) as denied:
                    read_client.reports.outcome(
                        workspace,
                        "verification",
                        VerificationRequest(work_item_id=work_id),
                    )
                assert denied.value.code == ErrorCode.CAPABILITY_REQUIRED
                with pytest.raises(RemoteError) as denied_impact:
                    read_client.outcomes.evidence_invalidation_impact(
                        workspace, evidence_id
                    )
                assert denied_impact.value.code == ErrorCode.CAPABILITY_REQUIRED
                assert (
                    read_client.outcomes.current_acceptance(workspace, work_id)[
                        "record"
                    ]
                    == accepted
                )
                outcome_query: QueryRequest = {
                    "query": {"grammar_version": 1, "family": "outcome_assessment"},
                }
                current = read_client.query(workspace, outcome_query)
                assert [record["target"]["id"] for record in current["items"]] == [
                    achieved["id"]
                ]
                refinement = rest.post(
                    f"/api/v1/workspaces/{workspace}/work-items/{work_id}/actions/refine",
                    headers={"Authorization": f"Bearer {editor}"},
                    json={
                        "expected_version": client.work.get(workspace, work_id)[
                            "version"
                        ],
                        "patch": {"expected_outcome": "A new requirement"},
                    },
                )
                assert refinement.status_code == 200, refinement.text
                assert read_client.outcomes.current_acceptance(workspace, work_id) == {
                    "state": "stale",
                    "record": None,
                    "diagnostics": [],
                }
                assert (
                    client.outcomes.current_acceptance(workspace, work_id)["record"]
                    == accepted
                )
                assert read_client.query(workspace, outcome_query)["total"] == 0
                assert (
                    client.query(workspace, outcome_query)["items"][0]["target"]["id"]
                    == achieved["id"]
                )
                review: ContextRequest = {
                    "subject": {"kind": "work_item", "id": work_id},
                    "profile": "review",
                }
                ordinary_review = read_client.context(workspace, review)
                redacted = json.dumps(ordinary_review)
                assert achieved["id"] not in redacted and accepted["id"] not in redacted
                assert result["id"] not in redacted
                assert assessed_criterion["id"] not in redacted
                assert "Checks passed" not in redacted
                historical_review = json.dumps(client.context(workspace, review))
                assert achieved["id"] in historical_review
                assert accepted["id"] in historical_review

                async def check_mcp_history_access() -> None:
                    with open_public_application(database) as gateway:
                        server = create_server(
                            Runtime(gateway, settings), read_credential.get_secret_value
                        )
                        async with create_connected_server_and_client_session(
                            server
                        ) as mcp:
                            response = await mcp.call_tool(
                                "work_query",
                                {
                                    "workspace_id": str(workspace),
                                    "query": outcome_query,
                                },
                            )
                            assert not response.isError
                            assert response.structuredContent is not None
                            assert response.structuredContent["total"] == 0
                            context = await mcp.call_tool(
                                "work_get_context",
                                {
                                    "workspace_id": str(workspace),
                                    "context": TypeAdapter(ContextRequest).dump_python(
                                        review, mode="json"
                                    ),
                                },
                            )
                            assert not context.isError
                            assert context.structuredContent is not None
                            exposed = json.dumps(context.structuredContent)
                            assert achieved["id"] not in exposed
                            assert accepted["id"] not in exposed

                anyio.run(check_mcp_history_access)

    with open_work_manager(database) as manager:
        assert (
            manager.get_current_outcome_acceptance(workspace, work_id).record
            is not None
        )
        assert len(manager.list_work_evidence(workspace, work_id).items) == 1


def test_outcome_batches_preserve_baselines_and_idempotency(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.client import RemoteError, WorkManagerClient
    from work_manager.interfaces.outcomes import AddCriterion
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with TestClient(create_app(ServerSettings(database=database))) as transport:
        rest = cast(httpx.Client, transport)

        def forward(request: httpx.Request) -> httpx.Response:
            response = rest.request(
                request.method,
                request.url.raw_path.decode(),
                content=request.read(),
                headers=request.headers,
            )
            return httpx.Response(
                response.status_code, content=response.content, headers=response.headers
            )

        with WorkManagerClient(
            "http://127.0.0.1",
            editor.get_secret_value(),
            transport=httpx.MockTransport(forward),
        ) as client:
            work = UUID(client.work.create(workspace, {"title": "Bulk outcome"})["id"])
            criterion = client.outcomes.create_criterion(
                workspace,
                work,
                AddCriterion(
                    expected_definition_revision=1, criterion={"title": "Checks pass"}
                ),
            )
            criterion_id = UUID(criterion["id"])
            work_path = f"/api/v1/workspaces/{workspace}/work-items/{work}"
            read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
            write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
            baseline = rest.post(
                f"{work_path}/definition/baselines",
                headers=write,
                json={"expected_definition_revision": 2},
            )
            assert baseline.status_code == 200, baseline.text
            assert baseline.json()["definition_revision"] == 2
            with pytest.raises(RemoteError) as failed:
                client.rest.bulk_record_work_results(
                    workspace,
                    command={
                        "commands": [
                            {
                                "work_item_id": work,
                                "definition_revision": 2,
                                "summary": "Valid",
                            },
                            {
                                "work_item_id": work,
                                "definition_revision": 999,
                                "summary": "Invalid baseline",
                            },
                        ]
                    },
                    idempotency_key="results",
                )
            assert failed.value.code == ErrorCode.BATCH_OPERATION_FAILED
            with open_work_manager(database) as manager:
                assert manager.list_work_results(workspace, work).total == 0
            (result,) = client.rest.bulk_record_work_results(
                workspace,
                command={
                    "commands": [
                        {
                            "work_item_id": work,
                            "definition_revision": 2,
                            "summary": "Valid",
                        },
                    ]
                },
                idempotency_key="results",
            )
            evidence_input: RegisterEvidence = {
                "work_item_id": work,
                "definition_revision": 2,
                "title": "Test output",
                "summary": "Checks passed",
                "kind": "test_result",
                "claim": "supporting",
                "work_result_id": UUID(result["id"]),
                "criterion_ids": [criterion_id],
            }
            (evidence,) = client.rest.bulk_register_evidence(
                workspace,
                command={"commands": [evidence_input]},
                idempotency_key="evidence",
            )
            assert client.rest.bulk_register_evidence(
                workspace,
                command={"commands": [evidence_input]},
                idempotency_key="evidence",
            ) == [evidence]
            (assessment,) = client.rest.bulk_assess_acceptance_criteria(
                workspace,
                command={
                    "commands": [
                        {
                            "work_item_id": work,
                            "definition_revision": 2,
                            "criterion_id": criterion_id,
                            "criterion_revision": criterion["criterion_revision"],
                            "result": "satisfied",
                            "rationale": "Verified in checks",
                            "expected_assessment_id": None,
                            "evidence_ids": [UUID(evidence["id"])],
                        }
                    ]
                },
            )
            assert assessment["result"] == "satisfied"
            (outcome,) = client.rest.bulk_assess_work_outcomes(
                workspace,
                command={
                    "commands": [
                        {
                            "work_item_id": work,
                            "definition_revision": 2,
                            "work_result_id": UUID(result["id"]),
                            "result": "achieved",
                            "rationale": "Verified in checks",
                            "expected_assessment_id": None,
                        }
                    ]
                },
            )
            assert outcome["result"] == "achieved"
            assert (
                rest.get(f"{work_path}/results/latest", headers=read).json() == result
            )
            assert (
                rest.get(f"{work_path}/outcome/assessment", headers=read).json()
                == outcome
            )
            assert (
                rest.get(
                    f"/api/v1/workspaces/{workspace}/criteria/{criterion_id}/assessment",
                    headers=read,
                ).json()
                == assessment
            )
            applicability = (
                f"/api/v1/workspaces/{workspace}"
                f"/assessments/{assessment['id']}/applicability"
            )
            assert rest.get(applicability, headers=read).status_code == 403
            applicable = rest.get(applicability, headers=write)
            assert applicable.status_code == 200 and applicable.json()["applicable"], (
                applicable.text
            )
            historical = f"{work_path}/historical-evidence/query"
            assert rest.post(historical, headers=read, json={}).status_code == 403
            prior = rest.post(historical, headers=write, json={})
            assert prior.status_code == 200 and prior.json()["total"] == 0, prior.text

            expected_outcome = f"{work_path}/definition/actions/expected-outcome"
            updated = rest.post(
                expected_outcome,
                headers=write,
                json={
                    "expected_version": client.work.get(workspace, work)["version"],
                    "expected_outcome": "Updated definition",
                },
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["definition_revision"] == 3
            for resource, created in (
                ("work-results", result["id"]),
                ("evidence", evidence["id"]),
                ("criterion-assessments", assessment["id"]),
                ("outcome-assessments", outcome["id"]),
            ):
                path = f"/api/v1/workspaces/{workspace}/{resource}"
                hidden = rest.get(f"{path}/{created}", headers=read)
                absent = rest.get(f"{path}/{UUID(int=1)}", headers=read)
                assert hidden.status_code == absent.status_code == 404, hidden.text
                for key in ("code", "message"):
                    assert hidden.json()["error"][key] == absent.json()["error"][key]
                assert rest.get(f"{path}/{created}", headers=write).status_code == 200

            evidence_path = f"/api/v1/workspaces/{workspace}/evidence/{evidence['id']}"
            reassociated = rest.post(
                f"{evidence_path}/actions/reassociate",
                headers=write,
                json={
                    "expected_version": evidence["version"],
                    "association": {
                        "definition_revision": 3,
                        "criterion_ids": [str(criterion_id)],
                        "reason": "Evidence reviewed against the new definition",
                    },
                },
            )
            assert reassociated.status_code == 200, reassociated.text
            assert rest.get(evidence_path, headers=read).json() == evidence
            cleared = rest.post(
                expected_outcome,
                headers={**write, "If-Match": updated.headers["ETag"]},
                json={"expected_outcome": None},
            )
            assert cleared.status_code == 200, cleared.text
            assert cleared.json()["definition_revision"] == 4
            events = rest.post(
                f"/api/v1/workspaces/{workspace}/history/activity/query",
                headers=write,
                json={"event_type": "work_item.expected_outcome_changed"},
            )
            assert events.status_code == 200 and events.json()["total"] == 2, (
                events.text
            )


def test_productivity_preview_idempotency_and_saved_query_authorization(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    from datetime import UTC, datetime

    import anyio
    import httpx
    from fastapi.testclient import TestClient
    from mcp.shared.memory import create_connected_server_and_client_session

    from work_manager.client import RemoteError, WorkManagerClient
    from work_manager.interfaces.execution import open_public_application
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    settings = ServerSettings(database=database)
    with TestClient(create_app(settings)) as transport:
        rest = cast(httpx.Client, transport)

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
            "http://127.0.0.1", editor, transport=httpx.MockTransport(forward)
        ) as client:
            template = client.templates.create(
                workspace, {"name": "Daily review", "definition": {"title": "Review"}}
            )
            template_id = UUID(template["id"])
            preview = client.templates.preview(workspace, template_id)
            assert preview["nodes"][0]["title"] == "Review"
            assert client.work.list(workspace)["total"] == 0
            instance = client.templates.instantiate(
                workspace, template_id, idempotency_key="template-once"
            )

            async def replay_with_mcp() -> None:
                with open_public_application(database) as gateway:
                    server = create_server(
                        Runtime(gateway, settings), editor.get_secret_value
                    )
                    async with create_connected_server_and_client_session(
                        server
                    ) as mcp:
                        replay = await mcp.call_tool(
                            "work_instantiate_template",
                            {
                                "workspace_id": str(workspace),
                                "template_id": str(template_id),
                                "command": {},
                                "idempotency_key": "template-once",
                            },
                        )
                        assert not replay.isError, replay
                        assert replay.structuredContent == instance

            anyio.run(replay_with_mcp)
            assert client.work.list(workspace)["total"] == 1
            root = UUID(instance["root_id"])
            original = client.work.get(workspace, root)
            cloned_preview = client.templates.preview_clone(workspace, root)
            assert str(root) in cloned_preview["source_mapping"].values()
            assert client.work.list(workspace)["total"] == 1
            cloned = client.templates.clone(
                workspace,
                root,
                original["version"],
                {"title": "Copied checklist"},
                idempotency_key="clone-once",
            )
            assert (
                client.work.get(workspace, UUID(cloned["root_id"]))["title"]
                == "Copied checklist"
            )

            scheduled = datetime(2030, 1, 2, 8, tzinfo=UTC)
            recurrence = client.recurrences.create(
                workspace,
                {
                    "name": "Review every morning",
                    "template_id": template_id,
                    "starts_at": scheduled,
                    "schedule": {
                        "frequency": "daily",
                        "timezone": "UTC",
                        "local_time": "08:00",
                    },
                },
            )
            recurrence_id = UUID(recurrence["id"])
            due = client.recurrences.preview(
                workspace,
                recurrence_id,
                {
                    "window_start": scheduled,
                    "window_end": scheduled,
                    "as_of": scheduled,
                },
            )
            assert len(due["items"]) == 1
            assert not client.recurrences.list_occurrences(workspace, recurrence_id)[
                "items"
            ]
            occurrence = client.recurrences.materialize(
                workspace,
                recurrence_id,
                {"scheduled_for": scheduled, "as_of": scheduled},
            )
            assert occurrence["state"] == "materialized"
            assert (
                client.recurrences.materialize(
                    workspace,
                    recurrence_id,
                    {"scheduled_for": scheduled, "as_of": scheduled},
                )
                == occurrence
            )
            assert client.work.list(workspace)["total"] == 3

            historical = client.saved_views.create(
                workspace,
                {
                    "name": "Historical revisions",
                    "filter": {
                        "grammar_version": 1,
                        "family": "revision",
                        "visibility": "historical",
                    },
                },
            )
            historic_id = UUID(historical["id"])
            assert client.saved_views.execute(workspace, historic_id)["items"]
            assert (
                client.saved_views.aggregate(workspace, historic_id)["resource_count"]
                > 0
            )
            with WorkManagerClient(
                "http://127.0.0.1", reader, transport=httpx.MockTransport(forward)
            ) as restricted:
                for lookup in (
                    restricted.saved_views.execute,
                    restricted.saved_views.aggregate,
                ):
                    with pytest.raises(RemoteError) as denied:
                        lookup(workspace, historic_id)
                    assert denied.value.code == ErrorCode.CAPABILITY_REQUIRED


def test_planning_actions_preserve_calendar_dates_versions_and_events(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from datetime import date

    import httpx
    from fastapi.testclient import TestClient

    from work_manager.client import WorkManagerClient
    from work_manager.interfaces.planning import ChangeDueDate
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        work = manager.create_work_item({"title": "Set the schedule"})
    prefix = f"/api/v1/workspaces/{workspace}"
    actions = f"{prefix}/work-items/{work.id}/planning/actions"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}

    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)

        def forward(request: httpx.Request) -> httpx.Response:
            response = http.request(
                request.method,
                request.url.raw_path.decode(),
                content=request.read(),
                headers=request.headers,
            )
            return httpx.Response(
                response.status_code, content=response.content, headers=response.headers
            )

        first = {**write, "If-Match": '"1"'}
        assert (
            http.post(
                f"{actions}/set-priority",
                headers={**read, "If-Match": '"1"'},
                json={"priority": "high"},
            ).status_code
            == 403
        )
        invalid = http.post(
            f"{actions}/set-due-date", headers=first, json={"due_at": "2026-03-09"}
        )
        assert (
            invalid.status_code == 422
            and invalid.json()["error"]["code"] == ErrorCode.INVALID_TIMEZONE
        )
        window = http.post(
            f"{actions}/set-window",
            headers=first,
            json={
                "planned_start_at": "2026-03-08",
                "planned_end_at": "2026-03-09",
                "timezone": "America/New_York",
            },
        )
        assert window.status_code == 200, window.text
        assert window.json()["planning"]["planned_start_at"] == "2026-03-08T05:00:00Z"
        assert window.json()["planning"]["planned_end_at"] == "2026-03-09T04:00:00Z"
        assert (
            http.post(
                f"{actions}/set-priority", headers=first, json={"priority": "high"}
            ).status_code
            == 412
        )

        with WorkManagerClient(
            "http://127.0.0.1",
            editor.get_secret_value(),
            transport=httpx.MockTransport(forward),
        ) as client:
            scheduled = client.rest.set_work_due_date(
                workspace,
                work.id,
                command=ChangeDueDate(
                    due_at=date(2026, 3, 10),
                    timezone="America/New_York",
                    reason="Confirm the release date",
                ),
                expected_version=2,
            )
        assert scheduled.get("planning", {}).get("due_at") == "2026-03-10T04:00:00Z"

        def change(
            action: str, version: int, document: dict[str, object]
        ) -> httpx.Response:
            response = http.post(
                f"{actions}/{action}",
                headers={**write, "If-Match": f'"{version}"'},
                json=document,
            )
            assert response.status_code == 200, response.text
            assert response.headers["ETag"] == f'"{version + 1}"'
            return response

        assert (
            change("set-priority", 3, {"priority": "high"}).json()["planning"][
                "priority"
            ]
            == "high"
        )
        assert (
            change("set-effort-estimate", 4, {"estimated_minutes": 90}).json()[
                "planning"
            ]["estimated_minutes"]
            == 90
        )
        assert (
            change("set-window", 5, {}).json()["planning"].get("planned_start_at")
            is None
        )
        assert (
            change("set-due-date", 6, {"due_at": None}).json()["planning"].get("due_at")
            is None
        )
        assert (
            change("set-effort-estimate", 7, {"estimated_minutes": None})
            .json()["planning"]
            .get("estimated_minutes")
            is None
        )
        final = change("set-priority", 8, {"priority": "none"})
        assert final.json().get("planning", {}) in ({}, {"priority": "none"})

        activity = http.post(
            f"{prefix}/history/activity/query",
            headers=write,
            json={"resource_id": str(work.id), "direction": "asc"},
        )
        assert activity.status_code == 200, activity.text
        events = [
            event
            for event in activity.json()["items"]
            if event["event_type"] != "work_item.created"
        ]
        assert [event["event_type"] for event in events] == [
            "work_item.planning_window_changed",
            "work_item.due_date_changed",
            "work_item.priority_changed",
            "work_item.effort_estimate_changed",
            "work_item.planning_window_changed",
            "work_item.due_date_changed",
            "work_item.effort_estimate_changed",
            "work_item.priority_changed",
        ]
        assert events[1]["reason"] == "Confirm the release date"


def test_planning_and_accountability_use_canonical_mutations(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from httpx import Client

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    base = f"/api/v1/workspaces/{workspace}"
    write_headers = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    read_headers = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as transport:
        client = cast(Client, transport)
        work = client.post(
            f"{base}/work-items",
            headers=write_headers,
            json={"title": "Planning target"},
        )
        assert work.status_code == 201, work.text
        path = work.headers["Location"]
        work_id = work.json()["id"]
        actor = client.post(
            f"{base}/actors",
            headers=write_headers,
            json={
                "key": "field-reviewer",
                "name": "Field reviewer",
                "kind": "human",
            },
        )
        assert actor.status_code == 201, actor.text
        actor_id = actor.json()["id"]
        assignment = client.post(
            f"{base}/assignments",
            headers={**write_headers, "Idempotency-Key": "assign-once"},
            json={"work_item_id": work_id, "actor_id": actor_id, "role": "assignee"},
        )
        assert assignment.status_code == 201, assignment.text
        assert assignment.json()["actor_id"] == actor_id
        assert assignment.json()["created_by"] != actor_id
        assert (
            client.get(path + "/assignments", headers=read_headers).json()["total"] == 1
        )
        owner = client.post(
            path + "/owner/actions/set",
            headers=write_headers,
            json={"actor_id": actor_id, "expected_owner_assignment_id": None},
        )
        assert owner.status_code == 200, owner.text
        assert client.get(path + "/owner", headers=read_headers).json() == owner.json()

        plan = client.patch(
            path + "/planning",
            headers={**write_headers, "If-Match": work.headers["ETag"]},
            json={
                "patch": {
                    "priority": "high",
                    "estimated_minutes": 90,
                    "due_at": "2030-01-02T00:00:00Z",
                },
            },
        )
        assert plan.status_code == 200, plan.text
        effort_headers = {
            **write_headers,
            "If-Match": plan.headers["ETag"],
            "Idempotency-Key": "elapsed-once",
        }
        effort = client.post(
            path + "/effort/actions/add", headers=effort_headers, json={"minutes": 20}
        )
        assert effort.status_code == 200, effort.text
        assert (
            client.post(
                path + "/effort/actions/add",
                headers=effort_headers,
                json={"minutes": 20},
            ).json()
            == effort.json()
        )
        progress = client.post(
            path + "/progress/actions/report",
            headers={**write_headers, "If-Match": effort.headers["ETag"]},
            json={"percent": 45, "note": "First pass"},
        )
        assert progress.status_code == 200, progress.text
        assert (
            client.get(path + "/progress", headers=read_headers).json()["percent"] == 45
        )
        assert (
            client.get(path + "/effort/history", headers=read_headers).status_code
            == 403
        )
        recorded = client.get(path + "/effort/history", headers=write_headers)
        assert recorded.status_code == 200, recorded.text
        assert recorded.json()["items"][0]["after"] == 20

        calendar = client.post(
            f"{base}/planning/calendar",
            headers=read_headers,
            json={
                "start": "2030-01-01",
                "end": "2030-01-03",
                "timezone": "UTC",
            },
        )
        assert calendar.status_code == 200, calendar.text
        assert calendar.json()["items"][0]["local_date"] == "2030-01-02"
        summary = client.post(
            f"{base}/planning/summary",
            headers=read_headers,
            json={"as_of": "2030-01-01T00:00:00Z", "due_soon_window": "P3D"},
        )
        assert summary.status_code == 200, summary.text
        assert summary.json()["due_soon"] == 1
        due_between = client.post(
            f"{base}/planning/work/due-between/query",
            headers=read_headers,
            json={"start": "2030-01-02", "end": "2030-01-03", "timezone": "UTC"},
        )
        assert due_between.status_code == 200, due_between.text
        assert [item["id"] for item in due_between.json()["items"]] == [work_id]
        context = client.post(path + "/planning/context", headers=read_headers, json={})
        assert context.status_code == 200, context.text
        assert context.json()["work_item"]["id"] == work_id
        workload = client.post(
            f"{base}/actors/{actor_id}/workload",
            headers=read_headers,
            json={"as_of": "2030-01-01T00:00:00Z", "due_soon_window": "P3D"},
        )
        assert workload.status_code == 200, workload.text
        assert workload.json()["unique_associated_work_count"] == 1
        assert workload.json()["associated_estimated_effort_minutes"] == 90
        assert workload.json()["due_soon_count"] == 1
        actor_work = client.post(
            f"{base}/actors/{actor_id}/work/details",
            headers=read_headers,
            json={"assignment_page": {"limit": 1}},
        )
        assert actor_work.status_code == 200, actor_work.text
        nested = actor_work.json()["items"][0]["matching_assignments"]
        assert nested["total"] == 2 and nested["has_more"]
        project_workload = client.post(
            path + "/accountability/workload", headers=read_headers, json={}
        )
        assert project_workload.status_code == 200, project_workload.text
        assert project_workload.json()["scope_id"] == work_id
        historical = client.post(
            f"{base}/accountability/workload",
            headers=read_headers,
            json={"query": {"assignment_state": "any"}},
        )
        assert historical.status_code == 403, historical.text
        inactive = client.post(
            f"{base}/actors/{actor_id}/actions/deactivate",
            headers=write_headers,
            json={"expected_version": actor.json()["version"]},
        )
        assert inactive.status_code == 200, inactive.text
        actor_activity = f"{base}/actors/{actor_id}/activity/query"
        assert (
            client.post(actor_activity, headers=read_headers, json={}).status_code
            == 403
        )
        authored = client.post(actor_activity, headers=write_headers, json={})
        assert authored.status_code == 200 and authored.json()["total"] == 0, (
            authored.text
        )
        targeted = client.post(
            actor_activity, headers=write_headers, json={"include_targeted": True}
        )
        assert targeted.status_code == 200 and targeted.json()["total"] >= 1, (
            targeted.text
        )
        issues_path = f"{base}/accountability/issues/query"
        query = {"issues": {"kinds": ["INACTIVE_ASSIGNEE"]}}
        denied = client.post(issues_path, headers=read_headers, json=query)
        assert denied.status_code == 403, denied.text
        issues = client.post(issues_path, headers=write_headers, json=query)
        assert issues.status_code == 200, issues.text
        assert [item["actor_id"] for item in issues.json()["items"]] == [actor_id]
        missing = client.post(
            issues_path,
            headers=read_headers,
            json={"issues": {"kinds": ["NO_OWNER"]}},
        )
        assert missing.status_code == 200, missing.text

        other = client.post(
            f"{base}/work-items",
            headers=write_headers,
            json={"title": "Batch companion"},
        )
        assert other.status_code == 201, other.text
        batch_path = f"{base}/planning/batch"
        commands = [
            {
                "work_item_id": work_id,
                "expected_version": progress.json()["version"],
                "priority": "low",
            },
            {
                "work_item_id": other.json()["id"],
                "expected_version": 999,
                "priority": "low",
            },
        ]
        batch = {"action": "set_priority", "commands": commands}
        invalid = client.post(
            batch_path,
            headers=write_headers,
            json={
                "action": "set_priority",
                "commands": [{**commands[0], "priority": "unknown"}],
            },
        )
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == ErrorCode.VALIDATION_ERROR
        assert (
            invalid.json()["error"]["details"]["errors"][0]["location"][-1]
            == "priority"
        )
        rejected = client.post(batch_path, headers=write_headers, json=batch)
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["error"]["details"]["error_code"] == "VERSION_CONFLICT"
        assert (
            client.get(path, headers=read_headers).headers["ETag"]
            == progress.headers["ETag"]
        )
        commands[1]["expected_version"] = other.json()["version"]
        assert (
            client.post(batch_path, headers=read_headers, json=batch).status_code == 403
        )
        accepted_batch = client.post(batch_path, headers=write_headers, json=batch)
        assert accepted_batch.status_code == 200, accepted_batch.text
        assert [
            entry["planning"]["priority"] for entry in accepted_batch.json()["items"]
        ] == ["low", "low"]
        milestone = client.post(
            f"{base}/milestones",
            headers=write_headers,
            json={"title": "Planning milestone"},
        )
        assert milestone.status_code == 201, milestone.text
        milestone_id = milestone.json()["id"]
        milestone_context = client.post(
            f"{base}/milestones/{milestone_id}/planning/context",
            headers=read_headers,
            json={},
        )
        assert milestone_context.status_code == 200, milestone_context.text
        assert milestone_context.json()["work_item"]["id"] == milestone_id
        assert (
            client.post(
                f"{base}/milestones/{work_id}/planning/context",
                headers=read_headers,
                json={},
            ).status_code
            == 404
        )


def test_intake_lifecycle_labels_and_hierarchy_preserve_visibility(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    base = f"/api/v1/workspaces/{workspace}"
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    settings = ServerSettings(database=database, maximum_page_size=2)
    with TestClient(create_app(settings)) as server:
        http = cast(httpx.Client, server)
        parent = http.post(
            f"{base}/work-items", headers=write, json={"title": "Parent"}
        )
        assert parent.status_code == 201, parent.text
        parent_id = parent.json()["id"]
        children = f"{base}/work-items/{parent_id}/children"
        child = http.post(children, headers=write, json={"title": "First child"})
        assert child.status_code == 201, child.text
        child_id = child.json()["id"]
        child_path = f"{base}/work-items/{child_id}"
        second = http.post(children, headers=write, json={"title": "Second child"})
        assert second.status_code == 201, second.text

        child_page = http.get(children, params={"limit": 1}, headers=read)
        assert child_page.status_code == 200, child_page.text
        assert child_page.json()["total"] == 2 and child_page.json()["has_more"]
        assert child_page.json()["items"][0]["id"] == child_id
        reordered = http.post(
            f"{child_path}/actions/reorder",
            headers={**write, "If-Match": child.headers["ETag"]},
            json={"after_id": second.json()["id"]},
        )
        assert reordered.status_code == 200, reordered.text
        assert http.get(children, headers=read).json()["items"][1]["id"] == child_id
        assert http.get(f"{child_path}/parent", headers=read).json()["id"] == parent_id
        assert [
            item["id"]
            for item in http.get(f"{child_path}/path", headers=read).json()["items"]
        ] == [parent_id, child_id]
        context = http.get(f"{child_path}/organization", headers=read)
        assert context.status_code == 200, context.text
        assert context.json()["parent"]["id"] == parent_id
        tree = http.get(f"{base}/organization/work-tree", headers=read)
        assert tree.status_code == 200, tree.text
        assert tree.json()["truncated"] and tree.json()["roots"][0]["has_more_children"]
        assert (
            http.get(
                f"{base}/organization/work-tree", headers=read, params={"max_nodes": 3}
            ).status_code
            == 422
        )

        parent_collection = http.post(
            f"{base}/collections",
            headers=write,
            json={"name": "Parent collection"},
        )
        assert parent_collection.status_code == 201, parent_collection.text
        collection_id = parent_collection.json()["id"]
        nested = http.post(
            f"{base}/collections",
            headers=write,
            json={"name": "Nested collection", "parent_collection_id": collection_id},
        )
        assert nested.status_code == 201, nested.text
        collections = http.get(
            f"{base}/organization/collection-tree",
            headers=read,
            params={"collection_id": collection_id},
        )
        assert collections.status_code == 200, collections.text
        assert (
            collections.json()["roots"][0]["children"][0]["collection"]["id"]
            == nested.json()["id"]
        )

        triaged = http.post(
            f"{child_path}/actions/triage",
            headers={**write, "If-Match": reordered.headers["ETag"]},
            json={"command": {"disposition": "backlog"}},
        )
        assert triaged.status_code == 200, triaged.text
        assert triaged.json()["disposition"] == "backlog"
        started = http.post(
            f"{child_path}/actions/start",
            headers={**write, "If-Match": triaged.headers["ETag"]},
        )
        assert started.status_code == 200, started.text
        completed = http.post(
            f"{child_path}/actions/complete",
            headers={**write, "If-Match": started.headers["ETag"]},
        )
        assert completed.status_code == 200, completed.text
        lifecycle = http.get(f"{child_path}/lifecycle/history", headers=write)
        assert lifecycle.status_code == 200, lifecycle.text
        assert {entry["event_type"] for entry in lifecycle.json()["items"]} == {
            "work_item.started",
            "work_item.completed",
        }
        assert (
            http.get(f"{child_path}/lifecycle/history", headers=read).status_code == 403
        )
        intake = http.get(f"{child_path}/intake/context", headers=write)
        assert intake.status_code == 200, intake.text
        assert intake.json()["organization"]["item"]["id"] == child_id
        assert intake.json()["activity"]["total"] > 0
        lifecycle_context = http.get(f"{child_path}/lifecycle/context", headers=write)
        assert lifecycle_context.status_code == 200, lifecycle_context.text
        assert lifecycle_context.json()["category"] == "completed"

        member = http.post(
            f"{base}/collections/{collection_id}/members",
            headers=write,
            json={"work_item_id": child_id},
        )
        assert member.status_code == 201, member.text
        grouped = http.post(
            f"{base}/collections/{collection_id}/lifecycle/summary",
            headers=read,
            json={},
        )
        assert grouped.status_code == 200, grouped.text
        assert (grouped.json()["total"], grouped.json()["completed"]) == (1, 1)
        direct = http.post(
            f"{base}/work-items/{parent_id}/lifecycle/summary",
            params={"direct_only": True},
            headers=read,
            json={},
        )
        assert direct.status_code == 200, direct.text
        assert (direct.json()["total"], direct.json()["completed"]) == (2, 1)

        batch = http.post(
            f"{base}/lifecycle/batch",
            headers=write,
            json={
                "action": "complete",
                "commands": [
                    {
                        "work_item_id": parent_id,
                        "expected_version": parent.json()["version"],
                    },
                    {"work_item_id": second.json()["id"], "expected_version": 999},
                ],
            },
        )
        assert batch.status_code == 422, batch.text
        assert batch.json()["error"]["code"] == ErrorCode.BATCH_OPERATION_FAILED.value
        assert (
            batch.json()["error"]["details"]["error_code"]
            == ErrorCode.VERSION_CONFLICT.value
        )
        parent_after_batch = http.get(f"{base}/work-items/{parent_id}", headers=read)
        assert parent_after_batch.headers["ETag"] == parent.headers["ETag"]

        label = http.post(f"{base}/labels", headers=write, json={"name": "Review"})
        assert label.status_code == 201, label.text
        label_path = f"{base}/labels/{label.json()['id']}"
        target = {"kind": "work_item", "id": child_id}
        linked = http.post(f"{label_path}/actions/attach", headers=write, json=target)
        assert linked.status_code == 200, linked.text
        assert http.get(f"{label_path}/targets", headers=read).json()["items"] == [
            target
        ]
        detached = http.post(
            f"{label_path}/actions/detach",
            headers={**write, "If-Match": linked.headers["ETag"]},
            json={"target": target},
        )
        assert detached.status_code == 200, detached.text
        assert http.get(f"{label_path}/targets", headers=read).json()["items"] == []
        assert (
            http.get(f"{label_path}/targets?historical=true", headers=read).status_code
            == 403
        )


def test_workspace_defaults_and_actor_identity_preserve_authorization(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    base = f"/api/v1/workspaces/{workspace}"
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    identity = {"namespace": "directory", "external_id": "test-directory-id"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        defaults = http.get(f"{base}/defaults", headers=read)
        assert defaults.status_code == 200, defaults.text
        first_actor = defaults.json()["system_actor_id"]
        actor = http.post(
            f"{base}/actors",
            headers=write,
            json={
                "key": "replacement",
                "name": "Replacement",
                "kind": "system",
                "external_identities": [identity],
            },
        )
        assert actor.status_code == 201, actor.text
        replacement = actor.json()["id"]
        resolve = f"{base}/actors/identities/resolve"
        lookup = http.post(resolve, headers=read, json=identity)
        assert lookup.status_code == 200 and lookup.json()["id"] == replacement

        action = f"{base}/defaults/actions/set-system-actor"
        version = defaults.headers["ETag"]
        command = {"actor_id": replacement}
        assert (
            http.post(
                action, headers={**read, "If-Match": version}, json=command
            ).status_code
            == 403
        )
        changed = http.post(
            action, headers={**write, "If-Match": version}, json=command
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["system_actor_id"] == replacement
        assert changed.headers["ETag"] != version
        assert http.get(f"{base}/defaults", headers=read).json() == changed.json()
        assert (
            http.post(
                action, headers={**write, "If-Match": version}, json=command
            ).status_code
            == 412
        )

        activity = http.post(
            f"{base}/history/activity/query",
            headers=write,
            json={
                "event_type": "workspace.system_actor_changed",
            },
        )
        assert activity.status_code == 200, activity.text
        event = activity.json()["items"][0]
        assert event["actor_id"] == first_actor
        operation = f"{base}/history/operations/{event['operation_id']}/activity/query"
        recorded = http.post(operation, headers=write, json={})
        assert recorded.status_code == 200, recorded.text
        assert recorded.json()["items"] == [event]
        assert http.post(operation, headers=read, json={}).status_code == 403

        restored = http.post(
            action,
            headers={**write, "If-Match": changed.headers["ETag"]},
            json={"actor_id": first_actor},
        )
        assert restored.status_code == 200, restored.text
        retired = http.post(
            f"{base}/actors/{replacement}/actions/deactivate",
            headers={**write, "If-Match": lookup.headers["ETag"]},
        )
        assert retired.status_code == 200, retired.text
        hidden = http.post(resolve, headers=read, json=identity)
        missing = http.post(
            resolve, headers=read, json={**identity, "external_id": "absent"}
        )
        assert hidden.status_code == missing.status_code == 404
        assert hidden.json()["error"]["code"] == missing.json()["error"]["code"]
        assert hidden.json()["error"]["message"] == missing.json()["error"]["message"]
        assert (
            http.post(
                resolve, params={"include_inactive": True}, headers=read, json=identity
            ).status_code
            == 403
        )
        authorized = http.post(
            resolve, params={"include_inactive": True}, headers=write, json=identity
        )
        assert authorized.status_code == 200 and not authorized.json()["active"]


def test_intake_queues_and_duplicate_reads_enforce_visibility(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    base = f"/api/v1/workspaces/{workspace}"
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        parent = http.post(
            f"{base}/work-items", headers=write, json={"title": "Parent"}
        )
        assert parent.status_code == 201, parent.text
        parent_path = f"{base}/work-items/{parent.json()['id']}"
        canonical = http.post(
            f"{parent_path}/children", headers=write, json={"title": "Canonical"}
        )
        assert canonical.status_code == 201, canonical.text
        target = canonical.json()["id"]
        batch_path = f"{base}/intake/batch"
        batch = {
            "action": "set_disposition",
            "commands": [
                {
                    "work_item_id": target,
                    "expected_version": canonical.json()["version"],
                    "disposition": "backlog",
                }
            ],
        }
        assert http.post(batch_path, headers=read, json=batch).status_code == 403
        disposition = http.post(batch_path, headers=write, json=batch)
        assert disposition.status_code == 200, disposition.text
        assert disposition.json()["items"][0]["disposition"] == "backlog"
        duplicate = http.post(
            f"{base}/work-items", headers=write, json={"title": "Duplicate"}
        )
        assert duplicate.status_code == 201, duplicate.text
        item = duplicate.json()["id"]
        path = f"{base}/work-items/{item}"
        selected = http.post(
            f"{path}/actions/select",
            headers={**write, "If-Match": duplicate.headers["ETag"]},
        )
        assert selected.status_code == 200, selected.text
        queue = http.post(f"{base}/intake/queues/selected/query", headers=read, json={})
        assert queue.status_code == 200, queue.text
        assert [row["id"] for row in queue.json()["items"]] == [item]
        unselected = http.post(
            f"{path}/actions/unselect",
            headers={**write, "If-Match": selected.headers["ETag"]},
            json={"destination": "backlog"},
        )
        assert unselected.status_code == 200, unselected.text
        deference = http.post(
            f"{path}/actions/defer",
            headers={**write, "If-Match": unselected.headers["ETag"]},
            json={"review_at": "2026-01-02T00:00:00Z"},
        )
        assert deference.status_code == 200, deference.text
        due_path = f"{base}/intake/queues/deferred/due/query"
        before = http.post(
            due_path, headers=read, json={"as_of": "2026-01-01T00:00:00Z"}
        )
        assert before.status_code == 200 and before.json()["total"] == 0, before.text
        due = http.post(due_path, headers=read, json={"as_of": "2026-01-02T00:00:00Z"})
        assert due.status_code == 200, due.text
        assert [row["id"] for row in due.json()["items"]] == [item]

        marked = http.post(
            f"{path}/actions/mark-duplicate",
            headers={**write, "If-Match": deference.headers["ETag"]},
            json={"target_work_item_id": target},
        )
        assert marked.status_code == 200, marked.text
        assert http.get(f"{path}/duplicate-target", headers=read).json()["id"] == target
        incoming = f"{base}/work-items/{target}/duplicates/query"
        assert http.post(incoming, headers=read, json={}).json()["total"] == 1
        archived = http.post(
            f"{parent_path}/actions/archive",
            headers={**write, "If-Match": parent.headers["ETag"]},
        )
        assert archived.status_code == 200, archived.text
        assert http.get(f"{path}/duplicate-target", headers=read).json() is None
        history_params = {"historical": True}
        assert (
            http.get(
                f"{path}/duplicate-target", headers=read, params=history_params
            ).status_code
            == 403
        )
        assert (
            http.get(
                f"{path}/duplicate-target", headers=write, params=history_params
            ).json()["id"]
            == target
        )
        assert http.post(incoming, headers=read, json={}).status_code == 404
        history = f"{path}/duplicates/history"
        assert http.get(history, headers=read).status_code == 403
        assert http.get(history, headers=write).json()["total"] == 1


def test_mcp_response_budget_rolls_back_writes_and_idempotency(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("mcp")
    import anyio
    from mcp.shared.memory import create_connected_server_and_client_session

    from work_manager.interfaces.execution import open_public_application
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, _ = installation
    scopes = {"workspace_id": str(workspace)}
    args = {
        **scopes,
        "idempotency_key": "mcp-response-budget",
        "command": {"title": "Bounded response", "description": 'é"\\' * 700},
    }
    maximum = 2048

    async def exercise_tools() -> None:
        with open_public_application(database) as gateway:
            limited = create_server(
                Runtime(gateway, ServerSettings(maximum_mcp_response_bytes=maximum)),
                editor.get_secret_value,
            )
            normal = create_server(
                Runtime(gateway, ServerSettings()), editor.get_secret_value
            )
            with open_work_manager(database) as manager:
                events_before = manager.list_workspace_activity(workspace).total
            async with create_connected_server_and_client_session(limited) as client:
                rejected = await client.call_tool("work_create", args)
                assert rejected.isError and rejected.structuredContent is not None
                assert (
                    rejected.structuredContent["error"]["code"]
                    == "RESPONSE_LIMIT_EXCEEDED"
                )
                assert rejected.structuredContent["error"]["details"] == {
                    "limit": maximum
                }
                with open_work_manager(database) as manager:
                    assert manager.list_work_items(workspace).total == 0
                    assert (
                        manager.list_workspace_activity(workspace).total
                        == events_before
                    )

                async with create_connected_server_and_client_session(normal) as retry:
                    created = await retry.call_tool("work_create", args)
                    assert not created.isError and created.structuredContent is not None
                    work_id = created.structuredContent["id"]
                    replayed = await retry.call_tool("work_create", args)
                    assert (
                        not replayed.isError
                        and replayed.structuredContent == created.structuredContent
                    )
                read = await client.call_tool(
                    "work_get", {**scopes, "work_item_id": work_id}
                )
                assert read.isError and read.structuredContent is not None
                assert (
                    read.structuredContent["error"]["code"] == "RESPONSE_LIMIT_EXCEEDED"
                )

                invalid = await client.call_tool(
                    "work_get",
                    {
                        **scopes,
                        **{f"unexpected-{index:080d}": 1 for index in range(25)},
                    },
                )
                assert invalid.isError and invalid.structuredContent is not None
                assert invalid.structuredContent["error"]["code"] == "VALIDATION_ERROR"
                assert (
                    len(invalid.model_dump_json(exclude_none=True).encode("utf-8"))
                    <= maximum
                )
            with open_work_manager(database) as manager:
                assert manager.list_work_items(workspace).total == 1
                assert (
                    manager.list_workspace_activity(workspace).total
                    == events_before + 1
                )

    anyio.run(exercise_tools)


def test_public_transaction_deadlines_reject_uncommitted_rest_and_mcp_writes(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    from time import monotonic

    import anyio
    import httpx
    from fastapi.testclient import TestClient
    from mcp.shared.memory import create_connected_server_and_client_session

    from work_manager.application.service import WorkManager
    from work_manager.application.validation import CallerContext, CreateWorkItem
    from work_manager.core.work import WorkItem
    from work_manager.interfaces import execution
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, _ = installation
    original_create = WorkManager.create_work_item
    expired = False

    def clock() -> float:
        return monotonic() + (600.0 if expired else 0.0)

    def expire_after_write(
        manager: WorkManager,
        command: CreateWorkItem,
        context: CallerContext | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> WorkItem:
        nonlocal expired
        work = original_create(
            manager, command, context, idempotency_key=idempotency_key
        )
        expired = True
        return work

    settings = ServerSettings(database=database)
    monkeypatch.setattr(execution, "monotonic", clock)
    with open_work_manager(database) as manager:
        events_before = manager.list_workspace_activity(workspace).total

    headers = {
        "Authorization": f"Bearer {editor.get_secret_value()}",
        "Idempotency-Key": "expired-rest",
    }
    path = f"/api/v1/workspaces/{workspace}/work-items"
    with TestClient(create_app(settings)) as server:
        http = cast(httpx.Client, server)
        with monkeypatch.context() as patch:
            patch.setattr(WorkManager, "create_work_item", expire_after_write)
            rejected = http.post(
                path, headers=headers, json={"title": "Expired REST write"}
            )
        assert expired
        assert rejected.status_code == 503, rejected.text
        assert rejected.json()["error"]["code"] == ErrorCode.SERVICE_UNAVAILABLE
        expired = False
        assert http.get(path, headers=headers).json()["total"] == 0
        retried = http.post(path, headers=headers, json={"title": "Expired REST write"})
        assert retried.status_code == 201, retried.text

    async def check_mcp() -> None:
        nonlocal expired
        with execution.open_public_application(database) as gateway:
            server = create_server(Runtime(gateway, settings), editor.get_secret_value)
            async with create_connected_server_and_client_session(server) as client:
                args = {
                    "workspace_id": str(workspace),
                    "idempotency_key": "expired-mcp",
                    "command": {"title": "Expired MCP write"},
                }
                with monkeypatch.context() as patch:
                    patch.setattr(WorkManager, "create_work_item", expire_after_write)
                    rejected = await client.call_tool("work_create", args)
                assert (
                    expired
                    and rejected.isError
                    and rejected.structuredContent is not None
                )
                assert (
                    rejected.structuredContent["error"]["code"]
                    == ErrorCode.SERVICE_UNAVAILABLE
                )
                with open_work_manager(database) as manager:
                    assert manager.list_work_items(workspace).total == 1
                    assert (
                        manager.list_workspace_activity(workspace).total
                        == events_before + 1
                    )
                expired = False
                retried = await client.call_tool("work_create", args)
                assert not retried.isError and retried.structuredContent is not None

    anyio.run(check_mcp)
    with open_work_manager(database) as manager:
        assert manager.list_work_items(workspace).total == 2
        assert manager.list_workspace_activity(workspace).total == events_before + 2


def test_mcp_portability_uses_rest_permissions_and_preview(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    import anyio
    import httpx
    from fastapi.testclient import TestClient
    from mcp.shared.memory import create_connected_server_and_client_session

    from work_manager.interfaces.execution import open_public_application
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, _, reader = installation
    with open_work_manager(database) as manager:
        source = manager.create_work_item({"title": "Portable definition"})
        actor = manager.get_workspace_defaults(workspace).system_actor_id
    with open_access_admin(database) as admin:
        principal = admin.create_principal("Portability operator")
        admin.grant_workspace(
            principal.id,
            workspace,
            actor,
            (Capability.READ, Capability.EXPORT, Capability.IMPORT),
        )
        token = admin.issue_credential(principal.id).token

    settings = ServerSettings(database=database)
    prefix = f"/api/v1/workspaces/{workspace}"
    headers = {"Authorization": f"Bearer {token.get_secret_value()}"}
    command = {
        "kind": "work_item",
        "identifier": str(source.id),
        "options": {"profile": "definition"},
    }
    with TestClient(create_app(settings)) as listener:
        http = cast(httpx.Client, listener)
        exported = http.post(f"{prefix}/exports", headers=headers, json=command)
        assert exported.status_code == 200, exported.text
        document = {"package": exported.json()}
        reader_headers = {"Authorization": f"Bearer {reader.get_secret_value()}"}
        assert (
            http.post(
                f"{prefix}/imports/inspect", headers=reader_headers, json=document
            ).status_code
            == 403
        )
        inspection = http.post(
            f"{prefix}/imports/inspect", headers=headers, json=document
        )
        assert (
            inspection.status_code == 200 and inspection.json()["integrity_verified"]
        ), inspection.text
        validated = http.post(
            f"{prefix}/imports/validate", headers=headers, json=document
        )
        assert validated.status_code == 200 and validated.json()["errors"] == [], (
            validated.text
        )
        bad_version = http.post(
            f"{prefix}/imports/validate",
            headers=headers,
            json={"package": {**document["package"], "format_version": "99"}},
        )
        assert (
            bad_version.status_code == 200
            and not bad_version.json()["format_supported"]
        ), bad_version.text
        assert (
            bad_version.json()["errors"][0]["code"]
            == ErrorCode.UNSUPPORTED_PORTABILITY_VERSION
        )
        assert http.get(f"{prefix}/work-items", headers=headers).json()["total"] == 1
        nonfinite = http.post(
            f"{prefix}/imports/inspect",
            headers={**headers, "Content-Type": "application/json"},
            content=b'{"package": {"nested": [NaN]}}',
        )
        assert 400 <= nonfinite.status_code < 500, nonfinite.text

        with TestClient(
            create_app(ServerSettings(database=database, maximum_import_bytes=128))
        ) as limited:
            oversized = cast(httpx.Client, limited).post(
                f"{prefix}/imports/validate", headers=headers, json=document
            )
            assert oversized.status_code == 413, oversized.text
            assert oversized.json()["error"]["code"] == ErrorCode.PACKAGE_LIMIT_EXCEEDED

        async def exercise_tools() -> None:
            with open_public_application(database) as gateway:
                restricted = create_server(
                    Runtime(gateway, settings), reader.get_secret_value
                )
                async with create_connected_server_and_client_session(
                    restricted
                ) as client:
                    denied = await client.call_tool(
                        "work_export",
                        {"workspace_id": str(workspace), "command": command},
                    )
                    assert denied.isError and denied.structuredContent is not None
                    assert (
                        denied.structuredContent["error"]["code"]
                        == ErrorCode.CAPABILITY_REQUIRED.value
                    )

                server = create_server(
                    Runtime(gateway, settings), token.get_secret_value
                )
                async with create_connected_server_and_client_session(server) as client:
                    exported_mcp = await client.call_tool(
                        "work_export",
                        {"workspace_id": str(workspace), "command": command},
                    )
                    assert (
                        not exported_mcp.isError
                        and exported_mcp.structuredContent is not None
                    )
                    package = exported_mcp.structuredContent
                    assert package["resources"] == exported.json()["resources"]
                    blocked_history = await client.call_tool(
                        "work_export", {"workspace_id": str(workspace), "command": {}}
                    )
                    assert (
                        blocked_history.isError
                        and blocked_history.structuredContent is not None
                    )
                    assert (
                        blocked_history.structuredContent["error"]["code"]
                        == ErrorCode.CAPABILITY_REQUIRED.value
                    )

                    configuration: dict[str, object] = {
                        "mode": "remap_identity",
                        "target_workspace_id": str(workspace),
                        "conflict_policy": "reuse_identical",
                        "configuration_mappings": [],
                    }
                    args = {"package": package, "configuration": configuration}
                    preview = await client.call_tool(
                        "work_preview_import",
                        {"workspace_id": str(workspace), "command": args},
                    )
                    assert (
                        not preview.isError and preview.structuredContent is not None
                    ), preview
                    plan = preview.structuredContent
                    assert plan["executable"], plan["conflicts"]
                    before = http.get(f"{prefix}/work-items", headers=headers)
                    assert before.json()["total"] == 1
                    execution = {
                        **args,
                        "plan_id": plan["plan_id"],
                        "target_generation": plan["target_generation"],
                    }
                    imported = http.post(
                        f"{prefix}/imports/execute",
                        headers={**headers, "Idempotency-Key": "transfer-once"},
                        json=execution,
                    )
                    assert imported.status_code == 200, imported.text
                    replay = await client.call_tool(
                        "work_import",
                        {
                            "workspace_id": str(workspace),
                            "command": execution,
                            "idempotency_key": "transfer-once",
                        },
                    )
                    assert (
                        not replay.isError
                        and replay.structuredContent == imported.json()
                    ), replay
                    assert (
                        http.get(f"{prefix}/work-items", headers=headers).json()[
                            "total"
                        ]
                        == 2
                    )

        anyio.run(exercise_tools)


def test_atomic_relationship_knowledge_and_capture_batches(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.core.shared import new_id
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        first, second = [
            str(manager.create_work_item({"title": title}).id)
            for title in ("First", "Second")
        ]
    base = f"/api/v1/workspaces/{workspace}"
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        dependency = {"dependent_id": first, "prerequisite_id": second}
        reverse = {"dependent_id": second, "prerequisite_id": first}
        path = f"{base}/dependencies/batch"
        dependency_key = {**write, "Idempotency-Key": "dependencies"}
        rejected = http.post(
            path, headers=dependency_key, json={"commands": [dependency, reverse]}
        )
        assert rejected.status_code == 422, rejected.text
        assert (
            rejected.json()["error"]["details"]["error_code"]
            == ErrorCode.DEPENDENCY_CYCLE
        )
        assert http.get(f"{base}/relationships", headers=read).json()["total"] == 0
        created = http.post(
            path, headers=dependency_key, json={"commands": [dependency]}
        )
        assert created.status_code == 201, created.text
        assert (
            http.post(
                path, headers=dependency_key, json={"commands": [dependency]}
            ).json()
            == created.json()
        )
        (edge,) = created.json()

        relationship = {
            "kind": "relates_to",
            "source": {"kind": "work_item", "id": first},
            "target": {"kind": "work_item", "id": second},
        }
        link_path = f"{base}/relationships/batch"
        assert (
            http.post(
                link_path, headers=read, json={"commands": [relationship]}
            ).status_code
            == 403
        )
        related = http.post(link_path, headers=write, json={"commands": [relationship]})
        assert related.status_code == 201, related.text
        (link,) = related.json()
        remove = {"relationship_id": edge["id"], "expected_version": edge["version"]}
        remove_link = {
            "relationship_id": link["id"],
            "expected_version": link["version"],
        }
        failed_remove = http.post(
            path + "/actions/remove",
            headers=write,
            json={"commands": [remove, remove_link]},
        )
        assert failed_remove.status_code == 422, failed_remove.text
        assert http.get(f"{base}/relationships", headers=read).json()["total"] == 2
        removed = http.post(
            path + "/actions/remove", headers=write, json={"commands": [remove]}
        )
        assert removed.status_code == 200, removed.text
        removed_link = http.post(
            link_path + "/actions/remove",
            headers=write,
            json={"commands": [remove_link]},
        )
        assert removed_link.status_code == 200, removed_link.text
        assert http.get(f"{base}/relationships", headers=read).json()["total"] == 0

        knowledge_path = f"{base}/knowledge/batch"
        knowledge_args = {"commands": [{"kind": "finding", "title": "Design notes"}]}
        knowledge_key = {**write, "Idempotency-Key": "notes"}
        notes = http.post(knowledge_path, headers=knowledge_key, json=knowledge_args)
        assert notes.status_code == 201, notes.text
        assert (
            http.post(knowledge_path, headers=knowledge_key, json=knowledge_args).json()
            == notes.json()
        )
        (note,) = notes.json()
        update = {"record_id": note["id"], "expected_version": note["version"]}
        updated = http.post(
            knowledge_path + "/actions/update",
            headers=write,
            json={
                "commands": [
                    {**update, "patch": {"title": "Updated notes"}},
                ]
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()[0]["title"] == "Updated notes"
        note_link = {
            "kind": "informs",
            "source": {"kind": "knowledge_record", "id": note["id"]},
            "target": {"kind": "work_item", "id": first},
        }
        linked = http.post(
            knowledge_path + "/actions/link",
            headers=write,
            json={"commands": [note_link]},
        )
        assert linked.status_code == 201, linked.text
        archive = http.post(
            knowledge_path + "/actions/archive",
            headers=write,
            json={
                "commands": [
                    {**update, "expected_version": updated.json()[0]["version"]},
                ]
            },
        )
        assert archive.status_code == 200, archive.text
        assert (
            http.get(f"{base}/knowledge/{note['id']}", headers=read).status_code == 404
        )

        capture = f"{base}/intake/capture/batch"
        capture_key = {**write, "Idempotency-Key": "captures"}
        wrong_workspace = http.post(
            capture,
            headers=capture_key,
            json={
                "commands": [
                    {"content": "Wrong workspace", "workspace_id": str(new_id())},
                ]
            },
        )
        assert wrong_workspace.status_code == 422, wrong_workspace.text
        assert (
            wrong_workspace.json()["error"]["details"]["error_code"]
            == ErrorCode.WORKSPACE_MISMATCH
        )
        capture_args = {
            "commands": [
                {"content": "Quick note"},
                {
                    "kind": "discovered",
                    "command": {
                        "content": "Follow a finding",
                        "source_work_item_id": first,
                    },
                },
            ]
        }
        captured = http.post(capture, headers=capture_key, json=capture_args)
        assert captured.status_code == 201, captured.text
        assert (
            http.post(capture, headers=capture_key, json=capture_args).json()
            == captured.json()
        )
        captured_work = captured.json()["items"]
        assert captured_work[1]["provenance"]["source_work_item_id"] == first
        assert http.get(f"{base}/work-items", headers=read).json()["total"] == 4


def test_discovery_validation_bulk_receipts_and_history_views(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        work = manager.create_work_item({"title": "Work with a receipt"})
        decision = manager.create_decision(
            {
                "title": "Choice",
                "details": {"decision": "SQLite", "rationale": "Local store"},
            }
        )
    base = f"/api/v1/workspaces/{workspace}"
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        profiles = http.get(f"{base}/context/profiles", headers=read)
        assert profiles.status_code == 200, profiles.text
        assert {"implementation", "planning", "handover", "review"}.issubset(
            {row["name"] for row in profiles.json()}
        )
        planning = http.get(f"{base}/context/profiles/planning", headers=read)
        assert planning.status_code == 200 and planning.json() in profiles.json()
        raw = {"family": "work_item", "grammar_version": 1}
        validated = http.post(f"{base}/query/validate", headers=read, json=raw)
        assert validated.status_code == 200, validated.text
        assert validated.json()["visibility"] == "available"
        validation = f"{base}/saved-views/validate"
        assert (
            http.post(validation, headers=read, json={"filter": raw}).json()
            == validated.json()
        )
        assert (
            http.post(
                validation,
                headers=read,
                json={"filter": {**raw, "visibility": "include_archived"}},
            ).status_code
            == 403
        )

        selection = {
            "identifiers": [{"id": str(work.id), "expected_version": work.version}]
        }
        resolution = http.post(
            f"{base}/bulk/targets/resolve", headers=read, json=selection
        )
        assert resolution.status_code == 200, resolution.text
        assert resolution.json()["items"] == [
            {"id": str(work.id), "version": work.version}
        ]
        operation = http.post(
            f"{base}/bulk/work-items/execute",
            headers=write,
            json={
                "selection": selection,
                "command_type": "set_work_priority",
                "payload": {"priority": "high"},
                "selection_token": resolution.json()["selection_token"],
            },
        )
        assert operation.status_code == 200 and operation.json()["committed"], (
            operation.text
        )
        receipt_id = operation.json()["id"]
        receipt_path = f"{base}/bulk/operations/{receipt_id}/context"
        assert http.get(receipt_path, headers=read).status_code == 403
        receipt = http.get(receipt_path, params={"limit": 1}, headers=write)
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["activity"]["total"] >= 1
        assert receipt.json()["operation"]["id"] == receipt_id

        history = f"{base}/history"
        ref = {"target": {"kind": "work_item", "id": str(work.id)}}
        nearest = f"{history}/revisions/nearest/query"
        assert http.post(nearest, headers=read, json=ref).status_code == 403
        latest = http.post(nearest, headers=write, json=ref)
        assert latest.status_code == 200, latest.text
        previous = http.post(
            nearest,
            headers=write,
            json={**ref, "before_revision": latest.json()["revision_number"]},
        )
        assert previous.status_code == 200, previous.text
        assert previous.json()["resource_version"] == work.version
        activity = http.post(
            f"{history}/resources/activity/query", headers=write, json=ref
        )
        assert activity.status_code == 200, activity.text
        assert all(row["target"] == ref["target"] for row in activity.json()["items"])
        changes = http.post(
            f"{history}/revisions/changes/query",
            headers=write,
            json={"kind": "knowledge_content"},
        )
        assert changes.status_code == 200, changes.text
        assert changes.json()["items"][0]["target"]["id"] == str(decision.id)
        context = http.post(
            f"{history}/decisions/{decision.id}/context/query", headers=write, json={}
        )
        assert context.status_code == 200, context.text
        assert context.json()["state"]["revision"]["target"]["id"] == str(decision.id)


def test_discovery_limits_count_visible_records_across_interfaces(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    from time import monotonic

    import anyio
    import httpx
    from fastapi.testclient import TestClient
    from mcp.shared.memory import create_connected_server_and_client_session

    from work_manager.application.discovery import queries as discovery_queries
    from work_manager.application.discovery import search as discovery_search
    from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef
    from work_manager.interfaces import execution
    from work_manager.interfaces.execution import open_public_application
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings
    from work_manager.persistence import discovery

    database, workspace, editor, reader = installation
    monkeypatch.setattr(discovery_queries, "MAX_CANDIDATES", 2)
    monkeypatch.setattr(discovery_search, "MAX_CANDIDATES", 2)
    monkeypatch.setattr(discovery, "_SCAN_BATCH_SIZE", 2)
    with open_work_manager(database) as manager:
        work = manager.create_work_item({"title": "Validate delivery"})
        for index in range(3):
            manager.record_work_result(
                {
                    "work_item_id": work.id,
                    "definition_revision": work.definition_revision,
                    "summary": f"Qualification confidential {index}",
                }
            )
        work = manager.set_expected_outcome(
            workspace, work.id, "Deliver a revised result", work.version
        )
        visible = {
            str(
                manager.record_work_result(
                    {
                        "work_item_id": work.id,
                        "definition_revision": work.definition_revision,
                        "summary": f"Qualification visible {index}",
                    }
                ).id
            )
            for index in range(2)
        }

    settings = ServerSettings(database=database)
    path = f"/api/v1/workspaces/{workspace}"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    history = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    query = {"grammar_version": 1, "family": "work_result"}
    search = {
        "text": "qualification",
        "families": ["work_result"],
        "include_excerpt": True,
        "filters": {"work_result": query},
    }
    aggregate = {"query": query, "metrics": [{"operation": "count"}]}
    read_documents = 0
    original_document = discovery.DiscoveryRepository.discovery_document

    def count_documents(
        repo: discovery.DiscoveryRepository, scope: UUID, ref: ResourceRef
    ) -> JsonObject | None:
        nonlocal read_documents
        if ref.kind is ResourceKind.WORK_RESULT:
            read_documents += 1
        return original_document(repo, scope, ref)

    with TestClient(create_app(settings)) as server:
        http = cast(httpx.Client, server)
        with monkeypatch.context() as patch:
            patch.setattr(
                discovery.DiscoveryRepository, "discovery_document", count_documents
            )
            patch.setattr(
                execution,
                "monotonic",
                lambda: monotonic() + (600 if read_documents else 0),
            )
            expired = http.post(f"{path}/query", headers=read, json={"query": query})
        assert expired.json()["error"]["code"] == ErrorCode.SERVICE_UNAVAILABLE.value
        assert read_documents == 1

        first = http.post(
            f"{path}/query", headers=read, json={"query": query, "page_size": 1}
        )
        assert first.status_code == 200, first.text
        assert first.json()["total"] == 2
        second = http.post(
            f"{path}/query",
            headers=read,
            json={
                "query": query,
                "page_size": 1,
                "cursor": first.json()["next_cursor"],
            },
        )
        assert second.status_code == 200, second.text
        assert {
            page.json()["items"][0]["target"]["id"] for page in (first, second)
        } == visible

        hits = http.post(f"{path}/search", headers=read, json=search)
        assert hits.status_code == 200, hits.text
        assert hits.json()["total"] == 2
        assert {hit["target"]["id"] for hit in hits.json()["items"]} == visible
        assert "confidential" not in hits.text
        counts = http.post(
            f"{path}/aggregate", headers=read, json={"aggregation": aggregate}
        )
        assert counts.status_code == 200, counts.text
        assert counts.json()["resource_count"] == 2

        for route, body, code in (
            ("query", {"query": query}, ErrorCode.QUERY_EVALUATION_LIMIT),
            ("search", search, ErrorCode.SEARCH_LIMIT_EXCEEDED),
            ("aggregate", {"aggregation": aggregate}, ErrorCode.QUERY_EVALUATION_LIMIT),
        ):
            rejected = http.post(f"{path}/{route}", headers=history, json=body)
            assert rejected.json()["error"]["code"] == code.value, rejected.text

    async def check_mcp() -> None:
        with open_public_application(database) as gateway:
            server = create_server(Runtime(gateway, settings), reader.get_secret_value)
            async with create_connected_server_and_client_session(server) as mcp:
                for tool, args, count in (
                    ("work_query", {"query": {"query": query}}, "total"),
                    ("work_search", {"search": search}, "total"),
                    (
                        "work_aggregate",
                        {"aggregation": {"aggregation": aggregate}},
                        "resource_count",
                    ),
                ):
                    response = await mcp.call_tool(
                        tool, {"workspace_id": str(workspace), **args}
                    )
                    assert not response.isError, response.content
                    assert response.structuredContent is not None
                    assert response.structuredContent[count] == 2
                    assert "confidential" not in json.dumps(response.structuredContent)

    anyio.run(check_mcp)


def test_discovery_label_and_relationship_limits_follow_effective_visibility(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.application.discovery import labels
    from work_manager.application.discovery import navigation as discovery_navigation
    from work_manager.application.discovery import values as discovery_values
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    monkeypatch.setattr(discovery_navigation, "MAX_CANDIDATES", 1)
    monkeypatch.setattr(discovery_values, "MAX_CANDIDATES", 1)
    monkeypatch.setattr(labels, "MAX_CANDIDATES", 1)
    with open_work_manager(database) as manager:
        root = manager.create_work_item({"title": "Scope root"})
        parent = manager.create_work_item({"title": "Unavailable branch"})
        label = manager.create_label(workspace, {"name": "Scope label"})
        peer = manager.create_work_item({"title": "Available prerequisite"})
        children = [
            manager.create_child_work_item(
                workspace, parent.id, {"title": f"Archived {i}"}
            )
            for i in range(2)
        ]
        for work in [*children, peer]:
            manager.attach_label(
                workspace, label.id, {"kind": "work_item", "id": work.id}
            )
            manager.create_relationship(
                {
                    "kind": "depends_on",
                    "source": {"kind": "work_item", "id": root.id},
                    "target": {"kind": "work_item", "id": work.id},
                }
            )
        manager.archive_work_item(workspace, parent.id, parent.version)

    path = f"/api/v1/workspaces/{workspace}"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    history = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    target = {"kind": "work_item", "id": str(peer.id)}
    traversal = {
        "root": {"kind": "work_item", "id": str(root.id)},
        "query": {"relationship_kinds": ["depends_on"]},
    }
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        labeled = http.get(f"{path}/labels/{label.id}/targets", headers=read)
        assert labeled.status_code == 200, labeled.text
        assert labeled.json()["total"] == 1 and labeled.json()["items"] == [target]
        all_labels = http.get(
            f"{path}/labels/{label.id}/targets?historical=true", headers=history
        )
        assert (
            all_labels.json()["error"]["code"] == ErrorCode.QUERY_EVALUATION_LIMIT.value
        )

        graph = http.post(
            f"{path}/relationships/traverse", headers=read, json=traversal
        )
        assert graph.status_code == 200, graph.text
        assert [node["target"] for node in graph.json()["nodes"]] == [target]
        all_edges = http.post(
            f"{path}/relationships/traverse",
            headers=history,
            json={
                **traversal,
                "query": {
                    "relationship_kinds": ["depends_on"],
                    "visibility": "include_archived",
                },
            },
        )
        assert (
            all_edges.json()["error"]["code"]
            == ErrorCode.TRAVERSAL_LIMIT_EXCEEDED.value
        )

        filtered = http.post(
            f"{path}/query",
            headers=read,
            json={
                "query": {
                    "grammar_version": 1,
                    "family": "work_item",
                    "where": {
                        "all": [
                            {"field": "id", "op": "eq", "value": str(root.id)},
                            {
                                "field": "unsatisfied_prerequisite_count",
                                "op": "eq",
                                "value": 1,
                            },
                        ]
                    },
                }
            },
        )
        assert filtered.status_code == 200, filtered.text
        assert filtered.json()["total"] == 1


def test_scoped_knowledge_and_recorded_changes_limit_visible_candidates(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from datetime import UTC, datetime

    import httpx
    from fastapi.testclient import TestClient

    from work_manager.application.discovery import adapters as discovery_adapters
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    monkeypatch.setattr(discovery_adapters, "MAX_CANDIDATES", 1)
    monkeypatch.setattr(discovery_adapters, "_SCAN_PAGE_SIZE", 2)
    with open_work_manager(database) as manager:
        owner = manager.create_work_item({"title": "Will be archived"})
        since = datetime.now(UTC)
        work = manager.create_work_item({"title": "Visible changes"})
        for index in range(3):
            manager.create_child_work_item(
                workspace, owner.id, {"title": f"Hidden child {index}"}
            )
            record = manager.create_document(
                {
                    "title": f"Hidden document {index}",
                    "scope": {"kind": "work_item", "resource_id": owner.id},
                }
            )
            manager.create_relationship(
                {
                    "kind": "applies_to",
                    "source": {"kind": "knowledge_record", "id": record.id},
                    "target": {"kind": "work_item", "id": work.id},
                }
            )
        manager.archive_work_item(workspace, owner.id, owner.version)
        visible = manager.create_document(
            {
                "title": "Visible document",
                "scope": {"kind": "work_item", "resource_id": work.id},
            }
        )

    path = f"/api/v1/workspaces/{workspace}"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    history = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        knowledge = http.post(
            f"{path}/query/knowledge",
            headers=read,
            json={"target_id": str(work.id), "scope": "work_item"},
        )
        assert knowledge.status_code == 200, knowledge.text
        assert knowledge.json()["total"] == 1
        assert knowledge.json()["items"][0]["record"]["id"] == str(visible.id)

        query = {"grammar_version": 1, "family": "work_item"}
        changes = {"query": query, "since": since.isoformat()}
        current = http.post(f"{path}/query/changes", headers=history, json=changes)
        assert current.status_code == 200, current.text
        assert current.json()["total"] == 1
        assert current.json()["items"][0]["target"]["id"] == str(work.id)

        recorded = http.post(
            f"{path}/query/changes",
            headers=history,
            json={**changes, "query": {**query, "visibility": "include_archived"}},
        )
        assert (
            recorded.json()["error"]["code"] == ErrorCode.QUERY_EVALUATION_LIMIT.value
        )


def test_discovery_predicates_and_readiness_hide_unavailable_resources(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from uuid import uuid4

    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        work = manager.create_work_item({"title": "Current work"})
        hidden = manager.create_work_item({"title": "Previous prerequisite"})
        manager.create_relationship(
            {
                "kind": "depends_on",
                "source": {"kind": "work_item", "id": work.id},
                "target": {"kind": "work_item", "id": hidden.id},
            }
        )
        manager.archive_work_item(workspace, hidden.id, hidden.version)
        label = manager.create_label(workspace, {"name": "Previous label"})
        manager.archive_label(workspace, label.id, label.version)

    path = f"/api/v1/workspaces/{workspace}"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    history = {"Authorization": f"Bearer {editor.get_secret_value()}"}

    def query(label_id: UUID) -> dict[str, object]:
        return {
            "query": {
                "grammar_version": 1,
                "family": "work_item",
                "where": {"field": "labels", "op": "has_any", "value": [str(label_id)]},
            }
        }

    context = {
        "profile": "minimal",
        "include": ["dependencies", "blockers"],
        "subject": {"kind": "work_item", "id": str(work.id)},
    }
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        for identifier in (label.id, uuid4()):
            response = http.post(f"{path}/query", headers=read, json=query(identifier))
            assert response.status_code == 404, response.text
            assert response.json()["error"]["code"] == ErrorCode.LABEL_NOT_FOUND.value
        authorized = http.post(f"{path}/query", headers=history, json=query(label.id))
        assert authorized.status_code == 200, authorized.text
        assert authorized.json()["total"] == 0

        available = http.post(f"{path}/context", headers=read, json=context)
        assert available.status_code == 200, available.text
        sections = available.json()["sections"]
        assert sections["dependencies"]["data"] == [{"ready": True}]
        assert sections["blockers"]["data"] == []
        assert (
            sections["dependencies"]["state"]
            == sections["blockers"]["state"]
            == "complete"
        )
        assert "work_blocked" not in {
            value["code"] for value in available.json()["diagnostics"]
        }

        archived = http.post(
            f"{path}/context",
            headers=history,
            json={**context, "visibility": "include_archived"},
        )
        assert archived.status_code == 200, archived.text
        assert archived.json()["sections"]["dependencies"]["data"][0] == {
            "ready": False
        }
        assert str(hidden.id) in archived.text


def test_search_aggregation_context_and_stale_cursors_agree_across_interfaces(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    from datetime import UTC, datetime

    import anyio
    import httpx
    from fastapi.testclient import TestClient
    from mcp.shared.memory import create_connected_server_and_client_session
    from pydantic import TypeAdapter

    from work_manager.application.discovery.context_models import ContextRequest
    from work_manager.application.discovery.outputs import export_context_package
    from work_manager.client import RemoteError, WorkManagerClient
    from work_manager.interfaces.discovery_queries import (
        ChangedResourcesQuery,
        HierarchyQuery,
        HistoricalDiscoveryQuery,
        KnowledgeScopeQuery,
    )
    from work_manager.interfaces.execution import open_public_application
    from work_manager.interfaces.mcp import Runtime, create_server
    from work_manager.interfaces.requests import (
        AggregateRequest,
        QueryRequest,
        SearchRequest,
    )
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        root = manager.create_work_item({"title": "Qualification root"})
        child = manager.create_child_work_item(
            workspace, root.id, {"title": "Qualification first"}
        )
        manager.create_child_work_item(
            workspace, root.id, {"title": "Qualification second"}
        )
        note = manager.create_document(
            {
                "title": "Child documentation",
                "scope": {"kind": "work_item", "resource_id": child.id},
            }
        )
    query: QueryRequest = {
        "query": {"grammar_version": 1, "family": "work_item"},
        "page_size": 1,
    }
    search: SearchRequest = {"text": "qualification", "families": ["work_item"]}
    aggregate: AggregateRequest = {
        "aggregation": {"query": query["query"], "metrics": [{"operation": "count"}]}
    }
    context: ContextRequest = {
        "subject": {"kind": "work_item", "id": root.id},
        "profile": "planning",
        "as_of": datetime.now(UTC),
        "budget": {"section_limits": {"descendants": 1}},
    }
    exhausted: ContextRequest = {**context, "budget": {"maximum_serialized_bytes": 1}}
    settings = ServerSettings(database=database)
    with TestClient(create_app(settings)) as listener:
        rest = cast(httpx.Client, listener)

        def forward(request: httpx.Request) -> httpx.Response:
            response = rest.request(
                request.method,
                request.url.raw_path.decode(),
                content=request.read(),
                headers=request.headers,
            )
            return httpx.Response(
                response.status_code, content=response.content, headers=response.headers
            )

        with WorkManagerClient(
            "http://127.0.0.1",
            editor.get_secret_value(),
            transport=httpx.MockTransport(forward),
        ) as sdk:
            pages = list(sdk.iter_query_pages(workspace, query, maximum_pages=5))
            assert [page["has_more"] for page in pages] == [True, True, False]
            assert len({page["items"][0]["target"]["id"] for page in pages}) == 3
            cursor = pages[0]["next_cursor"]
            assert cursor is not None
            sdk.work.update(
                workspace,
                root.id,
                {"description": "The workspace generation changed"},
                root.version,
            )
            old_request: QueryRequest = {**query, "cursor": cursor}
            with pytest.raises(RemoteError) as stale:
                sdk.query(workspace, old_request)
            assert (
                stale.value.status_code == 409
                and stale.value.code == ErrorCode.STALE_CURSOR
            )
            rest_search = sdk.search(workspace, search)
            assert rest_search["total"] == 3
            rest_aggregate = sdk.aggregate(workspace, aggregate)
            assert rest_aggregate["resource_count"] == 3
            rest_context = sdk.context(workspace, context)
            scoped: HierarchyQuery = {
                "kind": "hierarchy",
                "root_id": root.id,
                "relation": "descendants",
                "page_size": 1,
            }
            scoped_first = sdk.rest.query_scoped_work(workspace, command=scoped)
            assert (
                scoped_first["total"] == 2 and scoped_first["next_cursor"] is not None
            )
            scoped_cursor = scoped_first["next_cursor"]
            with pytest.raises(RemoteError) as wrong_scope:
                sdk.rest.query_scoped_work(
                    workspace,
                    command={**scoped, "relation": "project", "cursor": scoped_cursor},
                )
            assert wrong_scope.value.code == ErrorCode.CURSOR_QUERY_MISMATCH
            from_time = datetime(2000, 1, 1, tzinfo=UTC)
            changed_query: ChangedResourcesQuery = {
                "query": query["query"],
                "since": from_time,
            }
            changed = sdk.rest.query_changed_resources(workspace, command=changed_query)
            assert changed["total"] == 3
            denied = rest.post(
                f"/api/v1/workspaces/{workspace}/query/changes",
                headers={"Authorization": f"Bearer {reader.get_secret_value()}"},
                json={"query": query["query"], "since": from_time.isoformat()},
            )
            assert denied.status_code == 403, denied.text
            knowledge_query: KnowledgeScopeQuery = {
                "target_id": root.id,
                "scope": "project",
                "filters": {
                    "kinds": ["document"],
                    "reason_kinds": ["descendant_scope"],
                    "maximum_descendant_distance": 1,
                },
            }
            knowledge = sdk.rest.query_scoped_knowledge(
                workspace, command=knowledge_query
            )
            assert [row["record"]["id"] for row in knowledge["items"]] == [str(note.id)]
            assert [
                reason["kind"]
                for row in knowledge["items"]
                for reason in row["applicability_reasons"]
            ] == ["descendant_scope"]
            knowledge_filters = knowledge_query.get("filters", {})
            assert (
                sdk.rest.query_scoped_knowledge(
                    workspace,
                    command={
                        **knowledge_query,
                        "filters": {
                            **knowledge_filters,
                            "maximum_descendant_distance": 0,
                        },
                    },
                )["total"]
                == 0
            )
            read_headers = {"Authorization": f"Bearer {reader.get_secret_value()}"}
            assert (
                rest.post(
                    f"/api/v1/workspaces/{workspace}/query/knowledge",
                    headers=read_headers,
                    json={
                        **knowledge_query,
                        "target_id": str(root.id),
                        "filters": {**knowledge_filters, "include_archived_work": True},
                    },
                ).status_code
                == 403
            )
            history_query: HistoricalDiscoveryQuery = {
                "target": {"kind": "work_item", "id": root.id},
                "anchor": {"resource_version": root.version, "limit": 1},
            }
            history = sdk.rest.query_historical_context(
                workspace, command=history_query
            )
            state = history.get("state")
            assert state is not None and state["revision"]["target"]["id"] == str(
                root.id
            )
            assert (
                rest.post(
                    f"/api/v1/workspaces/{workspace}/query/historical-context",
                    headers=read_headers,
                    json={
                        **history_query,
                        "target": {"kind": "work_item", "id": str(root.id)},
                    },
                ).status_code
                == 403
            )
            with pytest.raises(RemoteError) as missing_anchor:
                sdk.rest.query_historical_context(
                    workspace, command={**history_query, "anchor": {}}
                )
            assert missing_anchor.value.code == ErrorCode.UNSUPPORTED_HISTORICAL_QUERY
            descendants = rest_context["sections"]["descendants"]
            assert (
                descendants["state"] == "partial" and descendants["continuation"] == 1
            )
            with open_work_manager(database) as manager:
                canonical = export_context_package(
                    manager.build_context(workspace, context)
                )
            assert canonical["sections"] == rest_context["sections"]
            with pytest.raises(RemoteError) as budget:
                sdk.context(workspace, exhausted)
            assert budget.value.code == ErrorCode.CONTEXT_BUDGET_EXCEEDED

            async def verify_mcp() -> None:
                with open_public_application(database) as gateway:
                    server = create_server(
                        Runtime(gateway, settings), editor.get_secret_value
                    )
                    async with create_connected_server_and_client_session(
                        server
                    ) as client:
                        scope = {"workspace_id": str(workspace)}
                        stale_query = await client.call_tool(
                            "work_query", {**scope, "query": old_request}
                        )
                        assert (
                            stale_query.isError
                            and stale_query.structuredContent is not None
                        )
                        assert (
                            stale_query.structuredContent["error"]["code"]
                            == ErrorCode.STALE_CURSOR
                        )
                        scoped_page = await client.call_tool(
                            "work_query_scope",
                            {
                                **scope,
                                "query": {
                                    **scoped,
                                    "root_id": str(root.id),
                                    "cursor": scoped_cursor,
                                },
                            },
                        )
                        assert (
                            not scoped_page.isError
                            and scoped_page.structuredContent is not None
                        )
                        assert (
                            scoped_page.structuredContent["scope"]
                            == scoped_first["scope"]
                        )
                        assert (
                            scoped_page.structuredContent["items"]
                            != scoped_first["items"]
                        )
                        assert not scoped_page.structuredContent["has_more"]
                        recorded = await client.call_tool(
                            "work_query_changes",
                            {
                                **scope,
                                "query": {
                                    **changed_query,
                                    "since": from_time.isoformat(),
                                },
                            },
                        )
                        assert (
                            not recorded.isError
                            and recorded.structuredContent is not None
                        )
                        assert recorded.structuredContent["items"] == changed["items"]
                        applicable = await client.call_tool(
                            "work_query_knowledge",
                            {
                                **scope,
                                "query": {**knowledge_query, "target_id": str(root.id)},
                            },
                        )
                        assert not applicable.isError
                        assert applicable.structuredContent == knowledge
                        anchored = await client.call_tool(
                            "work_query_historical_context",
                            {
                                **scope,
                                "query": {
                                    **history_query,
                                    "target": {"kind": "work_item", "id": str(root.id)},
                                },
                            },
                        )
                        assert not anchored.isError
                        assert anchored.structuredContent == history
                        searched = await client.call_tool(
                            "work_search", {**scope, "search": search}
                        )
                        assert (
                            not searched.isError
                            and searched.structuredContent is not None
                        )
                        assert (
                            searched.structuredContent["items"] == rest_search["items"]
                        )
                        aggregated = await client.call_tool(
                            "work_aggregate", {**scope, "aggregation": aggregate}
                        )
                        assert (
                            not aggregated.isError
                            and aggregated.structuredContent is not None
                        )
                        assert (
                            aggregated.structuredContent["metrics"]
                            == rest_aggregate["metrics"]
                        )
                        document = TypeAdapter(ContextRequest)
                        package = await client.call_tool(
                            "work_get_context",
                            {
                                **scope,
                                "context": document.dump_python(context, mode="json"),
                            },
                        )
                        assert (
                            not package.isError
                            and package.structuredContent is not None
                        )
                        assert (
                            package.structuredContent["sections"]
                            == rest_context["sections"]
                        )
                        assert (
                            package.structuredContent["manifest"]["truncated"]
                            == rest_context["manifest"]["truncated"]
                        )
                        limited = await client.call_tool(
                            "work_get_context",
                            {
                                **scope,
                                "context": document.dump_python(exhausted, mode="json"),
                            },
                        )
                        assert limited.isError and limited.structuredContent is not None
                        assert (
                            limited.structuredContent["error"]["code"]
                            == ErrorCode.CONTEXT_BUDGET_EXCEEDED
                        )

            anyio.run(verify_mcp)


def test_work_query_dependency_filters_and_summaries_enforce_visibility(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from uuid import uuid4

    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        work = manager.create_work_item({"title": "Current work"})
        visible = manager.create_work_item({"title": "Available prerequisite"})
        other = manager.create_work_item({"title": "Work with a visible dependency"})
        parent = manager.create_work_item({"title": "Retired branch"})
        archived = manager.create_child_work_item(
            workspace, parent.id, {"title": "Archived prerequisite"}
        )
        deleted = manager.create_work_item({"title": "Deleted dependent"})
        manager.add_dependency(workspace, work.id, archived.id)
        manager.add_dependency(workspace, deleted.id, work.id)
        manager.add_dependency(workspace, other.id, visible.id)
        manager.mark_duplicate(workspace, other.id, archived.id, other.version)
        manager.assign_work_item(
            workspace,
            work.id,
            manager.get_workspace_defaults(workspace).system_actor_id,
        )
        manager.archive_work_item(workspace, parent.id, parent.version)
        manager.delete_work_item(workspace, deleted.id, deleted.version)

    path = f"/api/v1/workspaces/{workspace}"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    history = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)

        def query(filters: dict[str, object], headers: dict[str, str]) -> list[str]:
            response = http.post(
                f"{path}/work-items/query", headers=headers, json=filters
            )
            assert response.status_code == 200, response.text
            return [value["id"] for value in response.json()["items"]]

        for field, hidden in (
            ("depends_on_id", archived.id),
            ("required_by_id", deleted.id),
            ("related_work_item_id", archived.id),
        ):
            filters: dict[str, object] = {"title": work.title.value, field: str(hidden)}
            assert (
                query(filters, read)
                == query({**filters, field: str(uuid4())}, read)
                == []
            )
            assert query(filters, history) == [str(work.id)]
        assert query({"depends_on_id": str(visible.id)}, read) == [str(other.id)]
        assert query({"duplicate_state": "only"}, read) == []
        assert query({"duplicate_state": "only"}, history) == [str(other.id)]

        def dependency_summary(headers: dict[str, str]) -> dict[str, int]:
            response = http.post(
                f"{path}/dependencies/summary",
                headers=headers,
                json={"query": {"title": work.title.value}},
            )
            assert response.status_code == 200, response.text
            return cast(dict[str, int], response.json())

        assert dependency_summary(read) == {
            "total": 1,
            "ready": 1,
            "blocked": 0,
            "with_prerequisites": 0,
            "with_dependents": 0,
            "with_unsatisfied_prerequisites": 0,
            "with_explicit_blockers": 0,
        }
        assert dependency_summary(history) == {
            "total": 1,
            "ready": 0,
            "blocked": 1,
            "with_prerequisites": 1,
            "with_dependents": 1,
            "with_unsatisfied_prerequisites": 1,
            "with_explicit_blockers": 0,
        }
        assert query({"title": work.title.value, "dependency_ready": True}, read) == [
            str(work.id)
        ]
        assert query({"title": work.title.value, "has_dependents": True}, read) == []
        actionable = http.post(
            f"{path}/work-items/actionable",
            headers=read,
            json={"query": {"title": work.title.value}},
        )
        assert actionable.status_code == 200 and actionable.json()["items"] == []

        for headers, ready in ((read, 1), (history, 0)):
            workload = http.post(
                f"{path}/accountability/workload",
                headers=headers,
                json={"query": {"title": work.title.value}},
            )
            assert workload.status_code == 200, workload.text
            actor = workload.json()["actors"]["items"][0]
            assert (actor["ready_count"], actor["blocked_count"]) == (ready, 1 - ready)


def test_planning_context_conflicts_and_counts_use_authorized_dependencies(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from datetime import UTC, datetime

    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        work = manager.create_work_item({"title": "Review plans"})
        archived = manager.create_work_item({"title": "Prior plans"})
        manager.update_work_planning(
            workspace,
            work.id,
            {"planned_start_at": datetime(2030, 1, 1, tzinfo=UTC)},
            work.version,
        )
        planned = manager.update_work_planning(
            workspace,
            archived.id,
            {"planned_end_at": datetime(2030, 1, 3, tzinfo=UTC)},
            archived.version,
        )
        dependency = manager.add_dependency(workspace, work.id, archived.id)
        manager.archive_work_item(workspace, archived.id, planned.version)

    path = f"/api/v1/workspaces/{workspace}"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    history = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        context_path = f"{path}/work-items/{work.id}/planning/context"
        available = http.post(context_path, json={}, headers=read)
        assert available.status_code == 200, available.text
        assert available.json()["planning_conflicts"]["total"] == 0
        assert available.json()["dependency_readiness"]["prerequisite_count"] == 0
        assert (
            str(archived.id) not in available.text
            and str(dependency.id) not in available.text
        )

        recorded = http.post(
            context_path, json={"include_archived": True}, headers=history
        )
        assert recorded.status_code == 200, recorded.text
        conflicts = recorded.json()["planning_conflicts"]
        assert conflicts["total"] == 1
        assert conflicts["items"][0]["prerequisite_id"] == str(archived.id)

        for headers, expected in ((read, 0), (history, 1)):
            filters = {"title": work.title.value}
            filtered = http.post(
                f"{path}/work-items/query",
                json={**filters, "planning_conflict": True},
                headers=headers,
            )
            assert filtered.status_code == 200, filtered.text
            summary = http.post(
                f"{path}/planning/summary", json={"query": filters}, headers=headers
            )
            assert summary.status_code == 200, summary.text
            assert filtered.json()["total"] == summary.json()["conflicts"] == expected


def test_knowledge_queries_only_match_authorized_relationship_endpoints(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from uuid import uuid4

    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        record = manager.create_document({"title": "Release notes"})
        archived = manager.create_work_item({"title": "Retired work"})
        available = manager.create_work_item({"title": "Current work"})
        historical = manager.create_document({"title": "Previous release notes"})
        for item in (archived, available):
            manager.create_relationship(
                {
                    "kind": "documents",
                    "source": {"kind": "knowledge_record", "id": record.id},
                    "target": {"kind": "work_item", "id": item.id},
                }
            )
        manager.create_relationship(
            {
                "kind": "relates_to",
                "source": {"kind": "knowledge_record", "id": record.id},
                "target": {"kind": "knowledge_record", "id": historical.id},
            }
        )
        manager.archive_work_item(workspace, archived.id, archived.version)
        manager.archive_knowledge_record(workspace, historical.id, historical.version)

    path = f"/api/v1/workspaces/{workspace}/knowledge"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    history = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        for field, hidden in (
            ("related_work_item_id", archived.id),
            ("related_knowledge_id", historical.id),
        ):
            for route in ("query", "summary"):
                filters = {field: str(hidden)}
                unavailable = http.post(f"{path}/{route}", headers=read, json=filters)
                absent = http.post(
                    f"{path}/{route}", headers=read, json={field: str(uuid4())}
                )
                assert unavailable.status_code == absent.status_code == 200
                assert unavailable.json() == absent.json()
                assert unavailable.json()["total"] == 0
                recorded = http.post(f"{path}/{route}", headers=history, json=filters)
                assert recorded.status_code == 200, recorded.text
                assert recorded.json()["total"] == 1
        visible = http.post(
            f"{path}/query",
            headers=read,
            json={"related_work_item_id": str(available.id)},
        )
        assert visible.status_code == 200, visible.text
        assert [value["id"] for value in visible.json()["items"]] == [str(record.id)]


def test_discovery_and_accountability_preserve_actor_and_assignment_visibility(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from uuid import uuid4

    import httpx
    from fastapi.testclient import TestClient

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        work = manager.create_work_item({"title": "Current coordination"})
        operator = manager.create_actor(
            {"key": "retired-operator", "name": "RetiredOperator", "kind": "human"}
        )
        available = manager.create_actor(
            {"key": "active-operator", "name": "ActiveOperator", "kind": "human"}
        )
        prior = manager.assign_work_item(workspace, work.id, operator.id)
        ended = manager.end_assignment(workspace, prior.id, prior.version)
        inactive_assignee = manager.assign_work_item(workspace, work.id, operator.id)
        current = manager.assign_work_item(workspace, work.id, available.id)
        manager.deactivate_actor(workspace, operator.id, operator.version)
        system_actor = manager.get_workspace_defaults(workspace).system_actor_id

    with open_access_admin(database) as admin:
        changing = admin.create_principal("Reader changing history access")
        admin.grant_workspace(
            changing.id,
            workspace,
            system_actor,
            (Capability.READ, Capability.HISTORY_READ),
        )
        credential = admin.issue_credential(changing.id).token

    path = f"/api/v1/workspaces/{workspace}"
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    history = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)
        for family, identifier, route in (
            ("actor", operator.id, "actors"),
            ("assignment", ended.id, "assignments"),
            ("assignment", inactive_assignee.id, "assignments"),
        ):
            spec = {
                "query": {
                    "grammar_version": 1,
                    "family": family,
                    "where": {"field": "id", "op": "eq", "value": str(identifier)},
                }
            }
            hidden = http.post(f"{path}/query", json=spec, headers=read)
            assert hidden.status_code == 200 and hidden.json()["total"] == 0, (
                hidden.text
            )
            permitted = http.post(f"{path}/query", json=spec, headers=history)
            assert permitted.status_code == 200 and permitted.json()["total"] == 1, (
                permitted.text
            )
            direct = http.get(f"{path}/{route}/{identifier}", headers=read)
            absent = http.get(f"{path}/{route}/{uuid4()}", headers=read)
            assert direct.status_code == absent.status_code == 404
            assert direct.json()["error"]["code"] == absent.json()["error"]["code"]
            assert (
                direct.json()["error"]["message"] == absent.json()["error"]["message"]
            )

        for headers, actors, count in (
            (read, {str(available.id)}, 0),
            (history, {str(available.id), str(operator.id)}, 1),
        ):
            search = http.post(
                f"{path}/search",
                headers=headers,
                json={
                    "text": "RetiredOperator",
                    "families": ["actor"],
                    "include_excerpt": True,
                },
            )
            assert search.status_code == 200 and search.json()["total"] == count, (
                search.text
            )
            assigned = http.post(
                f"{path}/work-items/query",
                headers=headers,
                json={"actor_id": str(operator.id)},
            )
            assert assigned.status_code == 200 and assigned.json()["total"] == count, (
                assigned.text
            )
            assignees = http.post(
                f"{path}/work-items/{work.id}/assignees/query", headers=headers, json={}
            )
            assert assignees.status_code == 200, assignees.text
            assert {
                entry["actor"]["id"] for entry in assignees.json()["items"]
            } == actors
            workload = http.post(
                f"{path}/accountability/workload", headers=headers, json={}
            )
            assert workload.status_code == 200, workload.text
            assert {
                entry["actor_id"] for entry in workload.json()["actors"]["items"]
            } == actors

        kept = http.get(f"{path}/assignments/{current.id}", headers=read)
        assert kept.status_code == 200, kept.text

        changing_headers = {"Authorization": f"Bearer {credential.get_secret_value()}"}
        actor_query = {
            "query": {"grammar_version": 1, "family": "actor"},
            "page_size": 1,
        }
        first = http.post(f"{path}/query", headers=changing_headers, json=actor_query)
        assert first.status_code == 200 and first.json()["next_cursor"] is not None, (
            first.text
        )
        with open_access_admin(database) as admin:
            admin.grant_workspace(
                changing.id, workspace, system_actor, (Capability.READ,)
            )
        continuation = http.post(
            f"{path}/query",
            headers=changing_headers,
            json={**actor_query, "cursor": first.json()["next_cursor"]},
        )
        assert (
            continuation.json()["error"]["code"]
            == ErrorCode.CURSOR_QUERY_MISMATCH.value
        )


def test_dependency_routes_keep_preview_and_historical_graph_scoped(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import httpx
    from fastapi.testclient import TestClient

    from work_manager.client import WorkManagerClient
    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        root = manager.create_work_item({"title": "Dependent"})
        prerequisite = manager.create_work_item({"title": "Prerequisite"})
        other = manager.create_work_item({"title": "Related without a dependency"})
    prefix = f"/api/v1/workspaces/{workspace}"
    path = f"{prefix}/work-items/{root.id}"
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}
    command = {"dependent_id": str(root.id), "prerequisite_id": str(prerequisite.id)}

    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(httpx.Client, server)

        def forward(request: httpx.Request) -> httpx.Response:
            response = http.request(
                request.method,
                request.url.raw_path.decode(),
                headers=request.headers,
                content=request.read(),
            )
            return httpx.Response(
                response.status_code, content=response.content, headers=response.headers
            )

        with WorkManagerClient(
            "http://127.0.0.1", editor, transport=httpx.MockTransport(forward)
        ) as client:
            preview = http.post(
                f"{prefix}/dependencies/preview-change",
                headers=write,
                json={"change": {"kind": "add_dependency", **command}},
            )
            assert preview.status_code == 200, preview.text
            assert preview.json()["direct_dependents"][0]["present_after"]
            assert (
                client.dependencies.readiness(workspace, root.id).get("ready") is True
            )
            link = client.dependencies.add(
                workspace,
                {"dependent_id": root.id, "prerequisite_id": prerequisite.id},
            )
            dependency_id = UUID(link["id"])
            assert client.rest.get_dependency(workspace, dependency_id) == link
            assert (
                client.dependencies.readiness(workspace, root.id).get("ready") is False
            )
            assert (
                http.post(f"{path}/dependency-graph", headers=read, json={}).status_code
                == 403
            )
            graph = client.dependencies.graph(workspace, root.id)
            assert [node["work_item"]["id"] for node in graph["nodes"]] == [
                str(root.id),
                str(prerequisite.id),
            ]
            assert graph["edges"][0]["id"] == link["id"]
            traversal = client.dependencies.traverse(
                workspace, {"kind": "work_item", "id": root.id}
            )
            assert traversal["nodes"][0]["target"]["id"] == str(prerequisite.id)
            assert len(traversal["nodes"]) == 1
            assert len(traversal["edges"]) == 1
            related_path = f"{path}/related-work/query"
            related = http.post(related_path, headers=read, json={"limit": 1})
            assert related.status_code == 200, related.text
            assert related.json()["items"][0]["work_item"]["id"] == str(prerequisite.id)

            archived = http.post(
                f"{prefix}/work-items/{prerequisite.id}/actions/archive",
                headers=write,
                json={"expected_version": prerequisite.version},
            )
            assert archived.status_code == 200, archived.text
            available = http.get(f"{path}/prerequisites", headers=read)
            assert available.status_code == 200, available.text
            assert available.json()["total"] == 0 and available.json()["items"] == []
            assert http.post(related_path, headers=read, json={}).json()["total"] == 0
            assert (
                http.post(
                    related_path, params={"historical": True}, headers=read, json={}
                ).status_code
                == 403
            )
            recorded_related = http.post(
                related_path, params={"historical": True}, headers=write, json={}
            )
            assert recorded_related.status_code == 200, recorded_related.text
            assert recorded_related.json()["total"] == 1
            assert (
                recorded_related.json()["items"][0]["relationship"]["id"] == link["id"]
            )
            assert (
                recorded_related.json()["items"][0]["work_item"]["archived_at"]
                is not None
            )
            assert (
                http.get(
                    f"{prefix}/relationships/{link['id']}", headers=read
                ).status_code
                == 404
            )
            assert (
                http.get(f"{prefix}/relationships", headers=read).json()["total"] == 0
            )
            assert http.get(f"{path}/readiness", headers=read).json()["blockers"] == []
            assert (
                http.get(f"{path}/readiness?historical=true", headers=read).status_code
                == 403
            )
            recorded_readiness = client.dependencies.readiness(
                workspace, root.id, historical=True
            )
            assert recorded_readiness["prerequisite_count"] == 1
            assert recorded_readiness["blockers"][0].get("prerequisite_id") == str(
                prerequisite.id
            )
            coordination = f"{path}/coordination/context"
            assert http.post(coordination, headers=read, json={}).status_code == 403
            context = http.post(coordination, headers=write, json={"limit": 1})
            assert context.status_code == 200, context.text
            assert context.json()["prerequisites"]["total"] == 1
            assert context.json()["blockers"]["total"] == 1
            assert context.json()["readiness"] == recorded_readiness
            discovery = f"{path}/dependencies/context"
            assert http.post(discovery, headers=read, json={}).status_code == 403
            visible_context = client.rest.get_dependency_context(
                workspace, root.id, command={"limit": 1}
            )
            assert visible_context["target"]["id"] == str(root.id)
            assert visible_context["incomplete"]
            assert visible_context["prerequisites"] == visible_context["blockers"] == []
            historical_context = client.rest.get_dependency_context(
                workspace, root.id, command={"include_archived": True, "limit": 1}
            )
            assert (
                historical_context["prerequisites"][0]["relationship"]["id"]
                == link["id"]
            )
            assert historical_context["blockers"][0].get("prerequisite_id") == str(
                prerequisite.id
            )

            blocker = client.dependencies.create_blocker(
                workspace, root.id, {"title": "Need confirmation"}
            )
            summary_path = f"{path}/blockers/summary"
            assert http.get(summary_path, headers=read).status_code == 403
            summary = client.rest.get_blocker_summary(workspace, root.id)
            assert (
                summary["explicit_blocker_count"] == summary["unsatisfied_count"] == 1
            )
            assert summary.get("total_blockers") == 2
            assert summary["by_reason"] == {
                "PREREQUISITE_ARCHIVED_INCOMPLETE": 1,
                "EXPLICIT_BLOCKER": 1,
            }
            recorded = f"{prefix}/work-blockers/{blocker['id']}"
            assert (
                http.get(recorded, headers=read).json()["title"] == "Need confirmation"
            )
            resolved = http.post(
                f"{recorded}/actions/resolve",
                headers=write,
                json={"expected_version": blocker["version"]},
            )
            assert resolved.status_code == 200, resolved.text
            assert http.get(recorded, headers=read).status_code == 404
            assert (
                http.get(f"{recorded}?historical=true", headers=read).status_code == 403
            )
            assert http.get(f"{recorded}?historical=true", headers=write).json()[
                "resolved_at"
            ]
            ordinary = http.post(
                f"{prefix}/relationships",
                headers=write,
                json={
                    "kind": "relates_to",
                    "source": {"kind": "work_item", "id": str(root.id)},
                    "target": {"kind": "work_item", "id": str(other.id)},
                },
            )
            assert ordinary.status_code == 201, ordinary.text
            relation_id = ordinary.json()["id"]
            for wrong_kind in (
                http.get(f"{prefix}/dependencies/{relation_id}", headers=read),
                http.delete(
                    f"{prefix}/dependencies/{relation_id}",
                    headers={**write, "If-Match": ordinary.headers["ETag"]},
                ),
            ):
                assert wrong_kind.status_code == 404, wrong_kind.text
                assert (
                    wrong_kind.json()["error"]["code"] == ErrorCode.DEPENDENCY_NOT_FOUND
                )
            assert http.get(
                f"{prefix}/relationships/{relation_id}", headers=read
            ).json() == (ordinary.json())
            dependency = f"{prefix}/dependencies/{dependency_id}"
            assert http.get(dependency, headers=read).status_code == 404
            assert (
                http.get(
                    dependency, headers=read, params={"include_removed": True}
                ).status_code
                == 403
            )
            stale = http.delete(dependency, headers={**write, "If-Match": '"2"'})
            assert stale.status_code == 412, stale.text
            removed = client.rest.remove_dependency(
                workspace, dependency_id, expected_version=link["version"]
            )
            assert removed["version"] == link["version"] + 1
            assert (
                client.rest.get_dependency(
                    workspace, dependency_id, include_removed=True
                )
                == removed
            )


def test_finding_follow_up_and_assignment_batches_preserve_provenance_and_atomicity(
    installation: tuple[Path, UUID, SecretStr, SecretStr],
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from httpx import Client

    from work_manager.interfaces.rest import create_app
    from work_manager.interfaces.settings import ServerSettings

    database, workspace, editor, reader = installation
    with open_work_manager(database) as manager:
        actor_id = manager.get_workspace_defaults(workspace).system_actor_id
        source = manager.create_work_item({"title": "Investigate"})
        child = manager.create_child_work_item(
            workspace, source.id, {"title": "Collect documentation"}
        )
        document = manager.create_document(
            {
                "title": "Child document",
                "scope": {"kind": "work_item", "resource_id": child.id},
            }
        )
        finding = manager.record_finding(
            {
                "title": "Observed failure",
                "details": {"observation": "The worker exited prematurely"},
                "provenance": {
                    "origin": "discovered",
                    "source_work_item_id": source.id,
                },
            }
        )
    root = f"/api/v1/workspaces/{workspace}"
    write = {"Authorization": f"Bearer {editor.get_secret_value()}"}
    read = {"Authorization": f"Bearer {reader.get_secret_value()}"}

    with TestClient(create_app(ServerSettings(database=database))) as server:
        http = cast(Client, server)
        context_path = f"{root}/work-items/{source.id}/knowledge/context"
        overview = http.post(context_path, headers=write, json={})
        assert (
            overview.status_code == 200 and overview.json()["documents"]["total"] == 0
        ), overview.text
        assert http.post(context_path, headers=read, json={}).status_code == 403
        project = http.post(
            context_path, params={"include_descendants": True}, headers=write, json={}
        )
        assert project.status_code == 200, project.text
        assert [
            row["record"]["id"] for row in project.json()["documents"]["items"]
        ] == [str(document.id)]
        summary = http.post(f"{root}/knowledge/summary", headers=read, json={})
        assert (
            summary.status_code == 200 and summary.json()["by_kind"]["document"] == 1
        ), summary.text
        match = f"{root}/work-items/{child.id}/applicable-knowledge/{document.id}/query"
        applicable = http.post(match, headers=read, json={})
        assert applicable.status_code == 200 and applicable.json()["record"][
            "id"
        ] == str(document.id), applicable.text
        assert (
            http.post(
                match, headers=read, json={"include_historical": True}
            ).status_code
            == 403
        )
        unrelated = http.post(
            f"{root}/work-items/{source.id}/applicable-knowledge/{document.id}/query",
            headers=read,
            json={},
        )
        assert unrelated.status_code == 200 and unrelated.json() is None, unrelated.text
        finding_action = f"{root}/knowledge/{finding.id}/actions/create-work"
        followup = {"title": "Fix worker shutdown"}
        headers = {**write, "Idempotency-Key": "finding-follow-up"}
        created = http.post(finding_action, headers=headers, json=followup)
        assert created.status_code == 201, created.text
        work = created.json()
        assert work["provenance"]["source_knowledge_record_id"] == str(finding.id)
        assert http.post(finding_action, headers=headers, json=followup).json() == work

        path = f"{root}/assignments/batch"
        batch = {
            "action": "create",
            "commands": [
                {
                    "work_item_id": work["id"],
                    "actor_id": str(actor_id),
                    "role": "assignee",
                },
                {
                    "work_item_id": str(source.id),
                    "actor_id": str(actor_id),
                    "role": "reviewer",
                },
            ],
        }
        assert http.post(path, headers=read, json=batch).status_code == 403
        idempotent = {**write, "Idempotency-Key": "assignment-batch"}
        created_batch = http.post(path, headers=idempotent, json=batch)
        assert created_batch.status_code == 200, created_batch.text
        assignments = created_batch.json()
        assert http.post(path, headers=idempotent, json=batch).json() == assignments
        first, second = assignments
        assignees = f"{root}/work-items/{work['id']}/assignees/query"
        participants = http.post(assignees, headers=read, json={"limit": 1})
        assert participants.status_code == 200, participants.text
        assert participants.json()["total"] == 1
        assert participants.json()["items"][0]["actor"]["id"] == str(actor_id)
        assert participants.json()["items"][0]["assignment"] == first
        assert (
            http.post(assignees, headers=read, json={"state": "ended"}).status_code
            == 403
        )
        end = http.post(
            path,
            headers=write,
            json={
                "action": "end",
                "commands": [
                    {
                        "assignment_id": first["id"],
                        "expected_version": first["version"],
                    },
                    {"assignment_id": second["id"], "expected_version": 999},
                ],
            },
        )
        assert end.status_code == 422, end.text
        assert (
            end.json()["error"]["details"]["error_code"]
            == ErrorCode.VERSION_CONFLICT.value
        )
        unchanged = http.get(f"{root}/assignments/{first['id']}", headers=read)
        assert unchanged.status_code == 200 and unchanged.json() == first
        reviewer = f"{root}/assignments/{second['id']}"
        non_assignee = http.post(
            f"{reviewer}/actions/unassign",
            headers=write,
            json={"expected_version": second["version"]},
        )
        assert non_assignee.status_code == 404, non_assignee.text
        assert non_assignee.json()["error"]["code"] == ErrorCode.ASSIGNMENT_NOT_FOUND
        assert http.get(reviewer, headers=read).json() == second
        unassign = f"{root}/assignments/{first['id']}/actions/unassign"
        stale = http.post(unassign, headers={**write, "If-Match": '"2"'})
        assert stale.status_code == 412, stale.text
        ended = http.post(
            unassign, headers={**write, "If-Match": unchanged.headers["ETag"]}
        )
        assert ended.status_code == 200, ended.text
        assert ended.json()["ended_at"] and ended.headers["ETag"] == '"2"'
