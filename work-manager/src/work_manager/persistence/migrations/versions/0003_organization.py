"""Persist organization, preserve activity, and backfill structural order."""

import uuid
from collections.abc import Callable
from uuid import UUID

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.engine import Connection

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_generate_id: Callable[[], UUID] = getattr(uuid, "uuid7", uuid.uuid4)


def _create_tables() -> None:
    op.create_table(
        "collections",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("parent_collection_id", sa.Uuid(), nullable=True),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('list', 'portfolio', 'iteration', 'release', 'category')",
            name="ck_collections_kind",
        ),
        sa.CheckConstraint(
            "parent_collection_id IS NULL OR parent_collection_id <> id",
            name="ck_collections_no_self_parent",
        ),
        sa.CheckConstraint(
            "start_at IS NULL OR end_at IS NULL OR start_at <= end_at",
            name="ck_collections_time_window",
        ),
        sa.CheckConstraint("version >= 1", name="ck_collections_version"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_collections_creator",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "parent_collection_id"],
            ["collections.workspace_id", "collections.id"],
            name="fk_collections_parent",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_collections_workspace_id"),
    )
    op.create_index(
        "ix_collections_parent_name",
        "collections",
        ["workspace_id", "parent_collection_id", "name", "id"],
        unique=False,
    )
    op.create_index(
        "ix_collections_scope_created",
        "collections",
        ["workspace_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_collections_scope_kind",
        "collections",
        ["workspace_id", "kind"],
        unique=False,
    )
    op.create_table(
        "memberships",
        sa.Column("collection_id", sa.Uuid(), nullable=False),
        sa.Column("work_item_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_memberships_version"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "collection_id"],
            ["collections.workspace_id", "collections.id"],
            name="fk_memberships_collection",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_memberships_creator",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_memberships_work_item",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workspace_id", "collection_id", "work_item_id", name="uq_memberships_pair"
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_memberships_workspace_id"),
    )
    op.create_index(
        "ix_memberships_collection_position",
        "memberships",
        ["workspace_id", "collection_id", "position", "id"],
        unique=False,
    )
    op.create_index(
        "ix_memberships_work_item",
        "memberships",
        ["workspace_id", "work_item_id", "collection_id"],
        unique=False,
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
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("correlation_id", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(target_kind = 'workspace' AND target_id = workspace_id "
            "AND target_work_item_id IS NULL AND target_collection_id IS NULL "
            "AND target_membership_id IS NULL) OR "
            "(target_kind = 'work_item' AND target_work_item_id IS NOT NULL "
            "AND target_id = target_work_item_id AND target_collection_id IS NULL "
            "AND target_membership_id IS NULL) OR "
            "(target_kind = 'collection' AND target_collection_id IS NOT NULL "
            "AND target_id = target_collection_id AND target_work_item_id IS NULL "
            "AND target_membership_id IS NULL) OR "
            "(target_kind = 'membership' AND target_membership_id IS NOT NULL "
            "AND target_id = target_membership_id AND target_work_item_id IS NULL "
            "AND target_collection_id IS NULL)",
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


_BUILT_INS = (
    "task",
    "project",
    "epic",
    "feature",
    "bug",
    "improvement",
    "investigation",
    "maintenance",
    "deliverable",
    "milestone",
    "unclassified",
)


def _provision_types(connection: Connection) -> None:
    for workspace_id in connection.exec_driver_sql(
        "SELECT id FROM workspaces"
    ).scalars():
        connection.exec_driver_sql(
            "INSERT INTO work_types (id, workspace_id, key, name, active) "
            "VALUES (?, ?, ?, ?, 1) ON CONFLICT (workspace_id, key) DO NOTHING",
            [
                (_generate_id().hex, workspace_id, key, key.title())
                for key in _BUILT_INS
            ],
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0003 requires a live SQLite connection")
    op.add_column(
        "work_items",
        sa.Column("position", sa.Text(), nullable=False, server_default="5"),
    )
    op.execute("""WITH ranked AS MATERIALIZED (
        SELECT id, rtrim(printf('%020d', row_number() OVER (
            PARTITION BY workspace_id, parent_id ORDER BY created_at, id
        )), '0') AS rank FROM work_items
    ) UPDATE work_items SET position = (
        SELECT rank FROM ranked WHERE id = work_items.id
    )""")
    op.create_index(
        "ix_work_items_parent_position",
        "work_items",
        ["workspace_id", "parent_id", "position", "id"],
    )
    op.rename_table("activity_events", "_core_activity")
    op.drop_index("ix_activity_scope_time", table_name="_core_activity")
    op.drop_index("ix_activity_scope_target", table_name="_core_activity")
    _create_tables()
    op.execute("""INSERT INTO activity_events (id, workspace_id, target_kind, target_id,
       target_work_item_id, event_type, actor_id, occurred_at, changes, reason,
       correlation_id)
       SELECT id, workspace_id, target_kind, target_id, target_work_item_id, event_type,
       actor_id, occurred_at, changes, reason, correlation_id FROM _core_activity""")
    op.drop_table("_core_activity")
    op.execute(
        "CREATE TRIGGER activity_no_update BEFORE UPDATE ON activity_events "
        "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER activity_no_delete BEFORE DELETE ON activity_events "
        "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
    )
    _provision_types(op.get_bind())


def downgrade() -> None:
    raise RuntimeError("Revision 0003 is forward-only to preserve organization data")
