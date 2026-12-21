# Develop and verify Work Manager

Run the package checks from `work-manager/`. The Python project has its own
[dependency lock](../uv.lock). For browser builds, generated TypeScript and
Chromium tests, see [web development](../web/README.md).

## Report a problem or suggest a change

Manager Suite accepts [issues](../../CONTRIBUTING.md) for bugs, usage questions,
feature requests and documentation corrections. External pull requests are
currently closed. Include the smallest reproducible example and the expected
and observed results. Follow the [security policy](../../SECURITY.md) for
private vulnerability reports.

## Set up a checkout

```sh
uv sync --locked --all-extras
uv run --locked --all-extras python examples/release_check.py
uv run --locked --all-extras pytest tests/test_architecture.py
```

The package also supports `./dev.sh develop`, `./dev.sh check`, `./dev.sh test`
and `./dev.sh build`. On Windows use `.\dev.ps1`. Run `./dev.sh lock` after
changing dependencies to refresh `uv.lock` and the exported `requirements-dev.lock`
used by Manager Suite CI.

## Build a native installer

From the Manager Suite root, use uv 0.12.7, Python 3.12.14 and Node.js with npm
(CI uses Node.js 24.21.0). Choose a new output directory for each build.

```sh
uv python install 3.12.14
python3 -B scripts/ci_release.py validate --product work-manager
python3 -B scripts/build_installers.py --product work-manager --output dist/work-candidate
./dev.sh install --artifact dist/work-candidate/products/work-manager --prefix "$HOME/.local/share/aixand/products"
```

The build tests the installed command, SQLite persistence, upgrades and removal
in temporary stores. It bundles the web app and the CLI, client, server and MCP
extras. After installing, add the prefix’s `bin` directory to `PATH`.
Use [workspace access](access.md) to initialize a database and grant permissions.
With an installed command, omit the `uv run --locked --all-extras` prefix.
See [suite installation](../../docs/INSTALLATION.md) for other platforms and
[release operations](../../docs/releases.md) for candidate and tag workflows.

## Add a capability

Work Manager is one application with shared storage. Start with the feature
package under `src/work_manager/application/`. For example, an event read goes
from `WorkManager.list_domain_events` through `application/events/api.py` to
`EventQueryOperations.list_domain_events` in `application/events/queries.py`.
The REST handler lives in `interfaces/rest/events.py`.

1. Keep domain invariants and types in `core/`. Keep transport validation,
   authorization and response mapping at their existing boundaries. An
   application service receives storage and any collaborators it calls.
2. Put queries, mutations and their validation beside one another in the
   feature package. Bind each supported operation explicitly in its `api.py`
   with `Methods` from `delegation.py`. Import that binding in the body of
   `WorkManager` in `application/service.py`. This preserves the flat Python API,
   static call signatures, and a link to the implementation for introspection.
   Services are constructed per call and retain no state between transactions.
3. Select the smallest applicable protocol from `application/ports.py` for each
   helper. Use the aggregate when work spans capabilities. Implement new database
   operations in a collaborator under `persistence/` and expose them from
   `SqlAlchemyWorkRepository`. All collaborators for a transaction share the
   session. Share its `HistoryWrites` buffer for revision tracking and its
   `ReadScope` for caller visibility. Use the attributed event path for writes.
4. Reuse `BoundStorage` when a caller already owns the transaction. A public
   write gets a savepoint with separate pending history. Keep the caller,
   deadline, and history visibility when opening it. The outer transaction
   controls commit. Test failure after a partial write and retry with the same
   idempotency key. See `tests/test_composition.py`.
5. Expose the operation only on the intended transports. REST and MCP own
   their handlers in `interfaces/rest/` and `interfaces/mcp/`. Typed SDK
   helpers live in `interfaces/sdk/`. Regenerate bindings with the commands
   below and test the installed extras.

`tests/test_architecture.py` checks forbidden layer dependencies, unconditional
module and class-body import cycles, nested discovery, and service inheritance.
Before a move, record the public surface in a fresh directory outside the
project. Keep the directory for comparison using the same Python environment.

```sh
before="$(mktemp -d)"
uv run --locked --all-extras python qualification/inventory.py "$before/inventory.json"
uv run --locked --all-extras python qualification/contracts.py "$before/signatures.json"

# After the move
after="$(mktemp -d)"
uv run --locked --all-extras python qualification/inventory.py "$after/inventory.json"
uv run --locked --all-extras python qualification/contracts.py "$after/signatures.json" \
  --baseline "$before/signatures.json"
```

The comparison ignores implementation locations and new tests. Check OpenAPI,
the logical schema, and generated client separately. The comparison normalizes
the implementation module of a named annotation, so retain tests that import
the supported public types directly.

## Build and verify

```sh
uv run --locked --all-extras pytest
uv run --locked --all-extras pyright
uv run --locked --all-extras python tests/qualify_distribution.py
uv run --locked --all-extras ruff check
uv run --locked --all-extras ruff format --check
```

When a REST contract changes, regenerate the OpenAPI and client files and
review their diffs before running the checks again.

```sh
uv run --locked --all-extras python -m work_manager.interfaces.openapi > work-manager.openapi.json
uv run --locked --all-extras python -m work_manager.interfaces.generate_rest_client > src/work_manager/interfaces/rest_client.py
uv run --locked --all-extras ruff check --fix src/work_manager/interfaces/rest_client.py
uv run --locked --all-extras ruff format src/work_manager/interfaces/rest_client.py
```

The distribution check builds a wheel and source archive, compares the packaged
schemas and license with the source, and exercises the installed core package
and each interface extra in separate environments.

## Run the full baseline

Use a fresh output directory for each run. The runner records source hashes,
dependencies, architecture checks, test results, coverage and command logs.

```sh
output="$(mktemp -d)"
uv run --locked --all-extras python qualification/baseline.py "$output/baseline"
```

Keep generated results, task notes and drafts outside published documentation.
The local `.work/` directory is ignored by Git.

## Check the documentation

From the Manager Suite repository root, run the Markdown checker.

```sh
python3 -B scripts/checks/check-docs.py --root .
```

Keep the [documentation index](README.md) and [publication manifest](publication.json)
in sync. Use paths relative to the Markdown file for links and one H1 per page.
Follow the [suite publication guide](../../docs/publication.md) to preview the
component and import a committed revision.
