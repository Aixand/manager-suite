"""Consolidate relationships and persist explicit work blockers."""

from collections import defaultdict, deque

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.engine import Connection

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def _check_legacy_links(connection: Connection) -> None:
    foreign_key_errors = connection.exec_driver_sql(
        "PRAGMA foreign_key_check('intake_relationships')"
    ).all()
    if foreign_key_errors:
        identifiers = {
            connection.exec_driver_sql(
                "SELECT id FROM intake_relationships WHERE rowid = ?",
                (rowid,),
            ).scalar_one()
            for _, rowid, _, _ in foreign_key_errors
        }
        raise RuntimeError(
            f"Repair invalid intake relationship references before retrying. "
            f"Affected relationship IDs: {sorted(identifiers)!r}"
        )

    invalid_rows = (
        connection.exec_driver_sql(
            """SELECT id FROM intake_relationships
        WHERE source_id = target_id OR kind NOT IN ('duplicates', 'supersedes')
        ORDER BY id"""
        )
        .scalars()
        .all()
    )
    if invalid_rows:
        raise RuntimeError(
            f"Repair invalid legacy relationship kinds or self-links before retrying. "
            f"Affected relationship IDs: {invalid_rows!r}"
        )

    groups: defaultdict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    for workspace, kind, source, target, identifier in connection.exec_driver_sql(
        """SELECT workspace_id, kind, source_id, target_id, id
        FROM intake_relationships WHERE deleted_at IS NULL
        ORDER BY workspace_id, kind, id"""
    ):
        groups[workspace, kind].append((source, target, identifier))

    for (workspace, kind), edges in groups.items():
        cardinality: defaultdict[str, list[str]] = defaultdict(list)
        for source, target, identifier in edges:
            cardinality[source if kind == "duplicates" else target].append(identifier)
        conflicts = sorted(
            link for links in cardinality.values() if len(links) > 1 for link in links
        )
        if conflicts:
            raise RuntimeError(
                f"Repair conflicting {kind} relationships in workspace {workspace} "
                f"before retrying migration. Affected relationship IDs: {conflicts!r}"
            )
        incoming: dict[str, int] = {}
        outgoing: defaultdict[str, list[str]] = defaultdict(list)
        for source, target, _ in edges:
            outgoing[source].append(target)
            incoming.setdefault(source, 0)
            incoming[target] = incoming.get(target, 0) + 1
        ready = deque(node for node, count in incoming.items() if count == 0)
        while ready:
            for target in outgoing[ready.popleft()]:
                incoming[target] -= 1
                if incoming[target] == 0:
                    ready.append(target)
        remaining = [identifier for source, _, identifier in edges if incoming[source]]
        if remaining:
            raise RuntimeError(
                f"Repair cyclic {kind} relationships in workspace {workspace} "
                f"before retrying migration. Affected relationship IDs: {remaining!r}"
            )


def _extend_relationships() -> None:
    with op.batch_alter_table("intake_relationships", recreate="always") as batch:
        batch.add_column(
            sa.Column("description", sa.Text(), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("metadata", sa.JSON(), nullable=False, server_default="{}")
        )
        batch.drop_constraint("ck_intake_relationship_kind", type_="check")
        batch.create_check_constraint(
            "ck_intake_relationship_kind",
            "kind IN ('relates_to', 'depends_on', 'duplicates', 'supersedes', "
            "'contributes_to')",
        )
        batch.create_check_constraint(
            "ck_relationship_symmetric_order",
            "kind <> 'relates_to' OR source_id < target_id",
        )
        batch.create_unique_constraint(
            "uq_relationship_workspace_id", ["workspace_id", "id"]
        )
    op.create_index(
        "uq_active_relationship_pair",
        "intake_relationships",
        ["workspace_id", "kind", "source_id", "target_id"],
        unique=True,
        sqlite_where=sa.text("deleted_at IS NULL"),
    )


def _create_work_blockers() -> None:
    op.create_table(
        "work_blockers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("work_item_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("references", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("resolved_by", sa.Uuid()),
        sa.Column("resolution_reason", sa.Text()),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workspace_id", "id", name="uq_work_blocker_workspace_id"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_work_blocker_item",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_work_blocker_creator",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "resolved_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_work_blocker_resolver",
        ),
        sa.CheckConstraint("version >= 1", name="ck_work_blocker_version"),
        sa.CheckConstraint("length(trim(title)) > 0", name="ck_work_blocker_title"),
        sa.CheckConstraint(
            "(resolved_at IS NULL AND resolved_by IS NULL "
            "AND resolution_reason IS NULL) "
            "OR (resolved_at IS NOT NULL AND resolved_by IS NOT NULL)",
            name="ck_work_blocker_resolution",
        ),
    )
    op.create_index(
        "ix_work_blockers_scope_item",
        "work_blockers",
        ["workspace_id", "work_item_id", "resolved_at"],
    )


def _extend_activity() -> None:
    kinds = (
        "work_item",
        "collection",
        "membership",
        "status_definition",
        "status_transition",
        "relationship",
        "work_blocker",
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
        for kind, table in (
            ("relationship", "intake_relationships"),
            ("work_blocker", "work_blockers"),
        ):
            column = f"target_{kind}_id"
            batch.add_column(sa.Column(column, sa.Uuid()))
            batch.create_foreign_key(
                f"fk_activity_{kind}",
                table,
                ["workspace_id", column],
                ["workspace_id", "id"],
            )
        batch.drop_constraint("ck_activity_target", type_="check")
        batch.create_check_constraint("ck_activity_target", constraint)
    for event in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER activity_no_{event.lower()} BEFORE {event} "
            "ON activity_events "
            "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0006 requires a live SQLite connection")
    _check_legacy_links(op.get_bind())
    _extend_relationships()
    _create_work_blockers()
    _extend_activity()


def downgrade() -> None:
    raise RuntimeError(
        "Revision 0006 is forward-only to preserve relationships and blockers"
    )
