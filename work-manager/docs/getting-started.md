# Create your first work item

Create a SQLite database, edit a task and read it from a second connection.
The embedded package runs locally without a server or credentials.

## Set up the environment

Run these commands in the `work-manager/` directory of the Manager Suite checkout.
Use uv with Python 3.11–3.14 and SQLite 3.35 or newer with JSON functions and FTS5.

```sh
uv sync --locked
uv run --locked python examples/release_check.py
```

The [release example](examples/release-check.md) should end with
`Ready: Publish release notes`. Its temporary database is removed on exit.

## Save a task

Run `uv run --locked python` and paste the following into the interpreter.
Start with a fresh `work-manager.db` for this exercise. Each run adds a task.

```python
from work_manager import open_work_manager

with open_work_manager("work-manager.db") as manager:
    defaults = manager.initialize_storage().defaults
    workspace = defaults.workspace_id
    item = manager.create_work_item({"title": "Review search performance"})
    updated = manager.update_work_item(
        workspace,
        item.id,
        {"intent": "Identify the slowest query"},
        expected_version=item.version,
    )

with open_work_manager("work-manager.db") as manager:
    saved = manager.get_work_item(workspace, item.id)
    assert saved.version == updated.version
    print(saved.title.value, saved.version)
```

Expect `Review search performance 2`. The update requires the version you read.
If another writer changes the task first, [resolve the conflict](troubleshooting.md)
before applying your edit.

`initialize_storage()` applies migrations and creates the default workspace,
system actor, task type and pending status. Calling it again returns the same
defaults. Later connections can read an initialized database directly.
When you omit the path, Python uses `WORK_MANAGER_DATABASE_URL` or the file
`work-manager.db` in the current directory.

## Inspect the same workspace from the CLI

Leave the Python interpreter with `exit()`. The CLI and network adapters are optional. Install the extras and run `init`
against the same file to print its identifiers.

```sh
uv sync --locked --all-extras
uv run --locked --all-extras work-manager --database work-manager.db --json init
```

Replace `WORKSPACE_ID` with `defaults.workspace_id` from that output.

```sh
uv run --locked --all-extras work-manager --database work-manager.db --workspace WORKSPACE_ID work list
```

The list should include the saved task. Continue with [capture and triage](intake.md)
or [set up access for the web app](access.md).
