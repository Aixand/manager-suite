"""Add versioned definitions and immutable outcome evaluation history."""

import re

import sqlalchemy as sa
from alembic import context, op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _create_table(ddl: str) -> None:
    # SQLite reflection expects a UNIQUE column list on one line.
    op.execute(
        re.sub(r"UNIQUE\s*\([^)]+\)", lambda match: " ".join(match[0].split()), ddl)
    )


def _create_outcome_tables() -> None:
    _create_table("""
        CREATE TABLE acceptance_criteria (
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            required BOOLEAN NOT NULL,
            position TEXT NOT NULL,
            metadata JSON NOT NULL,
            created_by CHAR(32) NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            removed_at DATETIME,
            version INTEGER NOT NULL,
            criterion_revision INTEGER NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_criterion_work FOREIGN KEY(workspace_id, work_item_id)
                REFERENCES work_items (workspace_id, id),
            CONSTRAINT fk_criterion_creator FOREIGN KEY(workspace_id, created_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT uq_criterion_scope UNIQUE (workspace_id, work_item_id, id),
            CONSTRAINT uq_criterion_activity_scope UNIQUE (workspace_id, id),
            CONSTRAINT ck_criterion_versions CHECK (version >= criterion_revision AND
                criterion_revision >= 1),
            CONSTRAINT ck_criterion_title CHECK (length(trim(title)) > 0)
        )
    """)
    op.execute("""
        CREATE INDEX ix_criterion_work_order ON acceptance_criteria (workspace_id,
            work_item_id, removed_at, position, id)
    """)
    _create_table("""
        CREATE TABLE work_definition_baselines (
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            intent TEXT,
            expected_outcome TEXT,
            type_id CHAR(32) NOT NULL,
            reference_data JSON NOT NULL,
            captured_at DATETIME NOT NULL,
            captured_by CHAR(32),
            criteria_count INTEGER NOT NULL,
            PRIMARY KEY (workspace_id, work_item_id, definition_revision),
            CONSTRAINT fk_definition_work FOREIGN KEY(workspace_id, work_item_id)
                REFERENCES work_items (workspace_id, id),
            CONSTRAINT fk_definition_capture_actor FOREIGN KEY(workspace_id,
                captured_by) REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_definition_type FOREIGN KEY(workspace_id, type_id)
                REFERENCES work_types (workspace_id, id),
            CONSTRAINT ck_baseline_revision CHECK (definition_revision >= 1 AND
                criteria_count >= 0)
        )
    """)
    _create_table("""
        CREATE TABLE baseline_criteria (
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            criterion_id CHAR(32) NOT NULL,
            criterion_revision INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            required BOOLEAN NOT NULL,
            PRIMARY KEY (workspace_id, work_item_id, definition_revision,
                criterion_id),
            CONSTRAINT fk_baseline_criteria_baseline FOREIGN KEY(workspace_id,
                work_item_id, definition_revision) REFERENCES
                work_definition_baselines (workspace_id, work_item_id,
                definition_revision),
            CONSTRAINT fk_baseline_criterion_identity FOREIGN KEY(workspace_id,
                work_item_id, criterion_id) REFERENCES acceptance_criteria
                (workspace_id, work_item_id, id),
            CONSTRAINT uq_baseline_criterion_revision UNIQUE (workspace_id,
                work_item_id, definition_revision, criterion_id, criterion_revision),
            CONSTRAINT ck_baseline_criterion_revision CHECK (criterion_revision >= 1)
        )
    """)
    _create_table("""
        CREATE TABLE work_results (
            summary TEXT NOT NULL,
            details TEXT NOT NULL,
            limitations JSON NOT NULL,
            reference_data JSON NOT NULL,
            reported_by CHAR(32) NOT NULL,
            reported_at DATETIME NOT NULL,
            sequence INTEGER NOT NULL,
            supersedes_id CHAR(32),
            supersession_reason TEXT,
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_result_baseline FOREIGN KEY(workspace_id, work_item_id,
                definition_revision) REFERENCES work_definition_baselines
                (workspace_id, work_item_id, definition_revision),
            CONSTRAINT fk_result_actor FOREIGN KEY(workspace_id, reported_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_result_supersedes FOREIGN KEY(workspace_id, supersedes_id)
                REFERENCES work_results (workspace_id, id),
            CONSTRAINT uq_result_scope UNIQUE (workspace_id, id),
            CONSTRAINT uq_result_definition UNIQUE (workspace_id, work_item_id,
                definition_revision, id),
            CONSTRAINT uq_result_sequence UNIQUE (workspace_id, work_item_id,
                sequence),
            CONSTRAINT uq_result_replacement UNIQUE (workspace_id, supersedes_id),
            CONSTRAINT ck_result_content CHECK (sequence >= 1 AND
                length(trim(summary)) > 0),
            CONSTRAINT ck_result_replacement CHECK ((supersedes_id IS NULL AND
                supersession_reason IS NULL) OR (supersedes_id IS NOT NULL AND
                supersedes_id <> id AND coalesce(length(trim(supersession_reason)),
                0)>0))
        )
    """)
    op.execute("""
        CREATE INDEX ix_result_baseline ON work_results (workspace_id, work_item_id,
            definition_revision, sequence)
    """)
    _create_table("""
        CREATE TABLE evidence (
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            content TEXT NOT NULL,
            claim TEXT,
            reference_data JSON NOT NULL,
            supporting_evidence_ids JSON NOT NULL,
            supporting_result_ids JSON NOT NULL,
            source_actor_id CHAR(32),
            work_result_id CHAR(32),
            replaces_evidence_id CHAR(32),
            metadata JSON NOT NULL,
            recorded_by CHAR(32) NOT NULL,
            recorded_at DATETIME NOT NULL,
            observed_at DATETIME,
            status TEXT NOT NULL,
            state_changed_at DATETIME,
            state_changed_by CHAR(32),
            state_reason TEXT,
            version INTEGER NOT NULL,
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_evidence_baseline FOREIGN KEY(workspace_id, work_item_id,
                definition_revision) REFERENCES work_definition_baselines
                (workspace_id, work_item_id, definition_revision),
            CONSTRAINT fk_evidence_recorder FOREIGN KEY(workspace_id, recorded_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_evidence_source_actor FOREIGN KEY(workspace_id,
                source_actor_id) REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_evidence_state_actor FOREIGN KEY(workspace_id,
                state_changed_by) REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_evidence_replacement FOREIGN KEY(workspace_id,
                replaces_evidence_id) REFERENCES evidence (workspace_id, id),
            CONSTRAINT fk_evidence_work_result FOREIGN KEY(workspace_id, work_item_id,
                definition_revision, work_result_id) REFERENCES work_results
                (workspace_id, work_item_id, definition_revision, id),
            CONSTRAINT uq_evidence_scope UNIQUE (workspace_id, id),
            CONSTRAINT uq_evidence_work UNIQUE (workspace_id, work_item_id, id),
            CONSTRAINT ck_evidence_kind CHECK (kind IN
                ('test_result','inspection','review','measurement','artifact','demonstration','observation','external_report','attestation','other')),
            CONSTRAINT ck_evidence_claim CHECK (claim IN
                ('supporting','contradictory','inconclusive')),
            CONSTRAINT ck_evidence_state CHECK ((status = 'active' AND
                state_changed_at IS NULL AND state_changed_by IS NULL AND state_reason
                IS NULL) OR (status IN ('withdrawn','invalidated') AND
                state_changed_at IS NOT NULL AND state_changed_by IS NOT NULL AND
                coalesce(length(trim(state_reason)),0)>0)),
            CONSTRAINT ck_evidence_content CHECK (length(trim(title)) > 0 AND version
                >= 1 AND (length(trim(summary)) > 0 OR length(trim(content)) > 0 OR
                json_array_length(reference_data) > 0))
        )
    """)
    op.execute("""
        CREATE INDEX ix_evidence_actor ON evidence (workspace_id, recorded_by)
    """)
    op.execute("""
        CREATE INDEX ix_evidence_definition ON evidence (workspace_id, work_item_id,
            definition_revision, recorded_at, id)
    """)
    op.execute("""
        CREATE INDEX ix_evidence_kind ON evidence (workspace_id, kind)
    """)
    op.execute("""
        CREATE INDEX ix_evidence_observation ON evidence (workspace_id, observed_at,
            id)
    """)
    op.execute("""
        CREATE INDEX ix_evidence_state ON evidence (workspace_id, status)
    """)
    _create_table("""
        CREATE TABLE evidence_associations (
            evidence_id CHAR(32) NOT NULL,
            work_result_id CHAR(32),
            associated_by CHAR(32) NOT NULL,
            associated_at DATETIME NOT NULL,
            criteria_count INTEGER NOT NULL,
            reason TEXT,
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_evidence_association_baseline FOREIGN KEY(workspace_id,
                work_item_id, definition_revision) REFERENCES
                work_definition_baselines (workspace_id, work_item_id,
                definition_revision),
            CONSTRAINT fk_association_evidence FOREIGN KEY(workspace_id, work_item_id,
                evidence_id) REFERENCES evidence (workspace_id, work_item_id, id),
            CONSTRAINT fk_evidence_association_actor FOREIGN KEY(workspace_id,
                associated_by) REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_association_result FOREIGN KEY(workspace_id, work_item_id,
                definition_revision, work_result_id) REFERENCES work_results
                (workspace_id, work_item_id, definition_revision, id),
            CONSTRAINT uq_evidence_association UNIQUE (workspace_id, work_item_id,
                definition_revision, evidence_id),
            CONSTRAINT uq_association_definition UNIQUE (workspace_id, work_item_id,
                definition_revision, id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_evidence_association_record ON evidence_associations
            (workspace_id, evidence_id)
    """)
    op.execute("""
        CREATE INDEX ix_evidence_association_target ON evidence_associations
            (workspace_id, work_item_id, definition_revision, associated_at, id)
    """)
    _create_table("""
        CREATE TABLE evidence_criteria (
            association_id CHAR(32) NOT NULL,
            criterion_id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            PRIMARY KEY (association_id, criterion_id),
            CONSTRAINT fk_evidence_criterion_association FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, association_id) REFERENCES
                evidence_associations (workspace_id, work_item_id,
                definition_revision, id),
            CONSTRAINT fk_evidence_baseline_criterion FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, criterion_id) REFERENCES
                baseline_criteria (workspace_id, work_item_id, definition_revision,
                criterion_id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_evidence_criterion ON evidence_criteria (workspace_id,
            criterion_id, association_id)
    """)
    _create_table("""
        CREATE TABLE outcome_evaluations (
            kind TEXT NOT NULL,
            result TEXT NOT NULL,
            rationale TEXT NOT NULL,
            summary TEXT NOT NULL,
            criterion_id CHAR(32),
            criterion_revision INTEGER,
            work_result_id CHAR(32),
            previous_assessment_id CHAR(32),
            assessed_at DATETIME NOT NULL,
            assessed_by CHAR(32) NOT NULL,
            sequence INTEGER NOT NULL,
            evidence_count INTEGER NOT NULL,
            criteria_count INTEGER NOT NULL,
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_evaluation_baseline FOREIGN KEY(workspace_id, work_item_id,
                definition_revision) REFERENCES work_definition_baselines
                (workspace_id, work_item_id, definition_revision),
            CONSTRAINT fk_evaluation_actor FOREIGN KEY(workspace_id, assessed_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_evaluation_work_result FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, work_result_id) REFERENCES
                work_results (workspace_id, work_item_id, definition_revision, id),
            CONSTRAINT fk_evaluation_previous FOREIGN KEY(workspace_id, work_item_id,
                definition_revision, previous_assessment_id) REFERENCES
                outcome_evaluations (workspace_id, work_item_id, definition_revision,
                id),
            CONSTRAINT fk_evaluation_exact_criterion FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, criterion_id, criterion_revision)
                REFERENCES baseline_criteria (workspace_id, work_item_id,
                definition_revision, criterion_id, criterion_revision),
            CONSTRAINT uq_evaluation_scope UNIQUE (workspace_id, id),
            CONSTRAINT uq_evaluation_definition UNIQUE (workspace_id, work_item_id,
                definition_revision, id),
            CONSTRAINT uq_evaluation_next UNIQUE (workspace_id,
                previous_assessment_id),
            CONSTRAINT ck_evaluation_content CHECK (sequence >= 1 AND
                length(trim(rationale)) > 0),
            CONSTRAINT ck_evaluation_type CHECK ((kind = 'criterion' AND criterion_id
                IS NOT NULL AND criterion_revision IS NOT NULL AND work_result_id IS
                NULL AND result IN
                ('satisfied','unsatisfied','inconclusive','not_applicable')) OR (kind
                = 'outcome' AND criterion_id IS NULL AND criterion_revision IS NULL
                AND result IN
                ('achieved','partially_achieved','not_achieved','inconclusive')))
        )
    """)
    op.execute("""
        CREATE INDEX ix_evaluation_work_time ON outcome_evaluations (workspace_id,
            work_item_id, assessed_at, id)
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_criterion_evaluation_sequence ON outcome_evaluations
            (workspace_id, work_item_id, definition_revision, criterion_id, sequence)
            WHERE kind = 'criterion'
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_outcome_evaluation_sequence ON outcome_evaluations
            (workspace_id, work_item_id, definition_revision, sequence) WHERE kind =
            'outcome'
    """)
    _create_table("""
        CREATE TABLE evaluation_evidence (
            assessment_id CHAR(32) NOT NULL,
            association_id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            PRIMARY KEY (assessment_id, association_id),
            CONSTRAINT fk_assessment_evidence_owner FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, assessment_id) REFERENCES
                outcome_evaluations (workspace_id, work_item_id, definition_revision,
                id),
            CONSTRAINT fk_assessment_evidence_assertion FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, association_id) REFERENCES
                evidence_associations (workspace_id, work_item_id,
                definition_revision, id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_assessment_evidence_reference ON evaluation_evidence
            (workspace_id, association_id, assessment_id)
    """)
    _create_table("""
        CREATE TABLE evaluation_criteria (
            assessment_id CHAR(32) NOT NULL,
            criterion_assessment_id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            PRIMARY KEY (assessment_id, criterion_assessment_id),
            CONSTRAINT fk_assessment_criteria_owner FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, assessment_id) REFERENCES
                outcome_evaluations (workspace_id, work_item_id, definition_revision,
                id),
            CONSTRAINT fk_assessment_criteria_reference FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, criterion_assessment_id) REFERENCES
                outcome_evaluations (workspace_id, work_item_id, definition_revision,
                id),
            CONSTRAINT ck_evaluation_no_self CHECK (assessment_id <>
                criterion_assessment_id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_assessment_in_aggregate ON evaluation_criteria (workspace_id,
            criterion_assessment_id, assessment_id)
    """)
    _create_table("""
        CREATE TABLE outcome_acceptances (
            decision TEXT NOT NULL,
            reason TEXT,
            outcome_assessment_id CHAR(32),
            work_result_id CHAR(32),
            previous_acceptance_id CHAR(32),
            decided_by CHAR(32) NOT NULL,
            decided_at DATETIME NOT NULL,
            sequence INTEGER NOT NULL,
            exception JSON,
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            work_item_id CHAR(32) NOT NULL,
            definition_revision INTEGER NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_acceptance_baseline FOREIGN KEY(workspace_id, work_item_id,
                definition_revision) REFERENCES work_definition_baselines
                (workspace_id, work_item_id, definition_revision),
            CONSTRAINT fk_acceptance_actor FOREIGN KEY(workspace_id, decided_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_acceptance_assessment FOREIGN KEY(workspace_id,
                work_item_id, definition_revision, outcome_assessment_id) REFERENCES
                outcome_evaluations (workspace_id, work_item_id, definition_revision,
                id),
            CONSTRAINT fk_acceptance_result FOREIGN KEY(workspace_id, work_item_id,
                definition_revision, work_result_id) REFERENCES work_results
                (workspace_id, work_item_id, definition_revision, id),
            CONSTRAINT fk_acceptance_previous FOREIGN KEY(workspace_id,
                previous_acceptance_id) REFERENCES outcome_acceptances (workspace_id,
                id),
            CONSTRAINT uq_acceptance_scope UNIQUE (workspace_id, id),
            CONSTRAINT uq_acceptance_sequence UNIQUE (workspace_id, work_item_id,
                sequence),
            CONSTRAINT uq_acceptance_next UNIQUE (workspace_id,
                previous_acceptance_id),
            CONSTRAINT ck_acceptance_decision CHECK (decision IN
                ('accepted','rejected','withdrawn') AND sequence >= 1 AND ((decision =
                'accepted' AND exception IS NULL AND outcome_assessment_id IS NOT
                NULL) OR ((decision <> 'accepted' OR exception IS NOT NULL) AND
                coalesce(length(trim(reason)),0) > 0)))
        )
    """)
    op.execute("""
        CREATE INDEX ix_acceptance_definition ON outcome_acceptances (workspace_id,
            work_item_id, definition_revision, sequence)
    """)
    op.execute("""
        CREATE INDEX ix_acceptance_time ON outcome_acceptances (workspace_id,
            decided_at, id)
    """)


def _capture_existing_definitions() -> None:
    op.execute("""
        INSERT INTO work_definition_baselines (
            workspace_id, work_item_id, definition_revision, title, description,
            intent, expected_outcome, type_id, reference_data,
            captured_at, criteria_count
        )
        SELECT workspace_id, id, definition_revision, title, description, intent,
            expected_outcome, type_id, work_references, CURRENT_TIMESTAMP, 0
        FROM work_items
    """)


def _extend_activity() -> None:
    original = (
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
    )
    extra = {
        "acceptance_criterion": "acceptance_criteria",
        "work_result": "work_results",
        "evidence": "evidence",
        "criterion_assessment": "outcome_evaluations",
        "outcome_assessment": "outcome_evaluations",
        "outcome_acceptance": "outcome_acceptances",
    }
    branches = ["WHEN 'workspace' THEN target_id = workspace_id"]
    counts: list[str] = []
    for kind in (*original, *extra):
        column = f"target_{kind}_id"
        branches.append(
            f"WHEN '{kind}' THEN {column} IS NOT NULL AND target_id = {column}"
        )
        counts.append(f"({column} IS NOT NULL)")
    constraint = (
        f"(CASE target_kind {' '.join(branches)} ELSE 0 END) AND "
        f"({' + '.join(counts)}) = "
        "CASE WHEN target_kind = 'workspace' THEN 0 ELSE 1 END"
    )
    with op.batch_alter_table("activity_events", recreate="always") as batch:
        for kind, table in extra.items():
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


def _protect_history() -> None:
    for table in (
        "work_definition_baselines",
        "baseline_criteria",
        "work_results",
        "evidence_associations",
        "evidence_criteria",
        "outcome_evaluations",
        "evaluation_evidence",
        "evaluation_criteria",
        "outcome_acceptances",
    ):
        for event in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER {table}_no_{event.lower()} BEFORE {event} ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'outcome history is immutable'); END"
            )

    op.execute("""
        CREATE TRIGGER baseline_capture_current
        BEFORE INSERT ON work_definition_baselines
        WHEN NOT EXISTS (
            SELECT 1 FROM work_items
            WHERE workspace_id = NEW.workspace_id AND id = NEW.work_item_id
                AND definition_revision = NEW.definition_revision
        )
        BEGIN SELECT RAISE(ABORT, 'only the current definition can be captured'); END
    """)
    groups = (
        (
            "baseline_criteria",
            "work_definition_baselines",
            "criteria_count",
            ("workspace_id", "work_item_id", "definition_revision"),
            ("workspace_id", "work_item_id", "definition_revision"),
        ),
        (
            "evidence_criteria",
            "evidence_associations",
            "criteria_count",
            ("association_id",),
            ("id",),
        ),
        (
            "evaluation_evidence",
            "outcome_evaluations",
            "evidence_count",
            ("assessment_id",),
            ("id",),
        ),
        (
            "evaluation_criteria",
            "outcome_evaluations",
            "criteria_count",
            ("assessment_id",),
            ("id",),
        ),
    )
    for table, owner, count, children, parents in groups:
        match = " AND ".join(f"{column} = NEW.{column}" for column in children)
        source = " AND ".join(
            f"{parent} = NEW.{child}"
            for child, parent in zip(children, parents, strict=True)
        )
        op.execute(f"""
            CREATE TRIGGER {table}_capacity BEFORE INSERT ON {table}
            WHEN (SELECT count(*) FROM {table} WHERE {match}) >=
              (SELECT {count} FROM {owner} WHERE {source})
            BEGIN SELECT RAISE(ABORT, 'historical record is sealed'); END
        """)

    op.execute("""
        CREATE TRIGGER evidence_no_delete BEFORE DELETE ON evidence
        BEGIN SELECT RAISE(ABORT, 'evidence is retained'); END
    """)
    immutable = (
        "id",
        "workspace_id",
        "work_item_id",
        "definition_revision",
        "kind",
        "title",
        "summary",
        "content",
        "claim",
        "reference_data",
        "supporting_evidence_ids",
        "supporting_result_ids",
        "source_actor_id",
        "work_result_id",
        "metadata",
        "replaces_evidence_id",
        "recorded_by",
        "recorded_at",
        "observed_at",
    )
    changed = " OR ".join(f"NEW.{column} IS NOT OLD.{column}" for column in immutable)
    op.execute(f"""
        CREATE TRIGGER evidence_immutable_content BEFORE UPDATE ON evidence
        WHEN ({changed}) OR NOT (
            (OLD.status = 'active' AND NEW.status IN ('withdrawn','invalidated'))
            OR (OLD.status = 'withdrawn' AND NEW.status = 'invalidated')
        ) OR NEW.version <> OLD.version + 1
        BEGIN SELECT RAISE(ABORT, 'evidence content and history are immutable'); END
    """)
    op.execute("""
        CREATE TRIGGER acceptance_criterion_no_delete
        BEFORE DELETE ON acceptance_criteria
        BEGIN SELECT RAISE(ABORT, 'acceptance criteria use soft removal'); END
    """)
    op.execute("""
        CREATE TRIGGER criterion_identity BEFORE UPDATE ON acceptance_criteria
        WHEN NEW.id IS NOT OLD.id OR NEW.workspace_id IS NOT OLD.workspace_id
          OR NEW.work_item_id IS NOT OLD.work_item_id
          OR NEW.created_by IS NOT OLD.created_by
          OR NEW.created_at IS NOT OLD.created_at
        BEGIN SELECT RAISE(ABORT, 'criterion identity is immutable'); END
    """)
    op.execute("""
        CREATE TRIGGER result_replacement_work BEFORE INSERT ON work_results
        WHEN NEW.supersedes_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM work_results WHERE id = NEW.supersedes_id
                AND workspace_id = NEW.workspace_id AND work_item_id = NEW.work_item_id
                AND sequence < NEW.sequence
        )
        BEGIN SELECT RAISE(ABORT, 'result replacement must refer to earlier work'); END
    """)


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0010 requires a live SQLite connection")
    _create_outcome_tables()
    _capture_existing_definitions()
    _extend_activity()
    _protect_history()


def downgrade() -> None:
    raise RuntimeError("Revision 0010 is forward-only to preserve outcome history")
