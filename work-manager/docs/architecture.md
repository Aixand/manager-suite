# How Work Manager stores a change

The embedded API, CLI, REST server and MCP tools share application operations.
The web app and HTTP client reach those operations through REST.

```mermaid
flowchart TD
    accTitle: Work Manager request paths
    accDescr: The browser and remote clients call REST. REST, MCP and local callers use the same application operations, which write to SQLite through a repository.
    Clients[Web app and remote clients] --> REST[REST API]
    REST --> Service[WorkManager]
    MCP[MCP tools] --> Service
    Local[Embedded Python and local CLI] --> Service
    Service --> Repo[Repository and transaction]
    Repo --> DB[(SQLite)]
```

## Follow a write

When a caller completes a task, the application checks its expected version and
the workspace transition rules. The repository saves the change, history and
outgoing event in the same transaction. A failed write rolls back those records
together. A consumer can [poll and acknowledge events](portability.md#consume-events)
after commit.

A task's `version` protects edits. Its `definition_revision` identifies the
requirements being assessed. Completing a task changes its status while leaving
that definition intact. Changing an acceptance criterion can create a new
definition and make an earlier assessment stale.

## Find the code

| Responsibility | Source |
| --- | --- |
| Open a database and manage its lifetime | [Python entry point](../src/work_manager/__init__.py) |
| Model work, states and relationships | [Domain types](../src/work_manager/core/) |
| Expose feature operations and storage contracts | [WorkManager](../src/work_manager/application/service.py) and [repository protocols](../src/work_manager/application/ports.py) |
| Run transactions and apply migrations | [Database](../src/work_manager/persistence/database.py) and [repository](../src/work_manager/persistence/repository.py) |
| Translate requests and results | [Transport adapters](../src/work_manager/interfaces/) and [HTTP client](../src/work_manager/client.py) |
| Present workspace data | [Web app](../web/src/) |

## Choose a trust boundary

A local process with database access can administer the installation.
Restrict filesystem access to the database and backups. Remote requests use
[workspace grants](access.md). An actor identifies who performed a change.
The principal’s grants determine which operations a remote caller can perform.
