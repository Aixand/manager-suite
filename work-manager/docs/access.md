# Grant workspace access

Create a principal for a browser or remote client, map it to an actor in one
workspace and issue a bearer credential. Run these commands locally from
`work-manager/` with access to the database.

## Identify the workspace and principal

```sh
uv sync --locked --all-extras
uv run --locked --all-extras work-manager --database work-manager.db --json init
uv run --locked --all-extras work-manager --database work-manager.db --json access create-principal browser
```

Use `defaults.workspace_id` for `WORKSPACE_ID` and `defaults.system_actor_id`
for `ACTOR_ID` in this local example. Use the new principal's `id` for
`PRINCIPAL_ID`. For individual attribution, select the person's active
workspace actor instead of the shared system actor.

## Grant permissions and issue a credential

```sh
uv run --locked --all-extras work-manager --database work-manager.db --workspace WORKSPACE_ID \
  access grant PRINCIPAL_ID ACTOR_ID workspace.read workspace.write workspace.history.read
uv run --locked --all-extras work-manager --database work-manager.db access issue PRINCIPAL_ID
```

The last command prints the token once to standard output and reports the
credential ID separately. Keep the token private. Save the ID for revocation.
Use the token to sign in to the [web app](web.md), or supply it through
`WORK_MANAGER_CREDENTIAL` to a [remote CLI or MCP client](interfaces.md).

| Capability | Use |
| --- | --- |
| `workspace.read` | Read current workspace data |
| `workspace.write` | Create and change work |
| `workspace.history.read` | Read history and operations that include historical data |
| `workspace.export` and `workspace.import` | Transfer workspace data in the corresponding direction |
| `workspace.events.read` and `workspace.events.manage` | Read events and manage subscriptions |

Grant only the capabilities needed for the client. A read-only client can start
with `workspace.read`. Assigning someone as an owner or reviewer does not grant
transport access.

## Revoke a credential

Use the credential ID from issuance, which differs from the principal ID.

```sh
uv run --locked --all-extras work-manager --database work-manager.db access revoke CREDENTIAL_ID
```

Installation backups contain grants and credential verifiers. After
[restoring a backup](portability.md#protect-backups), review credentials
revoked since the backup was taken.
