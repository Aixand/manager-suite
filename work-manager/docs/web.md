# Use the Work Manager web app

Serve the React app and the REST API together. Start in `work-manager/` and
[create a browser credential](access.md) for the workspace you want to open.

## Serve the standalone app

The [native Manager Suite installer](development.md#build-a-native-installer)
includes the compiled app. After granting access, run
`work-manager --database work-manager.db serve`. An explicit `--web-dist`
overrides the bundled directory.

### Build from source

Use Node.js 20.19+ in the 20 series, or 22.12+. The build regenerates frontend
types from the published OpenAPI document.

```sh
npm --prefix web ci
npm --prefix web run build
uv run --locked --all-extras work-manager --database work-manager.db serve --web-dist web/dist
```

Open `http://127.0.0.1:8000/`. FastAPI serves the app at `/app/` and the REST
API at `/api/v1`.

Sign in with the workspace ID and bearer credential. The app keeps the credential in
memory and clears it on sign-out or reload.

## Find work in the sidebar

Bookmark any sidebar page to return to the same view. The available pages
depend on your workspace permissions.

| Area | What you can do |
| --- | --- |
| Plan | Capture work in Inbox, review today's schedule or look ahead by due date. |
| Queues | Move work between Selected, Backlog and Deferred. Set a review date or resume a deferred item. |
| Projects | Switch between a list and a board grouped by status. Use collections to group work across projects. |
| Filters | Find overdue or unassigned work. Combine conditions, check the results and save a view. |
| Review | Find deferred work due for review and outcomes awaiting verification, acceptance or reassessment. |
| Library | Record knowledge and decisions, download reports or preview a revision before restoring it. |
| Workspace | Manage actors, workload, labels, templates, schedules, status rules, subscriptions and transfers. |

## Add and find work

`Q` opens the new-item dialog. Phrases in the title fill in the other fields, and each
one shows as a chip that can be turned back into plain words.

| Phrase | Sets |
| --- | --- |
| `today`, `tomorrow 3pm`, `friday`, `in 3 days`, `2026-12-24 09:30` | Due date (5 pm when no time is given) |
| `p1` to `p4` | Priority, from critical to low |
| `#project` | The project it goes into |
| `@label` | A label, repeatable |
| `~45m`, `~1h30m` | Estimate |

"Add item" at the end of a list adds straight to that queue, day, or project. `⌘K`,
`Ctrl+K`, or `/` opens the palette, which searches work and jumps to any page or project.
`Esc` closes the open item, and `?` lists the shortcuts.

## Edit an item

Opening an item shows it beside the list. Status, priority, queue, and due date sit at the
top. The sections below hold everything else. Closing an item with unsaved edits asks first.

| Section | Covers |
| --- | --- |
| Details | Title, intent, description, expected outcome, and labels |
| Plan | Status transitions, lifecycle actions and history, priority, due date, planned window, estimate, progress, logged effort, queue moves, deferral, maturity, and duplicate marks |
| People | Owner (set, transfer, clear), assignments, assigning an actor, and ending an assignment |
| Outcome | Acceptance criteria, work results, evidence linked to criteria, outcome assessments, verification status, and accept, reject, accept with exception, or withdraw |
| Relations | Parent, children, collections, saving the item as a template, blockers, prerequisites, and dependents |
| Activity | Recent history for the item (needs the history read capability) |

Completing an item from its checkbox offers an undo that restores its status and queue.

Lists can be shown as rows or as a table. Both support bulk queue moves and bulk priority
changes. Bulk changes run a preview before they write.

Edits use optimistic locking. If an item changes while it is open, saving shows
a notice and keeps the server's version. Reload the item to see the latest values.

The sidebar hides the pages a credential cannot open. The app reads the
credential's capabilities from `GET /api/v1/workspaces/{id}/access`. Item pickers
search the server, so any item can be chosen, not only the first page.

Some features need capabilities beyond read and write. Activity, dependency
readiness, outcomes, and reports need the history read capability
(`workspace.history.read`). Export needs `workspace.export`, and import needs
`workspace.import` and history read. Without a capability the app explains what
is missing and keeps the rest of the page usable.

## Other API operations

Use the [REST API or Python client](interfaces.md) for status migrations, event replay
and relationship graph queries.

## Request limits

The server handles 8 requests at once by default (`maximum_concurrent_requests`), shared by
everyone using it, and answers 429 beyond that. The app sends at most four API requests at a
time and retries a refused one. The app's own files come from the same server without that
protection, so raise the limit when several people use one installation.
