"""Persist optional work planning and progress reports."""

import sqlalchemy as sa
from alembic import context, op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0007 requires a live SQLite connection")
    table = "work_items"
    op.add_column(
        table, sa.Column("priority", sa.Text(), nullable=False, server_default="none")
    )
    for name in (
        "planned_start_at",
        "planned_end_at",
        "due_at",
        "progress_reported_at",
    ):
        op.add_column(table, sa.Column(name, sa.DateTime(timezone=True)))
    for name in ("estimated_minutes", "actual_minutes", "progress_percent"):
        op.add_column(table, sa.Column(name, sa.Integer()))
    op.add_column(table, sa.Column("progress_note", sa.Text()))
    # SQLite can add an inline nullable reference without rebuilding work_items,
    # which is already referenced by activity, hierarchy, and relationship tables.
    op.execute(
        "ALTER TABLE work_items ADD COLUMN progress_reported_by "
        "CHAR(32) REFERENCES actors(id)"
    )
    for key in ("priority", "due", "planned_start", "planned_end"):
        column = key if key == "priority" else f"{key}_at"
        op.create_index(f"ix_work_items_scope_{key}", table, ["workspace_id", column])

    for name, action in (
        ("insert", "INSERT"),
        (
            "update",
            """UPDATE OF priority, planned_start_at, planned_end_at, due_at,
            estimated_minutes, actual_minutes, progress_percent, progress_reported_at,
            progress_reported_by, progress_note, workspace_id""",
        ),
    ):
        op.execute(f"""CREATE TRIGGER work_planning_{name} BEFORE {action} ON work_items
        WHEN NEW.priority NOT IN ('none', 'low', 'normal', 'high', 'critical')
            OR NEW.planned_end_at < NEW.planned_start_at
            OR (NEW.estimated_minutes IS NOT NULL
                AND (typeof(NEW.estimated_minutes) <> 'integer'
                    OR NEW.estimated_minutes < 0))
            OR (NEW.actual_minutes IS NOT NULL
                AND (typeof(NEW.actual_minutes) <> 'integer' OR NEW.actual_minutes < 0))
            OR (NEW.progress_percent IS NULL
                AND (NEW.progress_reported_at IS NOT NULL
                    OR NEW.progress_reported_by IS NOT NULL
                    OR NEW.progress_note IS NOT NULL))
            OR (NEW.progress_percent IS NOT NULL
                AND (typeof(NEW.progress_percent) <> 'integer'
                    OR NEW.progress_percent NOT BETWEEN 0 AND 100
                    OR NEW.progress_reported_at IS NULL
                    OR NOT EXISTS (SELECT 1 FROM actors
                        WHERE id = NEW.progress_reported_by
                        AND workspace_id = NEW.workspace_id)))
        BEGIN SELECT RAISE(ABORT, 'invalid planning or progress data'); END""")


def downgrade() -> None:
    raise RuntimeError("Revision 0007 is forward-only to preserve planning data")
