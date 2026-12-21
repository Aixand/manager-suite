# CLI, REST, Python client and MCP

Use the CLI for local administration, the HTTP client for remote Python code
and MCP for tool calls. They share the same workspace and version checks.

## Start a local server

From `work-manager/`, follow [workspace access](access.md) to initialize a
database, grant access and issue a credential. Start the server in one terminal.

```sh
uv run --locked --all-extras work-manager --database work-manager.db serve
```

Check `http://127.0.0.1:8000/health/ready` for readiness, `/health/live` for
liveness and `/version` for API compatibility. To serve the browser interface
as well, use the [web build and startup command](web.md#serve-the-standalone-app).

In a second terminal, set `WORK_MANAGER_CREDENTIAL` from your secret store.
Replace `WORKSPACE_ID` with the workspace UUID printed by `init`.

```sh
uv run --locked --all-extras work-manager --mode remote --url http://127.0.0.1:8000 \
  --workspace WORKSPACE_ID --json work list
```

Global options precede the command. For local operation, replace `--mode remote`
and `--url` with `--database work-manager.db`. Use `--input -` to read a JSON
command from standard input. Application errors go to standard error as JSON.

| Exit code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Other application failure |
| 2 | Invalid input or unavailable resource |
| 3 | Access failure |
| 4 | Conflict or failed precondition |

## Read work from Python

Set `WORK_MANAGER_WORKSPACE` to the same UUID. The client appends `/api/v1/`
to the origin and closes its connection pool when the context exits.

```python
import os
from uuid import UUID

from work_manager.client import WorkManagerClient

workspace = UUID(os.environ["WORK_MANAGER_WORKSPACE"])
with WorkManagerClient(
    "http://127.0.0.1:8000", os.environ["WORK_MANAGER_CREDENTIAL"]
) as client:
    page = client.work.list(workspace, limit=10)
    for item in page["items"]:
        print(item["id"], item["title"])
```

The [HTTP client](../src/work_manager/client.py) groups operations by resource,
including `work`, `events`, `knowledge` and `outcomes`. For the complete API,
`client.rest` exposes a typed method per operation ID in the
[OpenAPI document](../work-manager.openapi.json).

## Write and query through REST

- For versioned resources, send the strong numeric ETag in `If-Match` or
  the documented `expected_version` body field. Read the resource again
  before reconciling a conflict.
- On supported creates and batches, send `Idempotency-Key` and reuse it
  only for an equivalent retry. Bulk requests use `command_type` to select
  the payload. Inspect the failed command index and commit result.
- Keep a discovery cursor with its original workspace, query and access
  scope. Restart on `STALE_CURSOR`. See [discovery](discovery.md) for filters.
- History, archived dependency endpoints and reports containing earlier
  assessments require `workspace.history.read`. To include archived or
  deleted endpoints in a dependency read, request `historical=true`.
- A [subscription poll](portability.md#consume-events) advances the durable
  position only when the client acknowledges the batch.

## Configure the listener

Pass `serve --config settings.json` to select a JSON file. Matching
`WORK_MANAGER_*` environment variables override file settings. Explicit CLI
options take precedence. See [server settings](../src/work_manager/interfaces/settings.py)
for the complete list and validation rules.

The default listener is `127.0.0.1:8000`. Nonloopback listeners require both
`tls_certificate` and `tls_private_key`. Set `cors_origins` to explicit
origins for cross-origin browser clients.

`WORK_MANAGER_REQUEST_TIMEOUT` sets the REST and MCP deadline in seconds.
If it expires before commit, the transaction rolls back with
`SERVICE_UNAVAILABLE`. SQLite can finish a commit already in progress.
Check the result before retrying an uncertain write.

## Connect an MCP host

For stdio, supply `WORK_MANAGER_CREDENTIAL` to the child process. Use an
absolute database path when the host starts outside the checkout.

```sh
uv run --locked --all-extras work-manager --database work-manager.db mcp serve
```

For Streamable HTTP, use `mcp serve --transport streamable-http --oauth-config
oauth.json` with TLS settings and an HTTPS introspection endpoint. Configure
`issuer_url`, `resource_url` ending in `/mcp`, `introspection_url` and
`subject_principals` mapping external subjects to local principal IDs. Set
`WORK_MANAGER_MCP_INTROSPECTION_CLIENT_ID` and
`WORK_MANAGER_MCP_INTROSPECTION_CLIENT_SECRET` in the server environment.
The authorization server must return the registered issuer, resource audience,
subject, expiry, client ID and `work-manager.mcp` scope for an active token.

Use `work_export`, `work_preview_import` and `work_import` to transfer data
within the authorized workspace. Import requires the previewed plan and target
generation. The encoded tool result includes structured content and a JSON text
copy. The default limit is 128 MiB. Lower it with
`WORK_MANAGER_MAXIMUM_MCP_RESPONSE_BYTES`. A mutation that exceeds the budget
returns `RESPONSE_LIMIT_EXCEEDED` and rolls back.

## Public contract versions

The public interfaces are provisional during `0.x` releases. Check the specific
contract before upgrading a client or exchanging data.

| Contract | Version source |
| --- | --- |
| Python package and SDK | [Package metadata](../pyproject.toml), REST `/version` and MCP `serverInfo.version` |
| REST | `/api/v1` and [OpenAPI](../work-manager.openapi.json) |
| Discovery and context | `grammar_version: 1` and `profile_version: 1` |
| Portability | `format_version: 1.0.0` and `domain_schema_version: 0.1.0` |
| Events | `event_schema_version: 1` on the envelope |
| Storage | [Alembic revision 0015](migrations.md) |
| MCP | Negotiated during initialization with the installed SDK |
