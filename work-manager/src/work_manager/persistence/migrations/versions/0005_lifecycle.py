"""Normalize lifecycle categories and add configurable status management."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.engine import Connection

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_generate_id: Callable[[], UUID] = getattr(uuid, "uuid7", uuid.uuid4)


def _create_tables() -> None:
    op.create_table(
        "status_transitions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("from_status_id", sa.Uuid(), nullable=False),
        sa.Column("to_status_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("reason_required", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "from_status_id <> to_status_id", name="ck_status_transition_no_self"
        ),
        sa.CheckConstraint(
            "version >= 1 AND (removed_at IS NULL OR NOT active)",
            name="ck_status_transition_state",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "from_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_status_transition_source",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "to_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_status_transition_destination",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workspace_id", "id", name="uq_status_transitions_workspace_id"
        ),
    )
    op.create_index(
        "ix_status_transition_scope_destination",
        "status_transitions",
        ["workspace_id", "to_status_id"],
        unique=False,
    )
    op.create_index(
        "ix_status_transition_scope_source",
        "status_transitions",
        ["workspace_id", "from_status_id"],
        unique=False,
    )
    op.create_index(
        "uq_active_status_transition",
        "status_transitions",
        ["workspace_id", "from_status_id", "to_status_id"],
        unique=True,
        sqlite_where=sa.text("active = 1 AND removed_at IS NULL"),
    )
    op.create_table(
        "workspace_lifecycle",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("start_status_id", sa.Uuid(), nullable=False),
        sa.Column("pause_status_id", sa.Uuid(), nullable=False),
        sa.Column("resume_status_id", sa.Uuid(), nullable=False),
        sa.Column("completion_status_id", sa.Uuid(), nullable=False),
        sa.Column("cancellation_status_id", sa.Uuid(), nullable=False),
        sa.Column("reopen_status_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "mode IN ('flexible', 'restricted')", name="ck_workspace_transition_mode"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "cancellation_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_lifecycle_cancellation",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "completion_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_lifecycle_completion",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "pause_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_lifecycle_pause",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "reopen_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_lifecycle_reopen",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "resume_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_lifecycle_resume",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "start_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_lifecycle_start",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspace_defaults.workspace_id"],
        ),
        sa.PrimaryKeyConstraint("workspace_id"),
    )
    op.create_table(
        "activity_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("target_kind", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("target_work_item_id", sa.Uuid(), nullable=True),
        sa.Column("target_collection_id", sa.Uuid(), nullable=True),
        sa.Column("target_membership_id", sa.Uuid(), nullable=True),
        sa.Column("target_status_definition_id", sa.Uuid(), nullable=True),
        sa.Column("target_status_transition_id", sa.Uuid(), nullable=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("correlation_id", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(CASE target_kind "
            "WHEN 'workspace' THEN target_id = workspace_id "
            "WHEN 'work_item' THEN target_work_item_id IS NOT NULL "
            "AND target_id = target_work_item_id "
            "WHEN 'collection' THEN target_collection_id IS NOT NULL "
            "AND target_id = target_collection_id "
            "WHEN 'membership' THEN target_membership_id IS NOT NULL "
            "AND target_id = target_membership_id "
            "WHEN 'status_definition' THEN target_status_definition_id IS NOT NULL "
            "AND target_id = target_status_definition_id "
            "WHEN 'status_transition' THEN target_status_transition_id IS NOT NULL "
            "AND target_id = target_status_transition_id ELSE 0 END) AND "
            "((target_work_item_id IS NOT NULL) + (target_collection_id IS NOT NULL) + "
            "(target_membership_id IS NOT NULL) + "
            "(target_status_definition_id IS NOT NULL) + "
            "(target_status_transition_id IS NOT NULL)) = "
            "CASE WHEN target_kind = 'workspace' THEN 0 ELSE 1 END",
            name="ck_activity_target",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_activity_actor",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_collection_id"],
            ["collections.workspace_id", "collections.id"],
            name="fk_activity_collection",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_membership_id"],
            ["memberships.workspace_id", "memberships.id"],
            name="fk_activity_membership",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_status_definition_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_activity_status_definition",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_status_transition_id"],
            ["status_transitions.workspace_id", "status_transitions.id"],
            name="fk_activity_status_transition",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_activity_item",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_activity_scope_target",
        "activity_events",
        ["workspace_id", "target_kind", "target_id"],
        unique=False,
    )
    op.create_index(
        "ix_activity_scope_time",
        "activity_events",
        ["workspace_id", "occurred_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_activity_target_history",
        "activity_events",
        ["workspace_id", "target_kind", "target_id", "occurred_at", "id"],
        unique=False,
    )


_BUILTINS = (
    ("pending", "To Do", "pending", 10),
    ("in_progress", "In Progress", "active", 20),
    ("paused", "Paused", "active", 30),
    ("completed", "Done", "completed", 50),
    ("cancelled", "Cancelled", "cancelled", 60),
)


def _provision(connection: Connection) -> None:
    now = datetime.now(UTC).replace(tzinfo=None).isoformat(" ")
    workspaces = connection.exec_driver_sql(
        "SELECT workspace_id, status_id FROM workspace_defaults"
    ).all()
    for workspace, initial in workspaces:
        rows = connection.exec_driver_sql(
            "SELECT id, key, category, active FROM status_definitions "
            "WHERE workspace_id = ?",
            (workspace,),
        )
        existing = {row.key: (row.id, row.category, row.active) for row in rows}
        mappings: dict[str, str] = {}
        for name, label, category, position in _BUILTINS:
            stored = existing.get(name)
            if stored is not None and stored[1] == category and stored[2]:
                mappings[name] = stored[0]
                continue
            key = name
            if key in existing:
                key = f"default_{name}"
                suffix = 2
                while key in existing:
                    key = f"default_{name}_{suffix}"
                    suffix += 1
            identifier = _generate_id().hex
            connection.exec_driver_sql(
                """INSERT INTO status_definitions
                (id, workspace_id, key, name, category, active, position, created_at,
                updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)""",
                (identifier, workspace, key, label, category, position, now, now),
            )
            existing[key] = (identifier, category, 1)
            mappings[name] = identifier
        if not any(
            row[0] == initial and row[1] == "pending" and row[2]
            for row in existing.values()
        ):
            connection.exec_driver_sql(
                "UPDATE workspace_defaults SET status_id = ? WHERE workspace_id = ?",
                (mappings["pending"], workspace),
            )
        connection.exec_driver_sql(
            """INSERT INTO workspace_lifecycle (
            workspace_id, mode, start_status_id, pause_status_id, resume_status_id,
            completion_status_id, cancellation_status_id, reopen_status_id
        ) VALUES (?, 'flexible', ?, ?, ?, ?, ?, ?)""",
            (
                workspace,
                mappings["in_progress"],
                mappings["paused"],
                mappings["in_progress"],
                mappings["completed"],
                mappings["cancelled"],
                mappings["pending"],
            ),
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0005 requires a live SQLite connection")
    for column in (
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("color", sa.Text()),
        sa.Column("metadata", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("status_definitions", column)
    op.execute(
        "UPDATE status_definitions SET category = 'active' "
        "WHERE category IN ('paused', 'review')"
    )
    op.execute("""UPDATE status_definitions SET position = CASE key
        WHEN 'pending' THEN 10 WHEN 'active' THEN 20 WHEN 'in_progress' THEN 20
        WHEN 'paused' THEN 30 WHEN 'review' THEN 40 WHEN 'completed' THEN 50
        WHEN 'cancelled' THEN 60 ELSE 0 END""")
    op.create_index(
        "ix_status_definitions_scope_category",
        "status_definitions",
        ["workspace_id", "category"],
    )
    for column in ("started_at", "status_changed_at", "completed_at", "cancelled_at"):
        op.add_column("work_items", sa.Column(column, sa.DateTime(timezone=True)))
        op.create_index(
            f"ix_work_items_scope_{column.removesuffix('_at')}",
            "work_items",
            ["workspace_id", column],
        )
    op.rename_table("activity_events", "_previous_activity")
    op.drop_index("ix_activity_scope_time", table_name="_previous_activity")
    op.drop_index("ix_activity_scope_target", table_name="_previous_activity")
    _create_tables()
    op.execute("""INSERT INTO activity_events (id, workspace_id, target_kind, target_id,
        target_work_item_id, target_collection_id, target_membership_id, event_type,
        actor_id, occurred_at, changes, reason, correlation_id)
        SELECT id, workspace_id, target_kind, target_id, target_work_item_id,
        target_collection_id, target_membership_id, event_type, actor_id, occurred_at,
        changes, reason, correlation_id FROM _previous_activity""")
    op.drop_table("_previous_activity")
    for event in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER activity_no_{event.lower()} BEFORE {event} "
            "ON activity_events "
            "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
        )
    _provision(op.get_bind())
    op.execute("""CREATE TRIGGER lifecycle_status_category
        BEFORE INSERT ON status_definitions
        WHEN NEW.category NOT IN ('pending', 'active', 'completed', 'cancelled')
        BEGIN SELECT RAISE(ABORT, 'invalid lifecycle category'); END""")
    op.execute("""CREATE TRIGGER lifecycle_status_identity
        BEFORE UPDATE OF category, key, workspace_id ON status_definitions
        WHEN OLD.category <> NEW.category OR OLD.key <> NEW.key
            OR OLD.workspace_id <> NEW.workspace_id
        BEGIN SELECT RAISE(ABORT, 'immutable status identity'); END""")
    for name, event in (
        ("insert", "INSERT"),
        ("update", "UPDATE OF completed_at, cancelled_at"),
    ):
        op.execute(f"""CREATE TRIGGER lifecycle_terminal_times_{name}
            BEFORE {event} ON work_items
            WHEN NEW.completed_at IS NOT NULL AND NEW.cancelled_at IS NOT NULL
            BEGIN SELECT RAISE(ABORT, 'conflicting terminal timestamps'); END""")


def downgrade() -> None:
    raise RuntimeError("Revision 0005 is forward-only to preserve lifecycle data")
