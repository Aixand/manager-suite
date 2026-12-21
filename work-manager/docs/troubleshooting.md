# Troubleshoot Work Manager

Start by checking the database path, workspace ID and interface. Two commands
run from different directories can open different files named `work-manager.db`.

## The server is running but the workspace is missing

Check `/health/ready` on the server origin. Compare the server's database
path with the one passed to `init`. On an initialized installation, run
the following from `work-manager/` to list the workspace IDs.

```sh
uv run --locked --all-extras work-manager --database work-manager.db workspace list
```

Use an absolute path if the server and CLI have different working directories.
For an older database, review the [upgrade procedure](migrations.md) first.

## Sign-in fails or a page is missing

The web app clears the credential on reload. Check that the principal is
active, the credential is current and the grant maps to an active actor in the
selected workspace. A missing history grant can hide activity or reports even
when ordinary work is visible. Review [workspace access](access.md).

## A task is missing from a queue

Intake views normally exclude duplicates, superseded items and terminal work.
Check the item's [disposition](intake.md#choose-a-queue), status and parent.
An archived ancestor can hide a task. If it appears in a queue but cannot
start, inspect its [blockers](dependencies.md#find-actionable-work).

## A write or query conflicts

| Signal | Recovery |
| --- | --- |
| `VERSION_CONFLICT` | Read the current version, compare changes and reapply the intended edit. |
| `STALE_CURSOR` | Restart the query from its first page. |
| `BULK_SELECTION_STALE` | Preview the selection again and review its new membership before applying. |
| HTTP 429 | Reduce parallel requests and retry after capacity becomes available. |
| Timeout during a write | Check the stored result. For an equivalent supported retry, reuse the original idempotency key. |

For a reproducible issue, include the package version, interface, operation and
sanitized error in a [support request](../../SUPPORT.md). Keep credentials,
workspace data and backups private.
