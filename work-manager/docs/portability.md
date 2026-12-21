# Transfer work and recover an installation

Use a workspace package to exchange work across installations. Use a database backup to
recover an entire installation, including credentials and event positions.

## Choose an export profile

Use `export_workspace` for a workspace transfer or `export_project`,
`export_collection`, and `export_selected_resources` for a bounded selection. Selective
exports accept typed resource references or a discovery query. Preview methods return
the manifest for the selection made at that read cut.

- The `definition` profile carries reusable definitions and configuration. Independent
  imports give those resources new identities and starting versions.
- The `current_state` profile carries current resources and the immutable records they
  depend on. It reports historical coverage in the manifest.
- The `full` profile carries available workspace revisions and activity with their
  original identifiers and attribution. A faithful transfer uses the source workspace
  identity.

The `1.0.0` portability package has a workspace-scoped manifest and a SHA-256 integrity
digest. `serialize_package` writes the canonical JSON representation with sorted object
keys, compact separators, and escaped non-ASCII characters. The digest covers the
package except the manifest’s integrity member. It verifies the supplied bytes against
the manifest. Source authentication remains the responsibility of the transfer channel.

## Export, import and restore a copy

Run this example once in an empty directory. It creates two installations, a transfer
file, a backup directory and a recovered database.

```python
from pathlib import Path

from work_manager import InstallationAdmin, open_work_manager
from work_manager.application.portability_codec import serialize_package

with open_work_manager("source.db") as source:
    workspace = source.initialize_storage().defaults.workspace_id
    source.create_work_item({"title": "Review the transfer"})
    transfer = source.export_workspace(workspace)
    Path("workspace.json").write_bytes(serialize_package(transfer))
    items = source.list_work_items(workspace).items
    if items:
        print(source.render_work_item_markdown(workspace, items[0].id).markdown)

with open_work_manager("destination.db") as destination:
    destination.initialize_storage()
    plan = destination.prepare_import_plan(
        Path("workspace.json"),
        {
            "mode": "preserve_identity",
            "target_workspace_id": None,
            "conflict_policy": "reject",
            "configuration_mappings": [],
        },
    )
    if plan.executable:
        receipt = destination.execute_import(plan, idempotency_key="workspace-transfer")
        print(receipt.operation_id)

admin = InstallationAdmin(Path("source.db"))
admin.create_backup(Path("installation-backup"))
admin.validate_backup(Path("installation-backup"))
admin.restore_backup(Path("installation-backup"), Path("recovered.db"))
```

## Protect backups

Installation backups contain SQLite canonical data, revisions, idempotency receipts,
event positions, and keys used to protect cursors. Environment settings, external
credential stores, and artifact files live outside the database and are excluded. Keep
backup directories private. Recovery creates a separate database and issues a new stream
generation. Work recorded after the backup may be absent, and consumers may receive
previously processed events again. A restored installation can reactivate credentials
revoked after the backup. Review grants and revoke obsolete credentials before opening
access.

## Export reports

Document exports return Markdown and structured data. Traceability, evidence,
verification, and acceptance exports also provide CSV. CSV flattens lists with ` | ` and
prefixes potentially executable spreadsheet cells with an apostrophe. The structured
data preserves resource identities and original text. Handover and status reports use
one discovery read cut, and report limits are represented in the result.

## Consume events

The event registry lives in `DomainEventType`. Events contain their subject, actor,
operation, correlation, and applicable versions. The version-one payload carries prior
revision numbers. The outbox commits with canonical writes and history. Read operations
and imported historical activity publish no events. A successful import publishes
`portability.import_completed`.

Create a workspace subscription with `create_event_subscription`, poll with
`poll_event_subscription`, and pass the returned `acknowledgement` token to
`acknowledge_event_batch` after processing. Consumers can receive the same event more
than once, so retain `event_id` for deduplication. A poll can make progress through
filtered records and issue an acknowledgement with an empty batch. Specify an explicit
continuation policy when changing a filter, and give a reason when resetting a position.
Event retention is indefinite in this release.
