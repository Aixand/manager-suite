"""Introduce scoped core resources and preserve prototype data."""

import uuid
from collections.abc import Callable
from uuid import UUID

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.engine import Connection

_generate_id: Callable[[], UUID] = getattr(uuid, "uuid7", uuid.uuid4)

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _create_tables() -> None:
    op.create_table(
        "creation_keys",
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("caller", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("operation", "scope", "caller", "key"),
    )
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_workspaces_version"),
        sa.ForeignKeyConstraint(
            ["id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_workspaces_creator",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_workspaces_created", "workspaces", ["created_at", "id"], unique=False
    )
    op.create_table(
        "actors",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("external_ref", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_actors_version"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_actors_workspace_id"),
    )
    op.create_table(
        "status_definitions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_status_workspace_id"),
        sa.UniqueConstraint("workspace_id", "key", name="uq_status_workspace_key"),
    )
    op.create_table(
        "work_types",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_work_types_workspace_id"),
        sa.UniqueConstraint("workspace_id", "key", name="uq_work_types_workspace_key"),
    )
    op.create_table(
        "work_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("type_id", sa.Uuid(), nullable=False),
        sa.Column("status_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("intent", sa.Text(), nullable=True),
        sa.Column("expected_outcome", sa.Text(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("definition_revision", sa.Integer(), nullable=False),
        sa.Column("maturity", sa.Text(), nullable=False),
        sa.Column("disposition", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.Column("source_work_item_id", sa.Uuid(), nullable=True),
        sa.Column("source_actor_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "version >= 1 AND definition_revision >= 1", name="ck_work_items_versions"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_work_items_creator",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "parent_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_work_items_parent",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "source_actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_work_items_source_actor",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "source_work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_work_items_source_item",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_work_items_status",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "type_id"],
            ["work_types.workspace_id", "work_types.id"],
            name="fk_work_items_type",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_work_items_workspace_id_id"),
    )
    op.create_index(
        "ix_work_items_scope_created",
        "work_items",
        ["workspace_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_work_items_scope_status",
        "work_items",
        ["workspace_id", "status_id"],
        unique=False,
    )
    op.create_index(
        "ix_work_items_scope_title",
        "work_items",
        ["workspace_id", "title", "id"],
        unique=False,
    )
    op.create_index(
        "ix_work_items_scope_type",
        "work_items",
        ["workspace_id", "type_id"],
        unique=False,
    )
    op.create_index(
        "ix_work_items_scope_updated",
        "work_items",
        ["workspace_id", "updated_at", "id"],
        unique=False,
    )
    op.create_table(
        "workspace_defaults",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("system_actor_id", sa.Uuid(), nullable=False),
        sa.Column("work_type_id", sa.Uuid(), nullable=False),
        sa.Column("status_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_defaults_status",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "system_actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_defaults_actor",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "work_type_id"],
            ["work_types.workspace_id", "work_types.id"],
            name="fk_defaults_type",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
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
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("correlation_id", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(target_kind = 'workspace' AND target_id = workspace_id "
            "AND target_work_item_id IS NULL) OR "
            "(target_kind = 'work_item' AND target_work_item_id IS NOT NULL "
            "AND target_id = target_work_item_id)",
            name="ck_activity_target",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_activity_actor",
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
    op.create_table(
        "installation",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("default_workspace_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_installation_singleton"),
        sa.ForeignKeyConstraint(
            ["default_workspace_id"],
            ["workspace_defaults.workspace_id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "knowledge_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("work_item_id", sa.Uuid(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "NOTE",
                "DECISION",
                "FINDING",
                "DOCUMENT",
                name="knowledge_kind",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_knowledge_records_work_item",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_knowledge_records_item_created",
        "knowledge_records",
        ["workspace_id", "work_item_id", "created_at", "id"],
        unique=False,
    )


_TYPE_KEYS = (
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
_STATUS_KEYS = ("pending", "active", "paused", "review", "completed", "cancelled")
_PROTOTYPE_STATUSES = {
    "OPEN": "pending",
    "IN_PROGRESS": "active",
    "COMPLETED": "completed",
    "CANCELLED": "cancelled",
}


def _copy_workspace(connection: Connection, workspace_id: str, timestamp: str) -> None:
    actor = _generate_id().hex
    connection.exec_driver_sql(
        """INSERT INTO workspaces (
            id, name, description, created_at, updated_at, created_by, version, metadata
        ) SELECT id, name, '', created_at, created_at, ?, 1, '{}'
        FROM _prototype_workspaces WHERE id = ?""",
        (actor, workspace_id),
    )
    connection.exec_driver_sql(
        """INSERT INTO actors (
            id, workspace_id, name, kind, active, version,
            created_at, updated_at, metadata
        ) VALUES (?, ?, 'System', 'system', 1, 1, ?, ?, '{}')""",
        (actor, workspace_id, timestamp, timestamp),
    )
    type_ids = {key: _generate_id().hex for key in _TYPE_KEYS}
    status_ids = {key: _generate_id().hex for key in _STATUS_KEYS}
    connection.exec_driver_sql(
        "INSERT INTO work_types (id, workspace_id, key, name, active) "
        "VALUES (?, ?, ?, ?, 1)",
        [
            (identifier, workspace_id, key, key.title())
            for key, identifier in type_ids.items()
        ],
    )
    connection.exec_driver_sql(
        "INSERT INTO status_definitions "
        "(id, workspace_id, key, name, category, active) VALUES (?, ?, ?, ?, ?, 1)",
        [
            (identifier, workspace_id, key, key.title(), key)
            for key, identifier in status_ids.items()
        ],
    )
    connection.exec_driver_sql(
        "INSERT INTO workspace_defaults "
        "(workspace_id, system_actor_id, work_type_id, status_id) VALUES (?, ?, ?, ?)",
        (workspace_id, actor, type_ids["task"], status_ids["pending"]),
    )
    items = connection.exec_driver_sql(
        "SELECT id, kind, status FROM _prototype_work_items WHERE workspace_id = ?",
        (workspace_id,),
    ).mappings()
    for item in items:
        connection.exec_driver_sql(
            """INSERT INTO work_items (
                id, workspace_id, title, type_id, status_id, created_by,
                created_at, updated_at, description, intent, expected_outcome,
                version, definition_revision, maturity, disposition,
                metadata, provenance
            ) SELECT id, workspace_id, title, ?, ?, ?, created_at, created_at,
                coalesce(description, ''), intent, expected_outcome, 1, 1, 'captured',
                'inbox', '{}', '{"origin":"imported"}'
                FROM _prototype_work_items WHERE id = ?""",
            (
                type_ids[item["kind"].lower()],
                status_ids[_PROTOTYPE_STATUSES[item["status"]]],
                actor,
                item["id"],
            ),
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0002 requires a live SQLite connection")
    op.rename_table("knowledge_records", "_prototype_knowledge_records")
    op.rename_table("work_items", "_prototype_work_items")
    op.rename_table("workspaces", "_prototype_workspaces")
    op.drop_index(
        "ix_knowledge_records_item_created", table_name="_prototype_knowledge_records"
    )
    _create_tables()
    op.execute(
        "CREATE TRIGGER activity_no_update BEFORE UPDATE ON activity_events "
        "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER activity_no_delete BEFORE DELETE ON activity_events "
        "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
    )
    connection = op.get_bind()
    workspaces = connection.exec_driver_sql(
        "SELECT id, created_at FROM _prototype_workspaces"
    ).mappings()
    for workspace in workspaces:
        _copy_workspace(connection, workspace["id"], workspace["created_at"])
    connection.exec_driver_sql(
        """INSERT INTO knowledge_records (
            id, workspace_id, work_item_id, kind, title, body, created_at
        ) SELECT id, workspace_id, work_item_id, kind, title, body, created_at
        FROM _prototype_knowledge_records"""
    )
    op.drop_table("_prototype_knowledge_records")
    op.drop_table("_prototype_work_items")
    op.drop_table("_prototype_workspaces")


def downgrade() -> None:
    raise RuntimeError("Revision 0002 is forward-only to preserve milestone data")
