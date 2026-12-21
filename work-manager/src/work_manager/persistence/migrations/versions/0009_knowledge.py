"""Migrate prototype knowledge and add decision history and typed relationships."""

from alembic import context, op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def _upgrade_knowledge() -> None:
    op.rename_table("knowledge_records", "_legacy_knowledge_records")
    op.execute("""
        CREATE TABLE knowledge_records (
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            summary TEXT NOT NULL,
            scope_kind TEXT NOT NULL,
            work_item_id CHAR(32),
            collection_id CHAR(32),
            external_scope JSON,
            details JSON NOT NULL,
            "references" JSON NOT NULL,
            metadata JSON NOT NULL,
            provenance JSON NOT NULL,
            source_work_item_id CHAR(32),
            source_actor_id CHAR(32),
            source_knowledge_record_id CHAR(32),
            decision_type TEXT,
            decision_status TEXT,
            accepted_by CHAR(32),
            accepted_at DATETIME,
            accepted_content_revision INTEGER,
            rejected_by CHAR(32),
            rejected_at DATETIME,
            rejection_reason TEXT,
            assessment TEXT,
            assessed_by CHAR(32),
            assessed_at DATETIME,
            assessment_reason TEXT,
            review_at DATETIME,
            risk_status TEXT,
            created_by CHAR(32),
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            archived_at DATETIME,
            deleted_at DATETIME,
            version INTEGER NOT NULL,
            content_revision INTEGER NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT uq_knowledge_workspace_id UNIQUE (workspace_id, id),
            CONSTRAINT fk_knowledge_work_item_id FOREIGN KEY(workspace_id,
                work_item_id) REFERENCES work_items (workspace_id, id),
            CONSTRAINT fk_knowledge_collection_id FOREIGN KEY(workspace_id,
                collection_id) REFERENCES collections (workspace_id, id),
            CONSTRAINT fk_knowledge_source_work_item_id FOREIGN KEY(workspace_id,
                source_work_item_id) REFERENCES work_items (workspace_id, id),
            CONSTRAINT fk_knowledge_source_actor_id FOREIGN KEY(workspace_id,
                source_actor_id) REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_knowledge_source_knowledge_record_id FOREIGN
                KEY(workspace_id, source_knowledge_record_id) REFERENCES
                knowledge_records (workspace_id, id),
            CONSTRAINT fk_knowledge_created_by FOREIGN KEY(workspace_id, created_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_knowledge_accepted_by FOREIGN KEY(workspace_id, accepted_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_knowledge_rejected_by FOREIGN KEY(workspace_id, rejected_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_knowledge_assessed_by FOREIGN KEY(workspace_id, assessed_by)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_knowledge_accepted_revision FOREIGN KEY(workspace_id, id,
                accepted_content_revision) REFERENCES decision_revisions
                (workspace_id, record_id, content_revision),
            CONSTRAINT ck_knowledge_kind CHECK (kind IN
                ('decision','document','finding','assumption','risk','note')),
            CONSTRAINT ck_knowledge_title CHECK (length(trim(title)) > 0),
            CONSTRAINT ck_knowledge_versions CHECK (version >= content_revision AND
                content_revision >= 1),
            CONSTRAINT ck_knowledge_scope CHECK ((
        (scope_kind = 'workspace' AND work_item_id IS NULL AND collection_id IS NULL
        AND external_scope IS NULL)
        OR (scope_kind = 'work_item' AND work_item_id IS NOT NULL AND collection_id IS
            NULL
        AND external_scope IS NULL)
        OR (scope_kind = 'collection' AND collection_id IS NOT NULL
        AND work_item_id IS NULL AND external_scope IS NULL)
        OR (scope_kind = 'external_resource' AND work_item_id IS NULL AND
            collection_id IS NULL
        AND external_scope IS NOT NULL)
        )),
            CONSTRAINT ck_knowledge_state CHECK ((
        (kind = 'decision' AND decision_type IS NOT NULL AND decision_status IS NOT
            NULL)
        OR (kind <> 'decision' AND decision_type IS NULL AND decision_status IS NULL)
        ) AND ((kind = 'assumption') = (assessment IS NOT NULL))
        AND ((kind = 'risk') = (risk_status IS NOT NULL))),
            CONSTRAINT ck_knowledge_acceptance CHECK ((
        (accepted_content_revision IS NULL AND accepted_by IS NULL AND accepted_at IS
            NULL)
        OR (accepted_content_revision IS NOT NULL AND accepted_by IS NOT NULL
        AND accepted_at IS NOT NULL AND accepted_content_revision = content_revision)
        ) AND ((COALESCE(decision_status, '') IN ('accepted', 'superseded')) =
        (accepted_content_revision IS NOT NULL))),
            CONSTRAINT ck_knowledge_rejection CHECK ((
        (rejected_at IS NULL AND rejected_by IS NULL AND rejection_reason IS NULL)
        OR (rejected_at IS NOT NULL AND rejected_by IS NOT NULL
        AND rejection_reason IS NOT NULL AND length(trim(rejection_reason)) > 0)
        ) AND ((COALESCE(decision_status, '') = 'rejected') = (rejected_by IS NOT
            NULL))),
            CONSTRAINT ck_knowledge_assessment CHECK ((
        (assessed_at IS NULL AND assessed_by IS NULL AND assessment_reason IS NULL)
        OR (assessment IS NOT NULL AND assessed_at IS NOT NULL AND assessed_by IS NOT
            NULL)
        ) AND (COALESCE(assessment, '') <> 'contradicted'
        OR (assessment_reason IS NOT NULL AND length(trim(assessment_reason)) > 0))),
            CONSTRAINT ck_knowledge_decision_type CHECK (decision_type IN
                ('architecture','technical','product','design','operational','scope','process','business','general')),
            CONSTRAINT ck_knowledge_decision_status CHECK (decision_status IN
                ('proposed','accepted','rejected','superseded')),
            CONSTRAINT ck_knowledge_assessment_value CHECK (assessment IN
                ('unassessed','supported','contradicted')),
            CONSTRAINT ck_knowledge_risk_status CHECK (risk_status IN
                ('identified','monitoring','mitigated','accepted','closed')),
            CONSTRAINT ck_knowledge_adopted_visibility CHECK
                (accepted_content_revision IS NULL OR deleted_at IS NULL),
            FOREIGN KEY(workspace_id) REFERENCES workspaces (id)
        )
    """)
    op.execute("""
        CREATE TABLE decision_revisions (
            workspace_id CHAR(32) NOT NULL,
            record_id CHAR(32) NOT NULL,
            content_revision INTEGER NOT NULL,
            snapshot JSON NOT NULL,
            recorded_by CHAR(32) NOT NULL,
            recorded_at DATETIME NOT NULL,
            reason TEXT,
            PRIMARY KEY (workspace_id, record_id, content_revision),
            CONSTRAINT fk_decision_revision_record FOREIGN KEY(workspace_id,
                record_id) REFERENCES knowledge_records (workspace_id, id),
            CONSTRAINT fk_decision_revision_actor FOREIGN KEY(workspace_id,
                recorded_by) REFERENCES actors (workspace_id, id),
            CONSTRAINT ck_decision_revision_number CHECK (content_revision >= 1)
        )
    """)
    op.execute("""
        INSERT INTO knowledge_records (
            id, workspace_id, kind, title, body, summary, scope_kind, work_item_id,
            details, "references", metadata, provenance, decision_type, decision_status,
            created_at, updated_at, version, content_revision
        )
        SELECT id, workspace_id, lower(kind), title, body, '', 'work_item',
            work_item_id, '{}', '[]', '{}', '{"origin":"imported"}',
            CASE WHEN kind = 'DECISION' THEN 'general' END,
            CASE WHEN kind = 'DECISION' THEN 'proposed' END,
            created_at, created_at, 1, 1
        FROM _legacy_knowledge_records
    """)
    op.drop_table("_legacy_knowledge_records")
    op.execute("""
        CREATE INDEX ix_knowledge_scope_assessment ON knowledge_records (workspace_id,
            assessment)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_collection ON knowledge_records (workspace_id,
            scope_kind, collection_id)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_created ON knowledge_records (workspace_id,
            created_at, id)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_creator ON knowledge_records (workspace_id,
            created_by)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_decision_status ON knowledge_records
            (workspace_id, decision_status)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_decision_type ON knowledge_records
            (workspace_id, decision_type)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_kind ON knowledge_records (workspace_id, kind)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_review ON knowledge_records (workspace_id,
            review_at)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_risk_status ON knowledge_records
            (workspace_id, risk_status)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_source_work ON knowledge_records
            (workspace_id, source_work_item_id)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_updated ON knowledge_records (workspace_id,
            updated_at, id)
    """)
    op.execute("""
        CREATE INDEX ix_knowledge_scope_work ON knowledge_records (workspace_id,
            scope_kind, work_item_id)
    """)


def _upgrade_relationships() -> None:
    op.execute("CREATE TEMP TABLE _knowledge_activity AS SELECT * FROM activity_events")
    op.drop_table("activity_events")
    op.rename_table("intake_relationships", "_legacy_knowledge_relationships")
    op.execute("""
        CREATE TABLE intake_relationships (
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            source_id CHAR(32) NOT NULL,
            target_id CHAR(32) NOT NULL,
            source_kind TEXT DEFAULT 'work_item' NOT NULL,
            target_kind TEXT DEFAULT 'work_item' NOT NULL,
            source_work_item_id CHAR(32) GENERATED ALWAYS AS (CASE WHEN source_kind =
                'work_item' THEN source_id END),
            target_work_item_id CHAR(32) GENERATED ALWAYS AS (CASE WHEN target_kind =
                'work_item' THEN target_id END),
            source_knowledge_record_id CHAR(32) GENERATED ALWAYS AS (CASE WHEN
                source_kind = 'knowledge_record' THEN source_id END),
            target_knowledge_record_id CHAR(32) GENERATED ALWAYS AS (CASE WHEN
                target_kind = 'knowledge_record' THEN target_id END),
            kind TEXT NOT NULL,
            created_by CHAR(32) NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            description TEXT DEFAULT '' NOT NULL,
            metadata JSON DEFAULT '{}' NOT NULL,
            reason TEXT,
            version INTEGER NOT NULL,
            deleted_at DATETIME,
            PRIMARY KEY (id),
            CONSTRAINT fk_relationship_source_work_item FOREIGN KEY(workspace_id,
                source_work_item_id) REFERENCES work_items (workspace_id, id),
            CONSTRAINT fk_relationship_source_knowledge_record FOREIGN
                KEY(workspace_id, source_knowledge_record_id) REFERENCES
                knowledge_records (workspace_id, id),
            CONSTRAINT fk_relationship_target_work_item FOREIGN KEY(workspace_id,
                target_work_item_id) REFERENCES work_items (workspace_id, id),
            CONSTRAINT fk_relationship_target_knowledge_record FOREIGN
                KEY(workspace_id, target_knowledge_record_id) REFERENCES
                knowledge_records (workspace_id, id),
            CONSTRAINT fk_intake_relationship_creator FOREIGN KEY(workspace_id,
                created_by) REFERENCES actors (workspace_id, id),
            CONSTRAINT ck_intake_relationship_no_self CHECK (source_kind <>
                target_kind OR source_id <> target_id),
            CONSTRAINT ck_intake_relationship_kind CHECK ((source_kind = 'work_item'
                AND target_kind = 'work_item' AND kind IN
                ('relates_to','depends_on','duplicates','supersedes','contributes_to'))
                OR (source_kind = 'knowledge_record' AND target_kind = 'work_item' AND
                kind IN
                ('documents','informs','produced_by','applies_to','relates_to')) OR
                (source_kind = 'knowledge_record' AND target_kind = 'knowledge_record'
                AND kind IN ('relates_to','supersedes'))),
            CONSTRAINT ck_intake_relationship_version CHECK (version >= 1),
            CONSTRAINT ck_relationship_symmetric_order CHECK (kind <> 'relates_to' OR
                source_kind < target_kind OR (source_kind = target_kind AND source_id
                < target_id)),
            CONSTRAINT uq_relationship_workspace_id UNIQUE (workspace_id, id),
            FOREIGN KEY(workspace_id) REFERENCES workspaces (id)
        )
    """)
    columns = (
        "id, workspace_id, source_id, target_id, kind, created_by, created_at, "
        "updated_at, description, metadata, reason, version, deleted_at"
    )
    op.execute(
        f"INSERT INTO intake_relationships ({columns}) "
        f"SELECT {columns} FROM _legacy_knowledge_relationships"
    )
    op.drop_table("_legacy_knowledge_relationships")
    op.execute("""
        CREATE INDEX ix_intake_relationship_source ON intake_relationships
            (workspace_id, kind, source_id, deleted_at)
    """)
    op.execute("""
        CREATE INDEX ix_intake_relationship_target ON intake_relationships
            (workspace_id, kind, target_id, deleted_at)
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_active_relationship_pair ON intake_relationships
            (workspace_id, kind, source_kind, source_id, target_kind, target_id) WHERE
            deleted_at IS NULL
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_intake_active_duplicate ON intake_relationships
            (workspace_id, source_id) WHERE kind = 'duplicates' AND deleted_at IS NULL
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_intake_active_successor ON intake_relationships
            (workspace_id, target_kind, target_id) WHERE kind = 'supersedes' AND
            deleted_at IS NULL
    """)


def _restore_activity() -> None:
    op.execute("""
        CREATE TABLE activity_events (
            id CHAR(32) NOT NULL,
            workspace_id CHAR(32) NOT NULL,
            target_kind TEXT NOT NULL,
            target_id CHAR(32) NOT NULL,
            target_work_item_id CHAR(32),
            target_collection_id CHAR(32),
            target_membership_id CHAR(32),
            target_status_definition_id CHAR(32),
            target_status_transition_id CHAR(32),
            target_relationship_id CHAR(32),
            target_work_blocker_id CHAR(32),
            target_actor_id CHAR(32),
            target_assignment_id CHAR(32),
            target_knowledge_record_id CHAR(32),
            event_type TEXT NOT NULL,
            actor_id CHAR(32) NOT NULL,
            occurred_at DATETIME NOT NULL,
            changes JSON NOT NULL,
            reason TEXT,
            correlation_id TEXT,
            PRIMARY KEY (id),
            CONSTRAINT fk_activity_actor FOREIGN KEY(workspace_id, actor_id)
                REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_activity_item FOREIGN KEY(workspace_id, target_work_item_id)
                REFERENCES work_items (workspace_id, id),
            CONSTRAINT fk_activity_collection FOREIGN KEY(workspace_id,
                target_collection_id) REFERENCES collections (workspace_id, id),
            CONSTRAINT fk_activity_membership FOREIGN KEY(workspace_id,
                target_membership_id) REFERENCES memberships (workspace_id, id),
            CONSTRAINT fk_activity_status_definition FOREIGN KEY(workspace_id,
                target_status_definition_id) REFERENCES status_definitions
                (workspace_id, id),
            CONSTRAINT fk_activity_status_transition FOREIGN KEY(workspace_id,
                target_status_transition_id) REFERENCES status_transitions
                (workspace_id, id),
            CONSTRAINT fk_activity_relationship FOREIGN KEY(workspace_id,
                target_relationship_id) REFERENCES intake_relationships (workspace_id,
                id),
            CONSTRAINT fk_activity_work_blocker FOREIGN KEY(workspace_id,
                target_work_blocker_id) REFERENCES work_blockers (workspace_id, id),
            CONSTRAINT fk_activity_target_actor FOREIGN KEY(workspace_id,
                target_actor_id) REFERENCES actors (workspace_id, id),
            CONSTRAINT fk_activity_assignment FOREIGN KEY(workspace_id,
                target_assignment_id) REFERENCES assignments (workspace_id, id),
            CONSTRAINT fk_activity_knowledge_record FOREIGN KEY(workspace_id,
                target_knowledge_record_id) REFERENCES knowledge_records
                (workspace_id, id),
            CONSTRAINT ck_activity_target CHECK ((CASE target_kind WHEN 'workspace'
                THEN target_id = workspace_id WHEN 'work_item' THEN
                target_work_item_id IS NOT NULL AND target_id = target_work_item_id
                WHEN 'collection' THEN target_collection_id IS NOT NULL AND target_id
                = target_collection_id WHEN 'membership' THEN target_membership_id IS
                NOT NULL AND target_id = target_membership_id WHEN 'status_definition'
                THEN target_status_definition_id IS NOT NULL AND target_id =
                target_status_definition_id WHEN 'status_transition' THEN
                target_status_transition_id IS NOT NULL AND target_id =
                target_status_transition_id WHEN 'relationship' THEN
                target_relationship_id IS NOT NULL AND target_id =
                target_relationship_id WHEN 'work_blocker' THEN target_work_blocker_id
                IS NOT NULL AND target_id = target_work_blocker_id WHEN 'actor' THEN
                target_actor_id IS NOT NULL AND target_id = target_actor_id WHEN
                'assignment' THEN target_assignment_id IS NOT NULL AND target_id =
                target_assignment_id WHEN 'knowledge_record' THEN
                target_knowledge_record_id IS NOT NULL AND target_id =
                target_knowledge_record_id ELSE 0 END) AND ((target_work_item_id IS
                NOT NULL) + (target_collection_id IS NOT NULL) + (target_membership_id
                IS NOT NULL) + (target_status_definition_id IS NOT NULL) +
                (target_status_transition_id IS NOT NULL) + (target_relationship_id IS
                NOT NULL) + (target_work_blocker_id IS NOT NULL) + (target_actor_id IS
                NOT NULL) + (target_assignment_id IS NOT NULL) +
                (target_knowledge_record_id IS NOT NULL)) = CASE WHEN target_kind =
                'workspace' THEN 0 ELSE 1 END),
            FOREIGN KEY(workspace_id) REFERENCES workspaces (id)
        )
    """)
    columns = (
        "id, workspace_id, target_kind, target_id, target_work_item_id, "
        "target_collection_id, target_membership_id, target_status_definition_id, "
        "target_status_transition_id, target_relationship_id, "
        "target_work_blocker_id, target_actor_id, target_assignment_id, event_type, "
        "actor_id, occurred_at, changes, reason, correlation_id"
    )
    op.execute(
        f"INSERT INTO activity_events ({columns}) "
        f"SELECT {columns} FROM _knowledge_activity"
    )
    op.execute("DROP TABLE _knowledge_activity")
    op.execute("""
        CREATE INDEX ix_activity_scope_actor ON activity_events (workspace_id,
            actor_id, occurred_at, id)
    """)
    op.execute("""
        CREATE INDEX ix_activity_scope_target ON activity_events (workspace_id,
            target_kind, target_id)
    """)
    op.execute("""
        CREATE INDEX ix_activity_scope_time ON activity_events (workspace_id,
            occurred_at, id)
    """)
    op.execute("""
        CREATE INDEX ix_activity_target_history ON activity_events (workspace_id,
            target_kind, target_id, occurred_at, id)
    """)
    for event in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER activity_no_{event.lower()} BEFORE {event} "
            "ON activity_events "
            "BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END"
        )


def _protect_history() -> None:
    for event in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER decision_revision_no_{event.lower()} BEFORE {event} "
            "ON decision_revisions "
            "BEGIN SELECT RAISE(ABORT, 'decision revisions are immutable'); END"
        )
    op.execute("""
        CREATE TRIGGER decision_revision_only_decisions
        BEFORE INSERT ON decision_revisions
        WHEN NOT EXISTS (
            SELECT 1 FROM knowledge_records
            WHERE id = NEW.record_id AND workspace_id = NEW.workspace_id
                AND kind = 'decision' AND content_revision = NEW.content_revision
        ) BEGIN SELECT RAISE(ABORT, 'revision must match a decision'); END
    """)
    op.execute("""
        CREATE TRIGGER knowledge_no_delete BEFORE DELETE ON knowledge_records
        BEGIN SELECT RAISE(ABORT, 'knowledge records use soft deletion'); END
    """)
    immutable = (
        "id",
        "workspace_id",
        "kind",
        "created_by",
        "created_at",
        "provenance",
        "source_work_item_id",
        "source_actor_id",
        "source_knowledge_record_id",
    )
    identity_changed = " OR ".join(
        f"NEW.{column} IS NOT OLD.{column}" for column in immutable
    )
    op.execute(f"""
        CREATE TRIGGER knowledge_identity BEFORE UPDATE ON knowledge_records
        WHEN {identity_changed}
        BEGIN SELECT RAISE(ABORT, 'knowledge identity is immutable'); END
    """)
    material = (
        "body",
        "summary",
        "scope_kind",
        "work_item_id",
        "collection_id",
        "external_scope",
        "decision_type",
        "details",
        '"references"',
        "content_revision",
        "accepted_by",
        "accepted_at",
        "accepted_content_revision",
    )
    rewritten = " OR ".join(f"NEW.{column} IS NOT OLD.{column}" for column in material)
    op.execute(f"""
        CREATE TRIGGER adopted_decision_content BEFORE UPDATE ON knowledge_records
        WHEN OLD.decision_status IN ('accepted', 'superseded') AND ({rewritten})
        BEGIN SELECT RAISE(ABORT, 'adopted decision content is immutable'); END
    """)
    op.execute("""
        CREATE TRIGGER decision_state_change
        BEFORE UPDATE OF decision_status ON knowledge_records
        WHEN OLD.decision_status IS NOT NEW.decision_status AND NOT (
            (OLD.decision_status = 'proposed'
                AND NEW.decision_status IN ('accepted', 'rejected'))
            OR (OLD.decision_status = 'rejected' AND NEW.decision_status = 'proposed')
            OR (OLD.decision_status = 'accepted' AND NEW.decision_status = 'superseded'
                AND EXISTS (
                    SELECT 1 FROM intake_relationships AS link
                    WHERE link.workspace_id = OLD.workspace_id
                        AND link.target_kind = 'knowledge_record'
                        AND link.target_id = OLD.id
                        AND link.kind = 'supersedes' AND link.deleted_at IS NULL
                ))
        )
        BEGIN SELECT RAISE(ABORT, 'invalid decision transition'); END
    """)
    op.execute("""
        CREATE TRIGGER decision_supersession_validate
        BEFORE INSERT ON intake_relationships
        WHEN NEW.kind = 'supersedes' AND NEW.source_kind = 'knowledge_record'
        BEGIN
            SELECT RAISE(ABORT, 'decision supersession requires accepted endpoints')
            WHERE NEW.deleted_at IS NOT NULL OR NOT EXISTS (
                SELECT 1 FROM knowledge_records AS successor
                JOIN knowledge_records AS predecessor
                  ON predecessor.workspace_id = successor.workspace_id
                WHERE successor.workspace_id = NEW.workspace_id
                    AND successor.id = NEW.source_id
                    AND successor.decision_status = 'accepted'
                    AND predecessor.id = NEW.target_id
                    AND predecessor.decision_status = 'accepted'
            );
            SELECT RAISE(ABORT, 'decision supersession cycle') WHERE NEW.source_id IN (
                WITH RECURSIVE chain(id) AS (
                    SELECT NEW.target_id
                    UNION
                    SELECT edge.target_id FROM intake_relationships AS edge
                    JOIN chain ON chain.id = edge.source_id
                    WHERE edge.workspace_id = NEW.workspace_id
                        AND edge.source_kind = 'knowledge_record'
                        AND edge.kind = 'supersedes' AND edge.deleted_at IS NULL
                )
                SELECT id FROM chain
            );
        END
    """)
    for event in ("UPDATE", "DELETE"):
        suffix = " OF deleted_at" if event == "UPDATE" else ""
        op.execute(f"""
            CREATE TRIGGER decision_supersession_no_{event.lower()}
            BEFORE {event}{suffix} ON intake_relationships
            WHEN OLD.kind = 'supersedes' AND OLD.source_kind = 'knowledge_record'
            BEGIN SELECT RAISE(ABORT, 'decision supersession is permanent'); END
        """)
    op.execute("""
        CREATE TRIGGER relationship_endpoints
        BEFORE UPDATE OF id, workspace_id, source_id, source_kind,
            target_id, target_kind, kind
        ON intake_relationships
        WHEN ('knowledge_record' IN (OLD.source_kind, NEW.source_kind))
            AND (NEW.id IS NOT OLD.id OR NEW.workspace_id IS NOT OLD.workspace_id
                OR NEW.source_id IS NOT OLD.source_id
                OR NEW.source_kind IS NOT OLD.source_kind
                OR NEW.target_id IS NOT OLD.target_id
                OR NEW.target_kind IS NOT OLD.target_kind
                OR NEW.kind IS NOT OLD.kind)
        BEGIN SELECT RAISE(ABORT, 'relationship endpoints are immutable'); END
    """)


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Revision 0009 requires a live SQLite connection")
    _upgrade_knowledge()
    _upgrade_relationships()
    _restore_activity()
    _protect_history()


def downgrade() -> None:
    raise RuntimeError("Revision 0009 is forward-only to preserve decision history")
