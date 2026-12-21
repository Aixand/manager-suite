# Work Manager documentation

Work Manager tracks what needs doing, who owns it and how the result was verified.
Each workspace keeps its own work items, actors, decisions and history.

## Start here

- [Create and reopen a database](getting-started.md) with Python or the CLI.
- [Run the release dependency example](examples/release-check.md) in a temporary installation.
- [Grant workspace access](access.md) and [open the web app](web.md).
- [Trace a request through the application](architecture.md) to see where changes are stored.

## Workflows

The Python examples use independent in-memory databases unless a guide calls for
persistent storage. Run them in the [local environment](getting-started.md).

| Goal | Guide |
| --- | --- |
| Turn a note into a task | [Capture and triage](intake.md) |
| Group tasks under a project or across collections | [Organization](organization.md) |
| Start, pause, complete or reopen work | [Lifecycle](lifecycle.md) |
| Explain why an item is blocked | [Dependencies](dependencies.md) |
| Set deadlines and track progress | [Planning](planning.md) |
| Delegate work and check workload | [Assignments](assignments.md) |
| Preserve a decision and its rationale | [Knowledge](knowledge.md) |
| Verify a result against acceptance criteria | [Outcomes](outcomes.md) |
| Compare and restore recorded changes | [History](history.md) |
| Query work, search text or collect context | [Discovery](discovery.md) |
| Repeat tasks or update a selection | [Templates and bulk changes](templates.md) |

## Reference and development

- [Embedded Python API](python.md) and [CLI, REST, HTTP client and MCP](interfaces.md)
- [Workspace transfers, backups and events](portability.md) and [database migrations](migrations.md)
- [Troubleshooting](troubleshooting.md) and [development and contributions](development.md)
