# Work Manager web app

The React and TypeScript app uses the existing Work Manager REST API and runs
on the same origin as FastAPI. It is built from the
[BBB design system](https://ui.beepboopbit.com/) components copied into
`src/bbb/`, which this project owns and may edit.

For setup, sign-in, keyboard shortcuts and workspace controls, see the
[web app guide](../docs/web.md). Prepare [workspace access](../docs/access.md)
before starting the development server.

## Develop the app

Use Node.js 20.19+ in the 20 series, or 22.12+. From `work-manager/`, install
the dependencies with `npm --prefix web ci`. Run the following commands in
separate terminals.

```sh
uv run --locked --all-extras work-manager --database work-manager.db serve
npm --prefix web run dev
```

Open `http://127.0.0.1:5173/app/`. Set `WORK_MANAGER_API_ORIGIN` on the Vite
process if the REST server uses a different address.
`npm --prefix web run typecheck` regenerates and checks the TypeScript types.

### Browser tests

`web/tests/browser/` drives the built app in headless Chromium against a running
server. Use a scratch database, because the tests create items, labels, views,
and templates. Replace the workspace ID and credential file path below.

```sh
npm --prefix web run build
WORK_MANAGER_BASE=http://127.0.0.1:8000 \
WORK_MANAGER_WORKSPACE="WORKSPACE_ID" \
WORK_MANAGER_TOKEN_FILE="/path/to/credential" \
npm --prefix web run test:browser
```

`CHROME_PATH` selects a Chromium executable, and `WORK_MANAGER_SHOTS` saves
screenshots. Each test file also runs alone with `node web/tests/browser/<name>.mjs`.

### Adding a feature

Keep navigation, session setup and the workspace shell under `src/app/`.
Put screens and their supporting code under `src/features/<feature>/`. Shared
helpers live under `src/shared/`. Add an endpoint in the appropriate
`src/api/` group, using the client passed in by `workManager`. The shared
client owns bearer credentials, request limits, cancellation support, version
headers and pagination helpers. Keep the generated OpenAPI types separate.

Use `queryKeys` in `src/shared/cache.ts` for queries. Every key starts with
its resource family and workspace ID. Add the mutation's affected families
to `effects` and call `refreshAfter` on success. Use the optional item ID for
item-specific keys. Assigning or ending an assignment refreshes both the
item's people and the workspace workload. The work prefix includes list
rows, counts, the planner and project summaries. Pass updated work items to
`changed` from the work context to update versions immediately and protect
unsaved edits in the open panel.

The browser tests require a disposable workspace. Seed an inbox item with
"profile" in its title, a project and a collection for the navigation test.
Set `WORK_MANAGER_READER_TOKEN_FILE` to a read-only credential for the
capability test. Run a subset with, for example,
`npm --prefix web run test:browser -- workload conflict`. The runner fails
on a nonzero process exit or a reported FAIL assertion.

## Design system (BBB)

`src/bbb/` holds the copied BBB components and foundations (source 0.5.0, copied from
`bbb-design` commit `e0e0aef` before that release was published), recorded in `src/bbb/.bbb-source.json`. `bbb.json` stores the registry and
stylesheet settings. Commit both with the app.

- BBB requires React 19.2+, TypeScript 6.x, and plain CSS. `typescript` is on
  6.x. `openapi-typescript` still declares a TypeScript 5 peer, so `package.json`
  maps that peer to the project's TypeScript with an npm `overrides` entry.
- `lucide-react` and `react-aria-components` are pinned to the versions BBB
  tests against.
- `Avatar`, `DropdownMenu`, `Pagination`, and `SidebarNavigation` each have a one-line null
  guard for `noUncheckedIndexedAccess`. Keep those when you refresh the copy.
- `src/app/brand.ts` sets the theme: the Aixand colors in `src/app/palette.ts`, copied from
  `aixand-suite/apps/web/src/branding/palette.ts`, with fonts bundled from Fontsource.
- Add components with the BBB CLI, for example
  `npx @beepboopbit/ui@latest add <name>`. The public registry rate-limits
  bursts; `--registry <directory>` accepts a local copy of the same release.
- The `src/styles.css` manifest imports app, feature and shared styles in cascade order. They use BBB
  design tokens such as `--bbb-color-accent` and `--bbb-space-4`.
