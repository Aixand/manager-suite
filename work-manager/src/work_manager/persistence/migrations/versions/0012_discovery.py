import secrets

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.exc import OperationalError

from work_manager.persistence.search_schema import (
    INDEX_COLUMNS,
    PROJECTIONS,
    TEXT_COLUMNS,
    projection_select,
)

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def _create_tables() -> None:
    op.create_table(
        "labels",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("color", sa.Text()),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workspace_id", "id", name="uq_label_scope"),
        sa.UniqueConstraint("workspace_id", "key", name="uq_label_workspace_key"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_label_actor",
        ),
        sa.CheckConstraint(
            "version > 0 AND length(trim(name)) > 0", name="ck_label_values"
        ),
    )
    op.create_index(
        "ix_label_scope_archive",
        "labels",
        ["workspace_id", "archived_at", "name", "id"],
    )
    op.create_table(
        "label_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("label_id", sa.Uuid(), nullable=False),
        sa.Column("target_kind", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("target_work_item_id", sa.Uuid()),
        sa.Column("target_knowledge_id", sa.Uuid()),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detached_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workspace_id", "id", name="uq_label_link_scope"),
        sa.UniqueConstraint(
            "workspace_id",
            "label_id",
            "target_kind",
            "target_id",
            name="uq_label_link_pair",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "label_id"],
            ["labels.workspace_id", "labels.id"],
            name="fk_link_label",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_label_work_item",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_knowledge_id"],
            ["knowledge_records.workspace_id", "knowledge_records.id"],
            name="fk_label_knowledge",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_label_link_actor",
        ),
        sa.CheckConstraint(
            "(target_kind = 'work_item' AND target_work_item_id IS NOT NULL "
            "AND target_work_item_id = target_id AND target_knowledge_id IS NULL) OR "
            "(target_kind = 'knowledge_record' AND target_knowledge_id IS NOT NULL "
            "AND target_knowledge_id = target_id AND target_work_item_id IS NULL)",
            name="ck_label_target",
        ),
        sa.CheckConstraint("version > 0", name="ck_label_link_version"),
    )
    op.create_index(
        "ix_label_link_target",
        "label_links",
        ["workspace_id", "target_kind", "target_id", "detached_at"],
    )
    op.create_index(
        "ix_label_link_label",
        "label_links",
        ["workspace_id", "label_id", "detached_at", "target_id"],
    )
    op.create_table(
        "discovery_generations",
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), primary_key=True
        ),
        sa.Column("generation", sa.Integer(), nullable=False),
    )
    configuration = op.create_table(
        "discovery_configuration",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cursor_key", sa.LargeBinary(), nullable=False),
    )
    op.get_bind().execute(
        configuration.insert().values(id=1, cursor_key=secrets.token_bytes(32))
    )


def _extend_activity() -> None:
    prior = (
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
    )
    additional = {"label": "labels", "label_link": "label_links"}
    branches = ["WHEN 'workspace' THEN target_id = workspace_id"]
    counts: list[str] = []
    for kind in (*prior, *additional):
        column = f"target_{kind}_id"
        branches.append(
            f"WHEN '{kind}' THEN {column} IS NOT NULL AND target_id = {column}"
        )
        counts.append(f"({column} IS NOT NULL)")
    check = (
        f"(CASE target_kind {' '.join(branches)} ELSE 0 END) AND "
        f"({' + '.join(counts)}) = "
        "CASE WHEN target_kind = 'workspace' THEN 0 ELSE 1 END"
    )
    with op.batch_alter_table("activity_events", recreate="always") as batch:
        for kind, table in additional.items():
            column = f"target_{kind}_id"
            batch.add_column(sa.Column(column, sa.Uuid()))
            batch.create_foreign_key(
                f"fk_activity_{kind}",
                table,
                ["workspace_id", column],
                ["workspace_id", "id"],
            )
        batch.drop_constraint("ck_activity_target", type_="check")
        batch.create_check_constraint("ck_activity_target", check)
    for event in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER activity_no_{event.lower()} BEFORE {event} "
            "ON activity_events "
            "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
        )


def _search() -> None:
    try:
        op.execute(
            "CREATE VIRTUAL TABLE discovery_fts USING fts5 ("
            "workspace UNINDEXED, family UNINDEXED, identity UNINDEXED, "
            "resource_version UNINDEXED, "
            f"{', '.join(TEXT_COLUMNS)}, tokenize='unicode61 remove_diacritics 2')"
        )
    except OperationalError as exc:
        raise RuntimeError("Discovery requires an SQLite build with FTS5") from exc
    projection = " UNION ALL ".join(
        projection_select(definition) for definition in PROJECTIONS
    )
    op.execute(f"CREATE VIEW discovery_search_source AS {projection}")
    op.execute(
        f"INSERT INTO discovery_fts ({INDEX_COLUMNS}) "
        f"SELECT {INDEX_COLUMNS} FROM discovery_search_source"
    )
    for definition in PROJECTIONS:
        for event in ("INSERT", "UPDATE", "DELETE"):
            body: list[str] = []
            if event != "INSERT":
                body.append(
                    "DELETE FROM discovery_fts "
                    "WHERE workspace = OLD.workspace_id "
                    f"AND family = '{definition.family}' "
                    "AND identity = OLD.id;"
                )
            if event != "DELETE":
                body.append(
                    f"INSERT INTO discovery_fts ({INDEX_COLUMNS}) "
                    f"SELECT {INDEX_COLUMNS} FROM ({projection_select(definition)}) "
                    "WHERE workspace = NEW.workspace_id AND identity = NEW.id;"
                )
            op.execute(
                f"CREATE TRIGGER discovery_search_{definition.family}_{event.lower()} "
                f"AFTER {event} ON {definition.table} BEGIN {' '.join(body)} END"
            )


def _generations() -> None:
    tables = (
        "workspaces",
        "workspace_defaults",
        "workspace_lifecycle",
        "work_types",
        "work_items",
        "status_definitions",
        "status_transitions",
        "collections",
        "memberships",
        "actors",
        "actor_external_identities",
        "assignments",
        "intake_relationships",
        "work_blockers",
        "knowledge_records",
        "decision_revisions",
        "acceptance_criteria",
        "work_definition_baselines",
        "baseline_criteria",
        "work_results",
        "evidence",
        "evidence_associations",
        "evidence_criteria",
        "outcome_evaluations",
        "evaluation_evidence",
        "evaluation_criteria",
        "outcome_acceptances",
        "history_revisions",
        "activity_events",
        "labels",
        "label_links",
    )
    for table in tables:
        for event in ("INSERT", "UPDATE", "DELETE"):
            if event == "DELETE" and table == "workspaces":
                continue
            record = "OLD" if event == "DELETE" else "NEW"
            scope = "id" if table == "workspaces" else "workspace_id"
            op.execute(
                f"CREATE TRIGGER discovery_generation_{table}_{event.lower()} "
                f"AFTER {event} ON {table} BEGIN "
                "INSERT INTO discovery_generations (workspace_id, generation) "
                f"VALUES ({record}.{scope}, 1) ON CONFLICT (workspace_id) "
                "DO UPDATE SET generation = generation + 1; END"
            )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0012 requires a live SQLite connection")
    _create_tables()
    _extend_activity()
    _search()
    _generations()


def downgrade() -> None:
    raise RuntimeError("Work Manager discovery migrations are forward only")
