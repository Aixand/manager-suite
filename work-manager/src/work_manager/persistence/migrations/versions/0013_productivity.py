import sqlalchemy as sa
from alembic import context, op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_KINDS = (
    "work_template",
    "work_instantiation",
    "recurrence",
    "recurrence_occurrence",
    "saved_view",
    "bulk_operation",
)


def _resources() -> None:
    op.create_table(
        "productivity_resources",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("key", sa.Text()),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content_revision", sa.Integer()),
        sa.Column("parent_kind", sa.Text()),
        sa.Column("parent_id", sa.Uuid()),
        sa.Column("parent_revision_kind", sa.Text()),
        sa.Column("parent_revision", sa.Integer()),
        sa.Column("scheduled_for", sa.DateTime(timezone=True)),
        sa.Column("correlation_id", sa.Text()),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint(
            "workspace_id", "kind", "id", name="uq_productivity_target"
        ),
        sa.UniqueConstraint("workspace_id", "kind", "key", name="uq_productivity_key"),
        sa.UniqueConstraint(
            "workspace_id",
            "kind",
            "parent_id",
            "scheduled_for",
            name="uq_recurrence_occurrence",
        ),
        sa.CheckConstraint(
            "version > 0 AND (content_revision IS NULL OR content_revision > 0)",
            name="ck_productivity_versions",
        ),
        sa.CheckConstraint(
            "(parent_kind IS NULL) = (parent_id IS NULL)", name="ck_productivity_parent"
        ),
        sa.CheckConstraint(
            "(parent_revision IS NULL AND parent_revision_kind IS NULL) OR "
            "(parent_revision IS NOT NULL AND parent_revision_kind IS NOT NULL "
            "AND parent_revision_kind = 'domain_baseline' AND parent_kind IS NOT NULL "
            "AND parent_kind = 'work_template' AND parent_id IS NOT NULL)",
            name="ck_productivity_revision_ref",
        ),
        sa.CheckConstraint(
            "kind != 'recurrence' OR parent_revision IS NOT NULL",
            name="ck_recurrence_template_pin",
        ),
        sa.CheckConstraint(f"kind IN {_KINDS}", name="ck_productivity_kind"),
        sa.CheckConstraint(
            "(kind = 'recurrence_occurrence' AND parent_kind = 'recurrence' "
            "AND parent_id IS NOT NULL AND scheduled_for IS NOT NULL) OR "
            "(kind != 'recurrence_occurrence' AND scheduled_for IS NULL)",
            name="ck_productivity_occurrence",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_productivity_actor",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "parent_kind", "parent_id"],
            [
                "productivity_resources.workspace_id",
                "productivity_resources.kind",
                "productivity_resources.id",
            ],
            name="fk_productivity_parent",
        ),
        sa.ForeignKeyConstraint(
            [
                "workspace_id",
                "parent_kind",
                "parent_id",
                "parent_revision_kind",
                "parent_revision",
            ],
            [
                "history_revisions.workspace_id",
                "history_revisions.target_kind",
                "history_revisions.target_id",
                "history_revisions.revision_kind",
                "history_revisions.revision_number",
            ],
            name="fk_productivity_template_revision",
        ),
    )
    for name, columns in (
        ("state", ["workspace_id", "kind", "state", "updated_at", "id"]),
        ("parent", ["workspace_id", "parent_kind", "parent_id", "kind", "updated_at"]),
        ("schedule", ["workspace_id", "kind", "scheduled_for"]),
        (
            "template_pin",
            ["workspace_id", "parent_kind", "parent_id", "parent_revision"],
        ),
        ("actor", ["workspace_id", "kind", "created_by"]),
        ("correlation", ["workspace_id", "correlation_id"]),
    ):
        op.create_index(f"ix_productivity_{name}", "productivity_resources", columns)


def _extend_activity() -> None:
    previous = (
        "work_item",
        "collection",
        "membership",
        "status_definition",
        "status_transition",
        "relationship",
        "work_blocker",
        "actor",
        "assignment",
        "knowledge_record",
        "acceptance_criterion",
        "work_result",
        "evidence",
        "criterion_assessment",
        "outcome_assessment",
        "outcome_acceptance",
        "label",
        "label_link",
    )
    branches = ["WHEN 'workspace' THEN target_id = workspace_id"]
    counts = ["(target_productivity_id IS NOT NULL)"]
    for kind in previous:
        column = f"target_{kind}_id"
        branches.append(
            f"WHEN '{kind}' THEN {column} IS NOT NULL AND target_id = {column}"
        )
        counts.append(f"({column} IS NOT NULL)")
    for kind in _KINDS:
        branches.append(
            f"WHEN '{kind}' THEN target_productivity_id IS NOT NULL "
            "AND target_id = target_productivity_id"
        )
    check = (
        f"(CASE target_kind {' '.join(branches)} ELSE 0 END) AND "
        f"({' + '.join(counts)}) = "
        "CASE WHEN target_kind = 'workspace' THEN 0 ELSE 1 END"
    )
    with op.batch_alter_table("activity_events", recreate="always") as batch:
        batch.add_column(sa.Column("target_productivity_id", sa.Uuid()))
        batch.create_foreign_key(
            "fk_activity_productivity",
            "productivity_resources",
            ["workspace_id", "target_kind", "target_productivity_id"],
            ["workspace_id", "kind", "id"],
        )
        batch.drop_constraint("ck_activity_target", type_="check")
        batch.create_check_constraint("ck_activity_target", check)
    for event in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER activity_no_{event.lower()} BEFORE {event} "
            "ON activity_events "
            "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0013 requires a live SQLite connection")
    _resources()
    _extend_activity()
    _extend_history_target()
    for event in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER productivity_receipts_no_{event.lower()} "
            f"BEFORE {event} ON productivity_resources "
            "WHEN OLD.kind IN "
            "('recurrence_occurrence', 'work_instantiation', 'bulk_operation') "
            "BEGIN SELECT RAISE(ABORT, 'productivity receipts are immutable'); END"
        )
    # Batch table recreation removes the previous activity generation triggers.
    for table in ("activity_events", "productivity_resources"):
        for event in ("INSERT", "UPDATE", "DELETE"):
            row = "OLD" if event == "DELETE" else "NEW"
            op.execute(
                f"CREATE TRIGGER discovery_generation_{table}_{event.lower()} "
                f"AFTER {event} ON {table} BEGIN "
                "INSERT INTO discovery_generations (workspace_id, generation) "
                f"VALUES ({row}.workspace_id, 1) ON CONFLICT (workspace_id) "
                "DO UPDATE SET generation = generation + 1; END"
            )


def _extend_history_target() -> None:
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
    targets = ["(NEW.target_kind = 'workspace' AND NEW.target_id = NEW.workspace_id)"]
    targets.extend(
        f"(NEW.target_kind = '{kind}' AND EXISTS (SELECT 1 FROM {table} "
        "WHERE id = NEW.target_id AND workspace_id = NEW.workspace_id))"
        for kind, table in tables.items()
    )
    targets.append(
        "(EXISTS (SELECT 1 FROM productivity_resources WHERE "
        "workspace_id = NEW.workspace_id AND kind = NEW.target_kind "
        "AND id = NEW.target_id))"
    )
    valid = " OR ".join(targets)
    op.execute("DROP TRIGGER history_revision_scoped_target")
    op.execute(
        "CREATE TRIGGER history_revision_scoped_target "
        "BEFORE INSERT ON history_revisions "
        f"WHEN NOT ({valid}) "
        "BEGIN SELECT RAISE(ABORT, 'history target is outside the workspace'); END"
    )


def downgrade() -> None:
    raise RuntimeError("Work Manager productivity migrations are forward only")
