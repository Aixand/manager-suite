from alembic import context, op
from sqlalchemy.orm import Session

from work_manager.persistence.history_seed import HistorySeed

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def _protect_targets() -> None:
    tables = {
        "work_item": "work_items",
        "collection": "collections",
        "membership": "memberships",
        "actor": "actors",
        "assignment": "assignments",
        "relationship": "intake_relationships",
        "status_definition": "status_definitions",
        "status_transition": "status_transitions",
        "work_blocker": "work_blockers",
        "knowledge_record": "knowledge_records",
        "acceptance_criterion": "acceptance_criteria",
        "evidence": "evidence",
    }
    workspace = "(NEW.target_kind = 'workspace' AND NEW.target_id = NEW.workspace_id)"
    matched = [workspace]
    matched.extend(
        f"(NEW.target_kind = '{kind}' AND EXISTS (SELECT 1 FROM {table} "
        "WHERE id = NEW.target_id AND workspace_id = NEW.workspace_id))"
        for kind, table in tables.items()
    )
    valid = " OR ".join(matched)
    op.execute(
        "CREATE TRIGGER history_revision_scoped_target "
        "BEFORE INSERT ON history_revisions "
        f"WHEN NOT ({valid}) "
        "BEGIN SELECT RAISE(ABORT, 'history target is outside the workspace'); END"
    )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0011 requires a live SQLite connection")
    op.execute("""
        CREATE TABLE history_operations (
            sequence INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL REFERENCES workspaces(id),
            recorded_at DATETIME NOT NULL,
            CONSTRAINT uq_history_operation_id UNIQUE (id)
        )
    """)
    op.execute("""
        CREATE TABLE history_revisions (
            sequence INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL REFERENCES workspaces(id),
            target_kind TEXT NOT NULL,
            target_id CHAR(32) NOT NULL,
            revision_kind TEXT NOT NULL,
            revision_number INTEGER NOT NULL,
            resource_version INTEGER,
            definition_revision INTEGER,
            content_revision INTEGER,
            snapshot_schema_version INTEGER NOT NULL,
            snapshot_source TEXT NOT NULL,
            snapshot JSON,
            changes JSON NOT NULL,
            recorded_at DATETIME NOT NULL,
            recorded_by CHAR(32),
            reason TEXT,
            correlation_id TEXT,
            operation_id CHAR(32) REFERENCES history_operations(id),
            restored_from_revision_id CHAR(32) REFERENCES history_revisions(id),
            backfilled BOOLEAN NOT NULL,
            CONSTRAINT uq_history_revision_id UNIQUE (id),
            CONSTRAINT uq_history_target_revision UNIQUE
                (workspace_id, target_kind, target_id, revision_kind, revision_number),
            CONSTRAINT fk_history_revision_actor FOREIGN KEY (workspace_id, recorded_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT ck_history_revision_numbers
                CHECK (revision_number > 0
                    AND (resource_version IS NULL OR resource_version > 0)
                    AND snapshot_schema_version > 0),
            CONSTRAINT ck_history_revision_kind CHECK (
                revision_kind IN ('resource_state', 'work_definition',
                                  'knowledge_content', 'domain_baseline')
            ),
            CONSTRAINT ck_history_snapshot_source CHECK (
                snapshot_source IN ('inline', 'work_baseline', 'decision_content',
                                    'accepted_decision')
            )
        )
    """)
    for name, columns in (
        ("ix_history_scope_time", "workspace_id, recorded_at, sequence"),
        (
            "ix_history_target_time",
            "workspace_id, target_kind, target_id, revision_kind, "
            "recorded_at, sequence",
        ),
        (
            "ix_history_semantic",
            "workspace_id, target_kind, target_id, definition_revision, "
            "content_revision, resource_version",
        ),
        ("ix_history_operation", "workspace_id, operation_id"),
        ("ix_history_restoration", "workspace_id, restored_from_revision_id"),
        ("ix_history_revision_actor", "workspace_id, recorded_by, recorded_at"),
        ("ix_history_revision_correlation", "workspace_id, correlation_id"),
    ):
        op.execute(f"CREATE INDEX {name} ON history_revisions ({columns})")
    for column in (
        "operation_id CHAR(32) REFERENCES history_operations(id)",
        "operation_index INTEGER",
        "recorded_at DATETIME",
        "history_details JSON",
        "restored_from_revision_id CHAR(32) REFERENCES history_revisions(id)",
        "history_correction BOOLEAN",
        "source_actor_id CHAR(32) REFERENCES actors(id)",
    ):
        op.execute(f"ALTER TABLE activity_events ADD COLUMN {column}")
    op.execute("""
        CREATE INDEX ix_activity_operation
            ON activity_events (workspace_id, operation_id, operation_index)
    """)
    _protect_targets()
    op.execute("""
        CREATE INDEX ix_activity_correlation
            ON activity_events (workspace_id, correlation_id)
    """)
    with Session(op.get_bind(), join_transaction_mode="create_savepoint") as session:
        with session.begin():
            HistorySeed(session).capture()
    for table in ("history_revisions", "history_operations"):
        for event in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER {table}_no_{event.lower()} BEFORE {event} ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'history records are append-only'); END"
            )


def downgrade() -> None:
    raise RuntimeError("Work Manager history migrations are forward only")
