"""Add stable actor keys, external identities, and assignment periods."""

import sqlalchemy as sa
from alembic import context, op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def _extend_actors() -> None:
    connection = op.get_bind()
    invalid = (
        connection.exec_driver_sql(
            """SELECT id FROM actors
        WHERE kind NOT IN ('human', 'agent', 'system', 'group')
        UNION
        SELECT actor.id FROM workspace_defaults AS defaults
        JOIN actors AS actor ON actor.id = defaults.system_actor_id
        WHERE actor.kind <> 'system' OR NOT actor.active
        ORDER BY id"""
        )
        .scalars()
        .all()
    )
    if invalid:
        raise RuntimeError(
            "Repair invalid actor classifications or defaults before retrying: "
            f"{invalid!r}"
        )
    for key in ("key", "description"):
        op.add_column(
            "actors", sa.Column(key, sa.Text(), nullable=False, server_default="")
        )
    op.execute("""UPDATE actors SET key = CASE WHEN EXISTS (
        SELECT 1 FROM workspace_defaults WHERE workspace_id = actors.workspace_id
            AND system_actor_id = actors.id
        ) THEN 'system' ELSE 'actor-' || id END""")
    op.create_index(
        "uq_actors_workspace_key", "actors", ["workspace_id", "key"], unique=True
    )
    op.create_index("ix_actors_scope_kind", "actors", ["workspace_id", "kind"])
    op.create_index("ix_actors_scope_active", "actors", ["workspace_id", "active"])
    op.execute("""CREATE TRIGGER actor_identity_insert BEFORE INSERT ON actors
        WHEN length(trim(NEW.key)) = 0 OR length(trim(NEW.name)) = 0
            OR NEW.kind NOT IN ('human', 'agent', 'system', 'group')
        BEGIN SELECT RAISE(ABORT, 'invalid actor identity'); END""")
    op.execute("""CREATE TRIGGER actor_identity_update BEFORE UPDATE OF
        id, workspace_id, key, kind ON actors
        WHEN OLD.id <> NEW.id OR OLD.workspace_id <> NEW.workspace_id
            OR OLD.key <> NEW.key OR OLD.kind <> NEW.kind
        BEGIN SELECT RAISE(ABORT, 'immutable actor identity'); END""")
    op.execute("""CREATE TRIGGER default_actor_retirement
        BEFORE UPDATE OF active ON actors
        WHEN NOT NEW.active AND EXISTS (
            SELECT 1 FROM workspace_defaults
            WHERE workspace_id = OLD.workspace_id AND system_actor_id = OLD.id
        )
        BEGIN SELECT RAISE(ABORT, 'required system actor is inactive'); END""")
    for tag, action in (("insert", "INSERT"), ("update", "UPDATE OF system_actor_id")):
        op.execute(f"""CREATE TRIGGER default_actor_{tag}
            BEFORE {action} ON workspace_defaults
            WHEN NOT EXISTS (
                SELECT 1 FROM actors WHERE workspace_id = NEW.workspace_id
                    AND id = NEW.system_actor_id AND kind = 'system' AND active = 1
            )
            BEGIN SELECT RAISE(ABORT, 'default actor must be an active system actor');
            END
        """)

    op.create_table(
        "actor_external_identities",
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.Column("namespace", sa.Text(), primary_key=True),
        sa.Column("external_id", sa.Text(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_external_identity_actor",
        ),
        sa.CheckConstraint(
            "length(trim(namespace)) > 0 AND length(trim(external_id)) > 0",
            name="ck_external_identity_values",
        ),
    )
    op.create_index(
        "ix_external_identities_actor",
        "actor_external_identities",
        ["workspace_id", "actor_id"],
    )


def _add_assignments() -> None:
    op.create_table(
        "assignments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("work_item_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("ended_by", sa.Uuid()),
        sa.Column("end_reason", sa.Text()),
        sa.Column("delegated_from_assignment_id", sa.Uuid()),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workspace_id", "id", name="uq_assignments_workspace_id"),
        sa.UniqueConstraint(
            "workspace_id", "work_item_id", "id", name="uq_assignments_work_id"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_assignment_work_item",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_assignment_actor",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_assignment_creator",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "ended_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_assignment_ender",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "work_item_id", "delegated_from_assignment_id"],
            ["assignments.workspace_id", "assignments.work_item_id", "assignments.id"],
            name="fk_assignment_delegation",
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'assignee', 'contributor', 'reviewer', "
            "'approver', 'watcher')",
            name="ck_assignment_role",
        ),
        sa.CheckConstraint(
            "(ended_at IS NULL AND ended_by IS NULL AND end_reason IS NULL) OR "
            "(ended_at IS NOT NULL AND ended_by IS NOT NULL)",
            name="ck_assignment_ending",
        ),
        sa.CheckConstraint(
            "delegated_from_assignment_id IS NULL OR "
            "(delegated_from_assignment_id <> id "
            "AND role IN ('assignee', 'contributor'))",
            name="ck_assignment_delegation",
        ),
        sa.CheckConstraint("version >= 1", name="ck_assignment_version"),
    )
    for name, fields in (
        ("work", ("work_item_id", "ended_at", "role")),
        ("actor", ("actor_id", "ended_at", "role")),
        ("role", ("role", "ended_at")),
        ("end", ("ended_at",)),
        ("delegation", ("delegated_from_assignment_id",)),
    ):
        op.create_index(
            f"ix_assignments_{name}", "assignments", ["workspace_id", *fields]
        )
    op.create_index(
        "uq_assignments_active_role",
        "assignments",
        ["workspace_id", "work_item_id", "actor_id", "role"],
        unique=True,
        sqlite_where=sa.text("ended_at IS NULL"),
    )
    op.create_index(
        "uq_assignments_active_owner",
        "assignments",
        ["workspace_id", "work_item_id"],
        unique=True,
        sqlite_where=sa.text("role = 'owner' AND ended_at IS NULL"),
    )
    op.execute("""CREATE TRIGGER assignment_active_actor BEFORE INSERT ON assignments
        WHEN NEW.ended_at IS NULL AND NOT EXISTS (
            SELECT 1 FROM actors WHERE workspace_id = NEW.workspace_id
                AND id = NEW.actor_id AND active = 1
        )
        BEGIN SELECT RAISE(ABORT, 'assignment actor is unavailable'); END""")
    op.execute("""CREATE TRIGGER assignment_identity BEFORE UPDATE OF
        id, workspace_id, work_item_id, actor_id, role, created_at, created_by,
        delegated_from_assignment_id ON assignments
        WHEN OLD.id <> NEW.id OR OLD.workspace_id <> NEW.workspace_id
            OR OLD.work_item_id <> NEW.work_item_id OR OLD.actor_id <> NEW.actor_id
            OR OLD.role <> NEW.role OR OLD.created_at <> NEW.created_at
            OR OLD.created_by <> NEW.created_by
            OR OLD.delegated_from_assignment_id IS NOT NEW.delegated_from_assignment_id
        BEGIN SELECT RAISE(ABORT, 'immutable assignment identity'); END""")
    op.execute("""CREATE TRIGGER assignment_history BEFORE UPDATE ON assignments
        WHEN OLD.ended_at IS NOT NULL
        BEGIN SELECT RAISE(ABORT, 'ended assignment history'); END""")


def _extend_activity() -> None:
    kinds = (
        "work_item",
        "collection",
        "membership",
        "status_definition",
        "status_transition",
        "relationship",
        "work_blocker",
        "actor",
        "assignment",
    )
    branches = ["WHEN 'workspace' THEN target_id = workspace_id"]
    counts: list[str] = []
    for kind in kinds:
        name = f"target_{kind}_id"
        branches.append(f"WHEN '{kind}' THEN {name} IS NOT NULL AND target_id = {name}")
        counts.append(f"({name} IS NOT NULL)")
    constraint = (
        f"(CASE target_kind {' '.join(branches)} ELSE 0 END) AND "
        f"({' + '.join(counts)}) = "
        "CASE WHEN target_kind = 'workspace' THEN 0 ELSE 1 END"
    )
    with op.batch_alter_table("activity_events", recreate="always") as batch:
        for kind, table, name in (
            ("actor", "actors", "fk_activity_target_actor"),
            ("assignment", "assignments", "fk_activity_assignment"),
        ):
            column = f"target_{kind}_id"
            batch.add_column(sa.Column(column, sa.Uuid()))
            batch.create_foreign_key(
                name,
                table,
                ["workspace_id", column],
                ["workspace_id", "id"],
            )
        batch.drop_constraint("ck_activity_target", type_="check")
        batch.create_check_constraint("ck_activity_target", constraint)
        batch.create_index(
            "ix_activity_scope_actor", ["workspace_id", "actor_id", "occurred_at", "id"]
        )
    for event in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER activity_no_{event.lower()} BEFORE {event} "
            "ON activity_events "
            "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0008 requires a live SQLite connection")
    _extend_actors()
    _add_assignments()
    _extend_activity()


def downgrade() -> None:
    raise RuntimeError(
        "Revision 0008 is forward-only to preserve actor and assignment data"
    )
