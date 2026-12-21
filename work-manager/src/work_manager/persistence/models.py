from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import (
    JSON,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from work_manager.application.validation import (
    ExternalReferenceInput,
    StoredProvenanceInput,
    to_references,
    to_stored_provenance,
)
from work_manager.core.accountability import (
    Assignment,
    AssignmentRole,
    ExternalIdentity,
)
from work_manager.core.history import read_field_changes, read_transitions
from work_manager.core.lifecycle import (
    LifecycleConfiguration,
    LifecycleDefaults,
    StatusTransition,
    TransitionMode,
)
from work_manager.core.organization import Collection, CollectionKind, Membership
from work_manager.core.planning import Planning, Priority, Progress
from work_manager.core.relationships import Relationship, RelationshipKind, WorkBlocker
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    Actor,
    ActorKind,
    ResourceKind,
    ResourceRef,
    Title,
    Workspace,
    WorkspaceDefaults,
)
from work_manager.core.work import (
    Deferral,
    Disposition,
    Maturity,
    StatusCategory,
    StatusDefinition,
    WorkItem,
    WorkType,
)

if TYPE_CHECKING:
    from work_manager.core.shared import JsonObject
else:
    # The explicit JSON column type needs only the outer type at mapper setup.
    # Resolving the recursive domain alias in SQLAlchemy fails on Python 3.14.
    JsonObject = dict[str, object]


class Base(DeclarativeBase):
    pass


def stored_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def optional_stored_utc(value: datetime | None) -> datetime | None:
    return stored_utc(value) if value is not None else None


class WorkspaceRow(Base):
    __tablename__ = "workspaces"
    __table_args__ = (
        ForeignKeyConstraint(
            ["id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_workspaces_creator",
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
        CheckConstraint("version >= 1", name="ck_workspaces_version"),
        Index("ix_workspaces_created", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID]
    version: Mapped[int]
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    properties: Mapped[JsonObject] = mapped_column("metadata", JSON)

    def to_domain(self) -> Workspace:
        return Workspace(
            id=self.id,
            name=Title(self.name),
            description=self.description,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            created_by=self.created_by,
            version=self.version,
            archived_at=optional_stored_utc(self.archived_at),
            metadata=self.properties,
        )


class ActorRow(Base):
    __tablename__ = "actors"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_actors_workspace_id"),
        Index("uq_actors_workspace_key", "workspace_id", "key", unique=True),
        Index("ix_actors_scope_kind", "workspace_id", "kind"),
        Index("ix_actors_scope_active", "workspace_id", "active"),
        CheckConstraint("version >= 1", name="ck_actors_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    key: Mapped[str] = mapped_column(Text, server_default="")
    description: Mapped[str] = mapped_column(Text, server_default="")
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    external_ref: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool]
    version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    properties: Mapped[JsonObject] = mapped_column("metadata", JSON)

    def to_domain(self) -> Actor:
        return Actor(
            id=self.id,
            workspace_id=self.workspace_id,
            key=self.key,
            description=self.description,
            name=Title(self.name),
            kind=ActorKind(self.kind),
            external_ref=self.external_ref,
            active=self.active,
            version=self.version,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            metadata=self.properties,
        )


class ExternalIdentityRow(Base):
    __tablename__ = "actor_external_identities"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_external_identity_actor",
        ),
        CheckConstraint(
            "length(trim(namespace)) > 0 AND length(trim(external_id)) > 0",
            name="ck_external_identity_values",
        ),
        Index("ix_external_identities_actor", "workspace_id", "actor_id"),
    )

    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    namespace: Mapped[str] = mapped_column(Text, primary_key=True)
    external_id: Mapped[str] = mapped_column(Text, primary_key=True)
    actor_id: Mapped[UUID]

    def to_domain(self) -> ExternalIdentity:
        return ExternalIdentity(
            self.workspace_id, self.actor_id, self.namespace, self.external_id
        )


class AssignmentRow(Base):
    __tablename__ = "assignments"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_assignments_workspace_id"),
        UniqueConstraint(
            "workspace_id", "work_item_id", "id", name="uq_assignments_work_id"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_assignment_work_item",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_assignment_actor",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_assignment_creator",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "ended_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_assignment_ender",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "work_item_id", "delegated_from_assignment_id"],
            ["assignments.workspace_id", "assignments.work_item_id", "assignments.id"],
            name="fk_assignment_delegation",
        ),
        CheckConstraint(
            "role IN ('owner', 'assignee', 'contributor', 'reviewer', "
            "'approver', 'watcher')",
            name="ck_assignment_role",
        ),
        CheckConstraint(
            "(ended_at IS NULL AND ended_by IS NULL AND end_reason IS NULL) "
            "OR (ended_at IS NOT NULL AND ended_by IS NOT NULL)",
            name="ck_assignment_ending",
        ),
        CheckConstraint(
            "delegated_from_assignment_id IS NULL OR "
            "(delegated_from_assignment_id <> id "
            "AND role IN ('assignee', 'contributor'))",
            name="ck_assignment_delegation",
        ),
        CheckConstraint("version >= 1", name="ck_assignment_version"),
        Index(
            "ix_assignments_work", "workspace_id", "work_item_id", "ended_at", "role"
        ),
        Index("ix_assignments_actor", "workspace_id", "actor_id", "ended_at", "role"),
        Index("ix_assignments_role", "workspace_id", "role", "ended_at"),
        Index("ix_assignments_end", "workspace_id", "ended_at"),
        Index(
            "ix_assignments_delegation", "workspace_id", "delegated_from_assignment_id"
        ),
        Index(
            "uq_assignments_active_role",
            "workspace_id",
            "work_item_id",
            "actor_id",
            "role",
            unique=True,
            sqlite_where=text("ended_at IS NULL"),
        ),
        Index(
            "uq_assignments_active_owner",
            "workspace_id",
            "work_item_id",
            unique=True,
            sqlite_where=text("role = 'owner' AND ended_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    work_item_id: Mapped[UUID]
    actor_id: Mapped[UUID]
    role: Mapped[str] = mapped_column(Text)
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_by: Mapped[UUID | None]
    end_reason: Mapped[str | None] = mapped_column(Text)
    delegated_from_assignment_id: Mapped[UUID | None]
    properties: Mapped[JsonObject] = mapped_column("metadata", JSON)
    version: Mapped[int]

    def to_domain(self) -> Assignment:
        return Assignment(
            id=self.id,
            workspace_id=self.workspace_id,
            work_item_id=self.work_item_id,
            actor_id=self.actor_id,
            role=AssignmentRole(self.role),
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            ended_at=optional_stored_utc(self.ended_at),
            ended_by=self.ended_by,
            end_reason=self.end_reason,
            delegated_from_assignment_id=self.delegated_from_assignment_id,
            metadata=self.properties,
            version=self.version,
        )


class WorkTypeRow(Base):
    __tablename__ = "work_types"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_work_types_workspace_id"),
        UniqueConstraint("workspace_id", "key", name="uq_work_types_workspace_key"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    active: Mapped[bool]

    def to_domain(self) -> WorkType:
        return WorkType(
            id=self.id,
            workspace_id=self.workspace_id,
            key=self.key,
            name=self.name,
            active=self.active,
        )


class StatusRow(Base):
    __tablename__ = "status_definitions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_status_workspace_id"),
        UniqueConstraint("workspace_id", "key", name="uq_status_workspace_key"),
        Index("ix_status_definitions_scope_category", "workspace_id", "category"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    active: Mapped[bool]
    description: Mapped[str] = mapped_column(Text, server_default="")
    position: Mapped[int] = mapped_column(server_default="0")
    color: Mapped[str | None] = mapped_column(Text)
    properties: Mapped[JsonObject] = mapped_column(
        "metadata", JSON, server_default="{}"
    )
    version: Mapped[int] = mapped_column(server_default="1")
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def to_domain(self) -> StatusDefinition:
        return StatusDefinition(
            id=self.id,
            workspace_id=self.workspace_id,
            key=self.key,
            name=self.name,
            category=StatusCategory(self.category),
            active=self.active,
            description=self.description,
            position=self.position,
            color=self.color,
            metadata=self.properties,
            version=self.version,
            created_at=optional_stored_utc(self.created_at),
            updated_at=optional_stored_utc(self.updated_at),
        )


class DefaultsRow(Base):
    __tablename__ = "workspace_defaults"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "system_actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_defaults_actor",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "work_type_id"],
            ["work_types.workspace_id", "work_types.id"],
            name="fk_defaults_type",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_defaults_status",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id"), primary_key=True
    )
    system_actor_id: Mapped[UUID]
    work_type_id: Mapped[UUID]
    status_id: Mapped[UUID]

    def to_domain(self) -> WorkspaceDefaults:
        return WorkspaceDefaults(
            self.workspace_id, self.system_actor_id, self.work_type_id, self.status_id
        )


class InstallationRow(Base):
    __tablename__ = "installation"
    __table_args__ = (CheckConstraint("id = 1", name="ck_installation_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    default_workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspace_defaults.workspace_id")
    )


_PROVENANCE = TypeAdapter(StoredProvenanceInput)
_REFERENCES = TypeAdapter(list[ExternalReferenceInput])


class WorkItemRow(Base):
    __tablename__ = "work_items"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_work_items_workspace_id_id"),
        ForeignKeyConstraint(
            ["workspace_id", "type_id"],
            ["work_types.workspace_id", "work_types.id"],
            name="fk_work_items_type",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_work_items_status",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_work_items_creator",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "parent_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_work_items_parent",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "source_work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_work_items_source_item",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "source_actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_work_items_source_actor",
        ),
        CheckConstraint(
            "version >= 1 AND definition_revision >= 1", name="ck_work_items_versions"
        ),
        Index("ix_work_items_scope_created", "workspace_id", "created_at", "id"),
        Index("ix_work_items_scope_updated", "workspace_id", "updated_at", "id"),
        Index("ix_work_items_scope_title", "workspace_id", "title", "id"),
        Index("ix_work_items_scope_type", "workspace_id", "type_id"),
        Index("ix_work_items_scope_status", "workspace_id", "status_id"),
        Index("ix_work_items_scope_disposition", "workspace_id", "disposition"),
        Index("ix_work_items_scope_maturity", "workspace_id", "maturity"),
        Index("ix_work_items_scope_origin", "workspace_id", "origin"),
        Index("ix_work_items_scope_source_item", "workspace_id", "source_work_item_id"),
        Index("ix_work_items_scope_source_actor", "workspace_id", "source_actor_id"),
        Index("ix_work_items_scope_review", "workspace_id", "deferral_review_at"),
        Index("ix_work_items_scope_priority", "workspace_id", "priority"),
        Index("ix_work_items_scope_due", "workspace_id", "due_at"),
        Index("ix_work_items_scope_planned_start", "workspace_id", "planned_start_at"),
        Index("ix_work_items_scope_planned_end", "workspace_id", "planned_end_at"),
        Index("ix_work_items_scope_started", "workspace_id", "started_at"),
        Index("ix_work_items_scope_completed", "workspace_id", "completed_at"),
        Index("ix_work_items_scope_cancelled", "workspace_id", "cancelled_at"),
        Index(
            "ix_work_items_scope_status_changed", "workspace_id", "status_changed_at"
        ),
        Index(
            "ix_work_items_parent_position",
            "workspace_id",
            "parent_id",
            "position",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    title: Mapped[str] = mapped_column(Text)
    type_id: Mapped[UUID]
    status_id: Mapped[UUID]
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    description: Mapped[str] = mapped_column(Text)
    intent: Mapped[str | None] = mapped_column(Text)
    expected_outcome: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int]
    definition_revision: Mapped[int]
    maturity: Mapped[str] = mapped_column(Text)
    disposition: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[UUID | None]
    position: Mapped[str] = mapped_column(Text, server_default="5")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    properties: Mapped[JsonObject] = mapped_column("metadata", JSON)
    provenance: Mapped[JsonObject] = mapped_column(JSON)
    source_work_item_id: Mapped[UUID | None]
    source_actor_id: Mapped[UUID | None]

    origin: Mapped[str] = mapped_column(Text, server_default="manual")
    work_references: Mapped[list[object]] = mapped_column(JSON, server_default="[]")
    deferred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deferred_by: Mapped[UUID | None] = mapped_column(ForeignKey("actors.id"))
    deferral_reason: Mapped[str | None] = mapped_column(Text)
    deferral_review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    priority: Mapped[str] = mapped_column(Text, server_default="none")
    planned_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    planned_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    estimated_minutes: Mapped[int | None]
    actual_minutes: Mapped[int | None]
    progress_percent: Mapped[int | None]
    progress_reported_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    progress_reported_by: Mapped[UUID | None] = mapped_column(ForeignKey("actors.id"))
    progress_note: Mapped[str | None] = mapped_column(Text)

    def to_domain(self) -> WorkItem:
        planning = Planning(
            priority=Priority(self.priority),
            planned_start_at=optional_stored_utc(self.planned_start_at),
            planned_end_at=optional_stored_utc(self.planned_end_at),
            due_at=optional_stored_utc(self.due_at),
            estimated_minutes=self.estimated_minutes,
            actual_minutes=self.actual_minutes,
        )
        progress = (
            Progress(
                percent=self.progress_percent,
                reported_at=stored_utc(self.progress_reported_at),
                reported_by=self.progress_reported_by,
                note=self.progress_note,
            )
            if self.progress_percent is not None
            and self.progress_reported_at is not None
            and self.progress_reported_by is not None
            else None
        )
        return WorkItem(
            planning=planning if planning != Planning() else None,
            progress=progress,
            id=self.id,
            workspace_id=self.workspace_id,
            title=Title(self.title),
            type_id=self.type_id,
            status_id=self.status_id,
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            description=self.description,
            intent=self.intent,
            expected_outcome=self.expected_outcome,
            version=self.version,
            definition_revision=self.definition_revision,
            maturity=Maturity(self.maturity),
            disposition=Disposition(self.disposition),
            parent_id=self.parent_id,
            position=self.position,
            started_at=optional_stored_utc(self.started_at),
            status_changed_at=optional_stored_utc(self.status_changed_at),
            completed_at=optional_stored_utc(self.completed_at),
            cancelled_at=optional_stored_utc(self.cancelled_at),
            archived_at=optional_stored_utc(self.archived_at),
            deleted_at=optional_stored_utc(self.deleted_at),
            metadata=self.properties,
            provenance=replace(
                to_stored_provenance(
                    _PROVENANCE.validate_python(
                        {**self.provenance, "origin": self.origin}
                    )
                ),
                source_work_item_id=self.source_work_item_id,
                source_actor_id=self.source_actor_id,
            ),
            references=to_references(_REFERENCES.validate_python(self.work_references)),
            deferral=Deferral(
                deferred_at=stored_utc(self.deferred_at),
                deferred_by=self.deferred_by,
                reason=self.deferral_reason,
                review_at=optional_stored_utc(self.deferral_review_at),
            )
            if self.deferred_at is not None and self.deferred_by is not None
            else None,
        )


def _activity_target_sql() -> str:
    from work_manager.core.productivity import PRODUCTIVITY_KINDS

    scoped_kinds = (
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
    counts: list[str] = []
    for kind in scoped_kinds:
        column = f"target_{kind}_id"
        branches.append(
            f"WHEN '{kind}' THEN {column} IS NOT NULL AND target_id = {column}"
        )
        counts.append(f"({column} IS NOT NULL)")
    for kind in sorted(PRODUCTIVITY_KINDS):
        branches.append(
            f"WHEN '{kind}' THEN target_productivity_id IS NOT NULL "
            "AND target_id = target_productivity_id"
        )
    counts.append("(target_productivity_id IS NOT NULL)")
    return (
        f"(CASE target_kind {' '.join(branches)} ELSE 0 END) AND "
        f"({' + '.join(counts)}) = "
        "CASE WHEN target_kind = 'workspace' THEN 0 ELSE 1 END"
    )


class ActivityRow(Base):
    __tablename__ = "activity_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_activity_actor",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_activity_item",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_collection_id"],
            ["collections.workspace_id", "collections.id"],
            name="fk_activity_collection",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_membership_id"],
            ["memberships.workspace_id", "memberships.id"],
            name="fk_activity_membership",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_status_definition_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_activity_status_definition",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_status_transition_id"],
            ["status_transitions.workspace_id", "status_transitions.id"],
            name="fk_activity_status_transition",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_relationship_id"],
            ["intake_relationships.workspace_id", "intake_relationships.id"],
            name="fk_activity_relationship",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_work_blocker_id"],
            ["work_blockers.workspace_id", "work_blockers.id"],
            name="fk_activity_work_blocker",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_actor_id"],
            ["actors.workspace_id", "actors.id"],
            name="fk_activity_target_actor",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_assignment_id"],
            ["assignments.workspace_id", "assignments.id"],
            name="fk_activity_assignment",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_knowledge_record_id"],
            ["knowledge_records.workspace_id", "knowledge_records.id"],
            name="fk_activity_knowledge_record",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_acceptance_criterion_id"],
            ["acceptance_criteria.workspace_id", "acceptance_criteria.id"],
            name="fk_activity_acceptance_criterion",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_work_result_id"],
            ["work_results.workspace_id", "work_results.id"],
            name="fk_activity_work_result",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_evidence_id"],
            ["evidence.workspace_id", "evidence.id"],
            name="fk_activity_evidence",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_criterion_assessment_id"],
            ["outcome_evaluations.workspace_id", "outcome_evaluations.id"],
            name="fk_activity_criterion_assessment",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_outcome_assessment_id"],
            ["outcome_evaluations.workspace_id", "outcome_evaluations.id"],
            name="fk_activity_outcome_assessment",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_outcome_acceptance_id"],
            ["outcome_acceptances.workspace_id", "outcome_acceptances.id"],
            name="fk_activity_outcome_acceptance",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_label_id"],
            ["labels.workspace_id", "labels.id"],
            name="fk_activity_label",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_label_link_id"],
            ["label_links.workspace_id", "label_links.id"],
            name="fk_activity_label_link",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_kind", "target_productivity_id"],
            [
                "productivity_resources.workspace_id",
                "productivity_resources.kind",
                "productivity_resources.id",
            ],
            name="fk_activity_productivity",
        ),
        Index(
            "ix_activity_scope_actor", "workspace_id", "actor_id", "occurred_at", "id"
        ),
        CheckConstraint(_activity_target_sql(), name="ck_activity_target"),
        Index("ix_activity_scope_time", "workspace_id", "occurred_at", "id"),
        Index("ix_activity_correlation", "workspace_id", "correlation_id"),
        Index(
            "ix_activity_operation", "workspace_id", "operation_id", "operation_index"
        ),
        Index("ix_activity_scope_target", "workspace_id", "target_kind", "target_id"),
        Index(
            "ix_activity_target_history",
            "workspace_id",
            "target_kind",
            "target_id",
            "occurred_at",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    target_kind: Mapped[str] = mapped_column(Text)
    target_id: Mapped[UUID]
    target_work_item_id: Mapped[UUID | None]
    target_collection_id: Mapped[UUID | None]
    target_membership_id: Mapped[UUID | None]
    target_status_definition_id: Mapped[UUID | None]
    target_status_transition_id: Mapped[UUID | None]
    target_relationship_id: Mapped[UUID | None]
    target_work_blocker_id: Mapped[UUID | None]
    target_actor_id: Mapped[UUID | None]
    target_assignment_id: Mapped[UUID | None]
    target_knowledge_record_id: Mapped[UUID | None]
    target_acceptance_criterion_id: Mapped[UUID | None]
    target_work_result_id: Mapped[UUID | None]
    target_evidence_id: Mapped[UUID | None]
    target_criterion_assessment_id: Mapped[UUID | None]
    target_outcome_assessment_id: Mapped[UUID | None]
    target_outcome_acceptance_id: Mapped[UUID | None]
    target_label_id: Mapped[UUID | None]
    target_label_link_id: Mapped[UUID | None]
    target_productivity_id: Mapped[UUID | None]
    event_type: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[UUID]
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    changes: Mapped[JsonObject] = mapped_column(JSON)
    reason: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(Text)
    operation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("history_operations.id")
    )
    operation_index: Mapped[int | None]
    recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    history_details: Mapped[JsonObject | None] = mapped_column(JSON(none_as_null=True))
    restored_from_revision_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("history_revisions.id")
    )
    history_correction: Mapped[bool | None]
    source_actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("actors.id"))

    def to_domain(self) -> ActivityEvent:
        history = self.history_details or {}
        return ActivityEvent(
            id=self.id,
            workspace_id=self.workspace_id,
            target=ResourceRef(ResourceKind(self.target_kind), self.target_id),
            event_type=ActivityType(self.event_type),
            actor_id=self.actor_id,
            occurred_at=stored_utc(self.occurred_at),
            changes=self.changes,
            reason=self.reason,
            correlation_id=self.correlation_id,
            operation_id=self.operation_id,
            operation_index=self.operation_index,
            recorded_at=optional_stored_utc(self.recorded_at),
            field_changes=read_field_changes(history.get("field_changes", [])),
            revisions=read_transitions(history.get("revisions", [])),
            restored_from_revision_id=self.restored_from_revision_id,
            correction=self.history_correction or False,
            source_actor_id=self.source_actor_id,
        )


class CreationRow(Base):
    __tablename__ = "creation_keys"

    operation: Mapped[str] = mapped_column(Text, primary_key=True)
    scope: Mapped[str] = mapped_column(Text, primary_key=True)
    caller: Mapped[str] = mapped_column(Text, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[UUID]
    resource_ids: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))


class _OrganizationRow:
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    version: Mapped[int]
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    properties: Mapped[JsonObject] = mapped_column("metadata", JSON)


class CollectionRow(_OrganizationRow, Base):
    __tablename__ = "collections"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_collections_workspace_id"),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_collections_creator",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "parent_collection_id"],
            ["collections.workspace_id", "collections.id"],
            name="fk_collections_parent",
        ),
        CheckConstraint("version >= 1", name="ck_collections_version"),
        CheckConstraint(
            "parent_collection_id IS NULL OR parent_collection_id <> id",
            name="ck_collections_no_self_parent",
        ),
        CheckConstraint(
            "start_at IS NULL OR end_at IS NULL OR start_at <= end_at",
            name="ck_collections_time_window",
        ),
        CheckConstraint(
            "kind IN ('list', 'portfolio', 'iteration', 'release', 'category')",
            name="ck_collections_kind",
        ),
        Index("ix_collections_scope_created", "workspace_id", "created_at", "id"),
        Index(
            "ix_collections_parent_name",
            "workspace_id",
            "parent_collection_id",
            "name",
            "id",
        ),
        Index("ix_collections_scope_kind", "workspace_id", "kind"),
    )
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    parent_collection_id: Mapped[UUID | None]
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def to_domain(self) -> Collection:
        return Collection(
            id=self.id,
            workspace_id=self.workspace_id,
            name=Title(self.name),
            description=self.description,
            kind=CollectionKind(self.kind),
            parent_collection_id=self.parent_collection_id,
            start_at=optional_stored_utc(self.start_at),
            end_at=optional_stored_utc(self.end_at),
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            version=self.version,
            archived_at=optional_stored_utc(self.archived_at),
            deleted_at=optional_stored_utc(self.deleted_at),
            metadata=self.properties,
        )


class MembershipRow(_OrganizationRow, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_memberships_workspace_id"),
        UniqueConstraint(
            "workspace_id", "collection_id", "work_item_id", name="uq_memberships_pair"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_memberships_creator",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "collection_id"],
            ["collections.workspace_id", "collections.id"],
            name="fk_memberships_collection",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_memberships_work_item",
        ),
        CheckConstraint("version >= 1", name="ck_memberships_version"),
        Index(
            "ix_memberships_collection_position",
            "workspace_id",
            "collection_id",
            "position",
            "id",
        ),
        Index(
            "ix_memberships_work_item", "workspace_id", "work_item_id", "collection_id"
        ),
    )
    collection_id: Mapped[UUID]
    work_item_id: Mapped[UUID]
    position: Mapped[str] = mapped_column(Text)

    def to_domain(self) -> Membership:
        return Membership(
            id=self.id,
            workspace_id=self.workspace_id,
            collection_id=self.collection_id,
            work_item_id=self.work_item_id,
            position=self.position,
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            version=self.version,
            archived_at=optional_stored_utc(self.archived_at),
            deleted_at=optional_stored_utc(self.deleted_at),
            metadata=self.properties,
        )


class RelationshipRow(Base):
    __tablename__ = "intake_relationships"
    __table_args__ = (
        *(
            ForeignKeyConstraint(
                ["workspace_id", f"{end}_{kind}_id"],
                [f"{table}.workspace_id", f"{table}.id"],
                name=f"fk_relationship_{end}_{kind}",
            )
            for end in ("source", "target")
            for kind, table in (
                ("work_item", "work_items"),
                ("knowledge_record", "knowledge_records"),
            )
        ),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_intake_relationship_creator",
        ),
        CheckConstraint(
            "source_kind <> target_kind OR source_id <> target_id",
            name="ck_intake_relationship_no_self",
        ),
        CheckConstraint(
            "(source_kind = 'work_item' AND target_kind = 'work_item' AND kind IN "
            "('relates_to','depends_on','duplicates','supersedes','contributes_to'))"
            " OR (source_kind = 'knowledge_record' "
            "AND target_kind = 'work_item' "
            "AND kind IN ('documents','informs','produced_by',"
            "'applies_to','relates_to'))"
            " OR (source_kind = 'knowledge_record' "
            "AND target_kind = 'knowledge_record' "
            "AND kind IN ('relates_to','supersedes'))",
            name="ck_intake_relationship_kind",
        ),
        CheckConstraint("version >= 1", name="ck_intake_relationship_version"),
        CheckConstraint(
            "kind <> 'relates_to' OR source_kind < target_kind "
            "OR (source_kind = target_kind AND source_id < target_id)",
            name="ck_relationship_symmetric_order",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_relationship_workspace_id"),
        Index(
            "uq_active_relationship_pair",
            "workspace_id",
            "kind",
            "source_kind",
            "source_id",
            "target_kind",
            "target_id",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_intake_relationship_source",
            "workspace_id",
            "kind",
            "source_id",
            "deleted_at",
        ),
        Index(
            "ix_intake_relationship_target",
            "workspace_id",
            "kind",
            "target_id",
            "deleted_at",
        ),
        Index(
            "uq_intake_active_duplicate",
            "workspace_id",
            "source_id",
            unique=True,
            sqlite_where=text("kind = 'duplicates' AND deleted_at IS NULL"),
        ),
        Index(
            "uq_intake_active_successor",
            "workspace_id",
            "target_kind",
            "target_id",
            unique=True,
            sqlite_where=text("kind = 'supersedes' AND deleted_at IS NULL"),
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    source_id: Mapped[UUID]
    target_id: Mapped[UUID]
    source_kind: Mapped[str] = mapped_column(Text, server_default="work_item")
    target_kind: Mapped[str] = mapped_column(Text, server_default="work_item")
    source_work_item_id: Mapped[UUID | None] = mapped_column(
        Computed("CASE WHEN source_kind = 'work_item' THEN source_id END")
    )
    target_work_item_id: Mapped[UUID | None] = mapped_column(
        Computed("CASE WHEN target_kind = 'work_item' THEN target_id END")
    )
    source_knowledge_record_id: Mapped[UUID | None] = mapped_column(
        Computed("CASE WHEN source_kind = 'knowledge_record' THEN source_id END")
    )
    target_knowledge_record_id: Mapped[UUID | None] = mapped_column(
        Computed("CASE WHEN target_kind = 'knowledge_record' THEN target_id END")
    )
    kind: Mapped[str] = mapped_column(Text)
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    description: Mapped[str] = mapped_column(Text, server_default="")
    properties: Mapped[JsonObject] = mapped_column(
        "metadata", JSON, server_default="{}"
    )
    reason: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int]
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def to_domain(self) -> Relationship:
        return Relationship(
            id=self.id,
            workspace_id=self.workspace_id,
            kind=RelationshipKind(self.kind),
            source=ResourceRef(ResourceKind(self.source_kind), self.source_id),
            target=ResourceRef(ResourceKind(self.target_kind), self.target_id),
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            description=self.description,
            metadata=self.properties,
            reason=self.reason,
            version=self.version,
            deleted_at=optional_stored_utc(self.deleted_at),
        )


class WorkBlockerRow(Base):
    __tablename__ = "work_blockers"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_work_blocker_workspace_id"),
        ForeignKeyConstraint(
            ["workspace_id", "work_item_id"],
            ["work_items.workspace_id", "work_items.id"],
            name="fk_work_blocker_item",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_work_blocker_creator",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "resolved_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_work_blocker_resolver",
        ),
        CheckConstraint("version >= 1", name="ck_work_blocker_version"),
        CheckConstraint("length(trim(title)) > 0", name="ck_work_blocker_title"),
        CheckConstraint(
            "(resolved_at IS NULL AND resolved_by IS NULL "
            "AND resolution_reason IS NULL) "
            "OR (resolved_at IS NOT NULL AND resolved_by IS NOT NULL)",
            name="ck_work_blocker_resolution",
        ),
        Index(
            "ix_work_blockers_scope_item", "workspace_id", "work_item_id", "resolved_at"
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    work_item_id: Mapped[UUID]
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    blocker_references: Mapped[list[object]] = mapped_column("references", JSON)
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[UUID | None]
    resolution_reason: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int]

    def to_domain(self) -> WorkBlocker:
        return WorkBlocker(
            id=self.id,
            workspace_id=self.workspace_id,
            work_item_id=self.work_item_id,
            title=Title(self.title),
            description=self.description,
            references=to_references(
                _REFERENCES.validate_python(self.blocker_references)
            ),
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            resolved_at=optional_stored_utc(self.resolved_at),
            resolved_by=self.resolved_by,
            resolution_reason=self.resolution_reason,
            version=self.version,
        )


class WorkspaceLifecycleRow(Base):
    __tablename__ = "workspace_lifecycle"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('flexible', 'restricted')", name="ck_workspace_transition_mode"
        ),
        *(
            ForeignKeyConstraint(
                ["workspace_id", f"{role}_status_id"],
                ["status_definitions.workspace_id", "status_definitions.id"],
                name=f"fk_lifecycle_{role}",
            )
            for role in (
                "start",
                "pause",
                "resume",
                "completion",
                "cancellation",
                "reopen",
            )
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspace_defaults.workspace_id"), primary_key=True
    )
    mode: Mapped[str] = mapped_column(Text)
    start_status_id: Mapped[UUID]
    pause_status_id: Mapped[UUID]
    resume_status_id: Mapped[UUID]
    completion_status_id: Mapped[UUID]
    cancellation_status_id: Mapped[UUID]
    reopen_status_id: Mapped[UUID]

    def to_domain(self, initial_status: UUID, version: int) -> LifecycleConfiguration:
        return LifecycleConfiguration(
            self.workspace_id,
            TransitionMode(self.mode),
            LifecycleDefaults(
                initial_status_id=initial_status,
                start_status_id=self.start_status_id,
                pause_status_id=self.pause_status_id,
                resume_status_id=self.resume_status_id,
                completion_status_id=self.completion_status_id,
                cancellation_status_id=self.cancellation_status_id,
                reopen_status_id=self.reopen_status_id,
            ),
            version,
        )


class StatusTransitionRow(Base):
    __tablename__ = "status_transitions"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "id", name="uq_status_transitions_workspace_id"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "from_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_status_transition_source",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "to_status_id"],
            ["status_definitions.workspace_id", "status_definitions.id"],
            name="fk_status_transition_destination",
        ),
        CheckConstraint(
            "from_status_id <> to_status_id", name="ck_status_transition_no_self"
        ),
        CheckConstraint(
            "version >= 1 AND (removed_at IS NULL OR NOT active)",
            name="ck_status_transition_state",
        ),
        Index("ix_status_transition_scope_source", "workspace_id", "from_status_id"),
        Index("ix_status_transition_scope_destination", "workspace_id", "to_status_id"),
        Index(
            "uq_active_status_transition",
            "workspace_id",
            "from_status_id",
            "to_status_id",
            unique=True,
            sqlite_where=text("active = 1 AND removed_at IS NULL"),
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    from_status_id: Mapped[UUID]
    to_status_id: Mapped[UUID]
    name: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    active: Mapped[bool]
    reason_required: Mapped[bool]
    version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def to_domain(self) -> StatusTransition:
        return StatusTransition(
            id=self.id,
            workspace_id=self.workspace_id,
            from_status_id=self.from_status_id,
            to_status_id=self.to_status_id,
            name=self.name,
            description=self.description,
            active=self.active,
            reason_required=self.reason_required,
            version=self.version,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            removed_at=optional_stored_utc(self.removed_at),
        )
