"""Persist lightweight intake data and scoped relationship histories."""

from json import loads

import sqlalchemy as sa
from alembic import context, op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _create_relationships() -> None:
    op.create_table(
        "intake_relationships",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('duplicates', 'supersedes')", name="ck_intake_relationship_kind"
        ),
        sa.CheckConstraint(
            "source_id <> target_id", name="ck_intake_relationship_no_self"
        ),
        sa.CheckConstraint("version >= 1", name="ck_intake_relationship_version"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_intake_relationship_creator",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "source_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_intake_relationship_source",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_intake_relationship_target",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_intake_relationship_source",
        "intake_relationships",
        ["workspace_id", "kind", "source_id", "deleted_at"],
        unique=False,
    )
    op.create_index(
        "ix_intake_relationship_target",
        "intake_relationships",
        ["workspace_id", "kind", "target_id", "deleted_at"],
        unique=False,
    )
    op.create_index(
        "uq_intake_active_duplicate",
        "intake_relationships",
        ["workspace_id", "source_id"],
        unique=True,
        sqlite_where=sa.text("kind = 'duplicates' AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_intake_active_successor",
        "intake_relationships",
        ["workspace_id", "target_id"],
        unique=True,
        sqlite_where=sa.text("kind = 'supersedes' AND deleted_at IS NULL"),
    )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0004 requires a live SQLite connection")
    op.add_column(
        "work_items",
        sa.Column("origin", sa.Text(), nullable=False, server_default="manual"),
    )
    op.add_column(
        "work_items",
        sa.Column("work_references", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column("work_items", sa.Column("deferred_at", sa.DateTime(timezone=True)))
    op.execute(
        "ALTER TABLE work_items ADD COLUMN deferred_by CHAR(32) REFERENCES actors(id)"
    )
    op.add_column("work_items", sa.Column("deferral_reason", sa.Text()))
    op.add_column(
        "work_items", sa.Column("deferral_review_at", sa.DateTime(timezone=True))
    )
    op.add_column("creation_keys", sa.Column("resource_ids", sa.JSON()))
    connection = op.get_bind()
    histories = connection.exec_driver_sql("SELECT id, provenance FROM work_items")
    for item_id, raw in histories:
        origin = loads(raw).get("origin", "manual")
        connection.exec_driver_sql(
            "UPDATE work_items SET origin = ? WHERE id = ?", (origin, item_id)
        )
    for name, column in (
        ("disposition", "disposition"),
        ("maturity", "maturity"),
        ("origin", "origin"),
        ("source_item", "source_work_item_id"),
        ("source_actor", "source_actor_id"),
        ("review", "deferral_review_at"),
    ):
        op.create_index(
            f"ix_work_items_scope_{name}", "work_items", ["workspace_id", column]
        )
    for event in (
        "INSERT",
        "UPDATE OF deferred_by, deferred_at, disposition, workspace_id",
    ):
        name = "insert" if event == "INSERT" else "update"
        op.execute(f"""CREATE TRIGGER work_deferral_{name} BEFORE {event} ON work_items
            WHEN (NEW.deferred_by IS NULL) <> (NEW.deferred_at IS NULL)
            OR (NEW.deferred_by IS NOT NULL AND (
                NEW.disposition <> 'deferred' OR NOT EXISTS (
                    SELECT 1 FROM actors WHERE id = NEW.deferred_by
                    AND workspace_id = NEW.workspace_id
                )
            ))
            BEGIN SELECT RAISE(ABORT, 'invalid deferral'); END""")
    _create_relationships()


def downgrade() -> None:
    raise RuntimeError("Revision 0004 is forward-only to preserve intake data")
