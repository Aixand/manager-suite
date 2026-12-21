import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "access_principals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("installation_admin", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "access_credentials",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "principal_id",
            sa.Uuid(),
            sa.ForeignKey("access_principals.id"),
            nullable=False,
        ),
        sa.Column("verifier", sa.LargeBinary(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_access_credentials_principal", "access_credentials", ["principal_id"]
    )
    op.create_table(
        "access_workspace_grants",
        sa.Column(
            "principal_id",
            sa.Uuid(),
            sa.ForeignKey("access_principals.id"),
            primary_key=True,
        ),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), primary_key=True
        ),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_access_grant_actor",
        ),
    )
    op.create_index(
        "ix_access_workspace_grants_workspace",
        "access_workspace_grants",
        ["workspace_id", "principal_id"],
    )
    op.create_table(
        "access_audit",
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column(
            "principal_id",
            sa.Uuid(),
            sa.ForeignKey("access_principals.id"),
            nullable=False,
        ),
        sa.Column("administrator", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id")),
        sa.Column("credential_id", sa.Uuid(), sa.ForeignKey("access_credentials.id")),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_access_audit_principal", "access_audit", ["principal_id", "sequence"]
    )
    op.create_table(
        "access_operation_attribution",
        sa.Column(
            "operation_id",
            sa.Uuid(),
            sa.ForeignKey("history_operations.id"),
            primary_key=True,
        ),
        sa.Column(
            "principal_id",
            sa.Uuid(),
            sa.ForeignKey("access_principals.id"),
            nullable=False,
        ),
        sa.Column("credential_id", sa.Uuid(), sa.ForeignKey("access_credentials.id")),
        sa.Column("request_id", sa.Uuid(), nullable=False),
    )
    op.create_index(
        "ix_access_operation_request", "access_operation_attribution", ["request_id"]
    )
    for table in ("access_audit", "access_operation_attribution"):
        for action in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER {table}_no_{action.lower()} "
                f"BEFORE {action} ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'access history is append-only'); END"
            )


def downgrade() -> None:
    for table in (
        "access_operation_attribution",
        "access_audit",
        "access_workspace_grants",
        "access_credentials",
        "access_principals",
    ):
        op.drop_table(table)
