# Upgrade an existing database

Use the local CLI to migrate a SQLite installation before starting the server. Keep a
verified backup so that you can recover the original data separately.

## Prepare and migrate

Stop writers. Use the installed version that matches the existing schema to
create and validate a backup in a new private directory. Backup validation
requires that version's migration head. If the old version lacks backup
commands, make a consistent SQLite backup before upgrading.

```sh
work-manager --database work-manager.db backup create before-upgrade
work-manager --database work-manager.db backup validate before-upgrade
```

Switch to the [new CLI environment](getting-started.md) and migrate the same
database. Use an absolute path if you changed directories.

```sh
uv run --locked --all-extras work-manager --database work-manager.db migrate
```

Check the workspace IDs and counts before resuming clients. See
[installation recovery](portability.md#protect-backups) for the effects on credentials and
subscriptions.

## Storage changes by revision

Migration `0002` preserves prototype SQLite records. Revision `0003` adds collections
and memberships, backfills work-item positions by creation timestamp and ID, preserves
recorded activity, and inserts missing built-in work types. Revision `0004` indexes
existing origins, stores editable references and deferral details, and adds scoped
duplicate and supersession history.

Revision `0005` adds lifecycle configuration and timestamps, maps existing Paused and
Review categories to Active, and retains their status IDs and display names. Existing
rows retain unknown lifecycle timestamps when no reliable history exists. The upgrade
requires a live SQLite database and runs forward only.

Revision `0006` adds explicit blockers while preserving links and activity.
An upgrade that detects corrupt relationships reports the affected IDs for repair.

Revision `0007` adds indexed planning and attributed progress fields to existing work
items. It preserves unknown planning information and earlier activity. Historical
completion deadlines are available for completions with a recorded snapshot.

Revision `0008` adds workspace-scoped actor keys, external identities, and assignment
periods. It preserves actor IDs, default references, and activity attribution. It
assigns `system` to the existing default and `actor-<id>` to other existing actors.
Earlier external references retain their original text. New mapping and assignment tables
start empty.

Revision `0009` upgrades prototype knowledge in place, preserving IDs, Markdown, work
associations, and timestamps. Earlier creator attribution remains unknown. Earlier
decisions become unaccepted proposals. Decision revisions and acceptance snapshots are
recorded as work proceeds through the new API. The migration also adds typed
relationship endpoints and preserves existing links and their activity.

Revision `0010` adds outcomes, evidence, and append-only evaluations and decisions. It
snapshots each existing work item's known current definition and preserves existing
activity. Earlier unavailable definitions and evaluations remain unknown. Existing
completed work remains completed and begins as `not_assessed`.

Revision `0011` adds shared history and activity operation metadata. It snapshots the
known current state of existing mutable resources at their existing versions and indexes
the work baselines and accepted decision content already recorded. Earlier unavailable
states remain gaps in coverage. Original activity keeps its IDs and contents, with
operation IDs available for new writes.

Revision `0012` adds labels and their associations, workspace discovery generations, and
the SQLite FTS5 search index. It builds projections from existing canonical records and
preserves existing IDs, revisions, and activity.

Revision `0013` adds templates, recurrence definitions and occurrence receipts, saved
views, and bulk operation receipts. It extends existing activity and history to these
resources and preserves workspace-scoped references.

Revision `0014` adds the event outbox, subscriptions, persisted positions, stream
generation, and import receipts. Events start at the migration boundary. Earlier
activity remains available through history queries.

Migration `0015` adds principals, credential verifiers, workspace grants,
and access audit records. Workspace packages exclude this information. SQLite
installation backups include it along with event state and cursor keys, so a
restored backup can reintroduce a credential that was revoked after the backup.
