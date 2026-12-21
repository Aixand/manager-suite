# Work Manager

Work Manager stores work items, dependencies, decisions and evidence in SQLite.
Use it directly from Python or connect a browser, command-line client or MCP
host to the same installation.

## Try it locally

From `work-manager/`, use uv with Python 3.11–3.14 and SQLite 3.35 or later
with JSON functions and FTS5. This example uses a temporary database.

```sh
uv sync --locked
uv run --locked python examples/release_check.py
```

The example creates two tasks and makes publication depend on review. It
completes the review, reopens the database and prints the task ready to start.

```text
Before review: 1 blocker
Ready: Publish release notes
```

## Install through Manager Suite

Use the [native installer build](docs/development.md#build-a-native-installer)
to package Work Manager alone or include it in the Manager Suite collection.
The native build includes the web app. Python packages keep the CLI, client,
server and MCP dependencies optional.

## Documentation

- [Getting started](docs/getting-started.md) covers a persistent database and your first task.
- [Web app](docs/web.md) covers sign-in, navigation and editing.
- [Python API](docs/python.md) and [public interfaces](docs/interfaces.md) cover embedded use, REST, CLI and MCP.
- [Documentation index](docs/README.md) lists the workflow guides, storage reference and examples.

## Development and support

See [development](docs/development.md) for tests and builds, and
[web development](web/README.md) for frontend changes.
Follow the [Manager Suite contribution policy](../CONTRIBUTING.md) when
reporting issues and the [security policy](../SECURITY.md) for private reports.

Work Manager is licensed under [Apache-2.0](LICENSE).
