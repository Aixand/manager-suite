import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "history_operations",
        sa.Column("partial", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "event_stream",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("generation", sa.Uuid(), nullable=False),
        sa.Column("cursor_key", sa.LargeBinary(32), nullable=False),
        sa.Column("earliest_sequence", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1 AND earliest_sequence >= 0", name="ck_event_stream"),
    )
    op.execute(
        "INSERT INTO event_stream (id, generation, cursor_key, earliest_sequence) "
        "VALUES (1, lower(hex(randomblob(16))), randomblob(32), 0)"
    )
    op.create_table(
        "event_outbox",
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column(
            "activity_id", sa.Uuid(), sa.ForeignKey("activity_events.id"), unique=True
        ),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("event_schema_version", sa.Integer(), nullable=False),
        sa.Column("subject_kind", sa.Text(), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column(
            "operation_id",
            sa.Uuid(),
            sa.ForeignKey("history_operations.id"),
            nullable=False,
        ),
        sa.Column("correlation_id", sa.Text()),
        sa.Column("resource_version", sa.Integer()),
        sa.Column("definition_revision", sa.Integer()),
        sa.Column("content_revision", sa.Integer()),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_event_outbox_actor",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_event_outbox_order", "event_outbox", ["workspace_id", "sequence"]
    )
    op.create_index(
        "ix_event_outbox_type",
        "event_outbox",
        ["workspace_id", "event_type", "sequence"],
    )
    op.create_index(
        "ix_event_outbox_subject",
        "event_outbox",
        ["workspace_id", "subject_kind", "subject_id"],
    )
    op.create_index(
        "ix_event_outbox_operation", "event_outbox", ["workspace_id", "operation_id"]
    )
    op.create_index(
        "ix_event_outbox_correlation",
        "event_outbox",
        ["workspace_id", "correlation_id"],
    )
    op.create_index("ix_event_outbox_schema", "event_outbox", ["event_schema_version"])
    op.create_table(
        "event_subscriptions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("event_filter", sa.JSON(), nullable=False),
        sa.Column("visibility", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_event_subscription_creator",
        ),
        sa.CheckConstraint(
            "version > 0 AND state IN ('active', 'paused', 'retired')",
            name="ck_event_subscription_state",
        ),
    )
    op.create_index(
        "ix_event_subscriptions_scope",
        "event_subscriptions",
        ["workspace_id", "state", "id"],
    )
    op.create_table(
        "event_consumer_positions",
        sa.Column(
            "subscription_id",
            sa.Uuid(),
            sa.ForeignKey("event_subscriptions.id"),
            primary_key=True,
        ),
        sa.Column("acknowledged_sequence", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "acknowledged_sequence >= 0 AND version > 0", name="ck_event_position"
        ),
    )
    op.create_table(
        "event_subscription_history",
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column(
            "subscription_id",
            sa.Uuid(),
            sa.ForeignKey("event_subscriptions.id"),
            nullable=False,
        ),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("actors.id"), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("configuration", sa.JSON(), nullable=False),
        sa.Column("acknowledged_sequence", sa.Integer(), nullable=False),
        sa.Column("position_version", sa.Integer(), nullable=False),
    )
    op.create_index(
        "ix_event_subscription_history",
        "event_subscription_history",
        ["subscription_id", "sequence"],
    )
    op.create_table(
        "portability_import_receipts",
        sa.Column(
            "operation_id",
            sa.Uuid(),
            sa.ForeignKey("history_operations.id"),
            primary_key=True,
        ),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("package_id", sa.Uuid(), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_portability_import_package",
        "portability_import_receipts",
        ["workspace_id", "package_id"],
    )
    for table in (
        "event_outbox",
        "event_subscription_history",
        "portability_import_receipts",
    ):
        for action in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER {table}_no_{action.lower()} "
                f"BEFORE {action} ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'event history is append-only'); END"
            )


def downgrade() -> None:
    for table in (
        "portability_import_receipts",
        "event_subscription_history",
        "event_consumer_positions",
        "event_subscriptions",
        "event_outbox",
        "event_stream",
    ):
        op.drop_table(table)
    op.drop_column("history_operations", "partial")
