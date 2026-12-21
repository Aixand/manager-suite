from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from work_manager.application.knowledge.validation import to_knowledge_details
from work_manager.application.validation import (
    ExternalReferenceInput,
    ProvenanceInput,
    to_provenance,
    to_references,
)
from work_manager.core.knowledge import (
    AssumptionAssessment,
    AssumptionDetails,
    DecisionDetails,
    DecisionRevision,
    DecisionStatus,
    KnowledgeKind,
    KnowledgeRecord,
    KnowledgeScope,
    RiskDetails,
    RiskStatus,
    ScopeKind,
)
from work_manager.core.shared import Title
from work_manager.persistence.models import Base, optional_stored_utc, stored_utc

if TYPE_CHECKING:
    from work_manager.core.shared import JsonObject
else:
    JsonObject = dict[str, object]

_REFERENCE = TypeAdapter(ExternalReferenceInput)
_REFERENCES = TypeAdapter(list[ExternalReferenceInput])
_PROVENANCE = TypeAdapter(ProvenanceInput)

SCOPE_SQL = """(
    (scope_kind = 'workspace' AND work_item_id IS NULL AND collection_id IS NULL
        AND external_scope IS NULL)
    OR (scope_kind = 'work_item' AND work_item_id IS NOT NULL AND collection_id IS NULL
        AND external_scope IS NULL)
    OR (scope_kind = 'collection' AND collection_id IS NOT NULL
        AND work_item_id IS NULL AND external_scope IS NULL)
    OR (scope_kind = 'external_resource' AND work_item_id IS NULL
        AND collection_id IS NULL AND external_scope IS NOT NULL)
)"""

STATE_SQL = """(
    (kind = 'decision' AND decision_type IS NOT NULL AND decision_status IS NOT NULL)
    OR (kind <> 'decision' AND decision_type IS NULL AND decision_status IS NULL)
) AND ((kind = 'assumption') = (assessment IS NOT NULL))
  AND ((kind = 'risk') = (risk_status IS NOT NULL))"""

ACCEPTANCE_SQL = """(
    (accepted_content_revision IS NULL AND accepted_by IS NULL AND accepted_at IS NULL)
    OR (accepted_content_revision IS NOT NULL AND accepted_by IS NOT NULL
        AND accepted_at IS NOT NULL AND accepted_content_revision = content_revision)
) AND ((COALESCE(decision_status, '') IN ('accepted', 'superseded')) =
    (accepted_content_revision IS NOT NULL))"""

REJECTION_SQL = """(
    (rejected_at IS NULL AND rejected_by IS NULL AND rejection_reason IS NULL)
    OR (rejected_at IS NOT NULL AND rejected_by IS NOT NULL
        AND rejection_reason IS NOT NULL AND length(trim(rejection_reason)) > 0)
) AND ((COALESCE(decision_status, '') = 'rejected') = (rejected_by IS NOT NULL))"""

ASSESSMENT_SQL = """(
    (assessed_at IS NULL AND assessed_by IS NULL AND assessment_reason IS NULL)
    OR (assessment IS NOT NULL AND assessed_at IS NOT NULL AND assessed_by IS NOT NULL)
) AND (COALESCE(assessment, '') <> 'contradicted'
    OR (assessment_reason IS NOT NULL AND length(trim(assessment_reason)) > 0))"""


class KnowledgeRow(Base):
    __tablename__ = "knowledge_records"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_knowledge_workspace_id"),
        *(
            ForeignKeyConstraint(
                ["workspace_id", column],
                [f"{target}.workspace_id", f"{target}.id"],
                name=f"fk_knowledge_{column}",
            )
            for column, target in (
                ("work_item_id", "work_items"),
                ("collection_id", "collections"),
                ("source_work_item_id", "work_items"),
                ("source_actor_id", "actors"),
                ("source_knowledge_record_id", "knowledge_records"),
                ("created_by", "actors"),
                ("accepted_by", "actors"),
                ("rejected_by", "actors"),
                ("assessed_by", "actors"),
            )
        ),
        ForeignKeyConstraint(
            ["workspace_id", "id", "accepted_content_revision"],
            [
                "decision_revisions.workspace_id",
                "decision_revisions.record_id",
                "decision_revisions.content_revision",
            ],
            name="fk_knowledge_accepted_revision",
            use_alter=True,
        ),
        CheckConstraint(
            "kind IN ('decision','document','finding','assumption','risk','note')",
            name="ck_knowledge_kind",
        ),
        CheckConstraint("length(trim(title)) > 0", name="ck_knowledge_title"),
        CheckConstraint(
            "version >= content_revision AND content_revision >= 1",
            name="ck_knowledge_versions",
        ),
        CheckConstraint(SCOPE_SQL, name="ck_knowledge_scope"),
        CheckConstraint(STATE_SQL, name="ck_knowledge_state"),
        CheckConstraint(ACCEPTANCE_SQL, name="ck_knowledge_acceptance"),
        CheckConstraint(REJECTION_SQL, name="ck_knowledge_rejection"),
        CheckConstraint(ASSESSMENT_SQL, name="ck_knowledge_assessment"),
        CheckConstraint(
            "decision_type IN ('architecture','technical','product','design',"
            "'operational','scope','process','business','general')",
            name="ck_knowledge_decision_type",
        ),
        CheckConstraint(
            "decision_status IN ('proposed','accepted','rejected','superseded')",
            name="ck_knowledge_decision_status",
        ),
        CheckConstraint(
            "assessment IN ('unassessed','supported','contradicted')",
            name="ck_knowledge_assessment_value",
        ),
        CheckConstraint(
            "risk_status IN ('identified','monitoring','mitigated',"
            "'accepted','closed')",
            name="ck_knowledge_risk_status",
        ),
        CheckConstraint(
            "accepted_content_revision IS NULL OR deleted_at IS NULL",
            name="ck_knowledge_adopted_visibility",
        ),
        Index("ix_knowledge_scope_kind", "workspace_id", "kind"),
        Index(
            "ix_knowledge_scope_work",
            "workspace_id",
            "scope_kind",
            "work_item_id",
        ),
        Index(
            "ix_knowledge_scope_collection",
            "workspace_id",
            "scope_kind",
            "collection_id",
        ),
        Index("ix_knowledge_scope_decision_type", "workspace_id", "decision_type"),
        Index("ix_knowledge_scope_decision_status", "workspace_id", "decision_status"),
        Index("ix_knowledge_scope_creator", "workspace_id", "created_by"),
        Index("ix_knowledge_scope_source_work", "workspace_id", "source_work_item_id"),
        Index("ix_knowledge_scope_created", "workspace_id", "created_at", "id"),
        Index("ix_knowledge_scope_updated", "workspace_id", "updated_at", "id"),
        Index("ix_knowledge_scope_assessment", "workspace_id", "assessment"),
        Index("ix_knowledge_scope_risk_status", "workspace_id", "risk_status"),
        Index("ix_knowledge_scope_review", "workspace_id", "review_at"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"))
    kind: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column("body", Text)
    summary: Mapped[str] = mapped_column(Text)
    scope_kind: Mapped[str] = mapped_column(Text)
    work_item_id: Mapped[UUID | None]
    collection_id: Mapped[UUID | None]
    external_scope: Mapped[JsonObject | None] = mapped_column(JSON(none_as_null=True))
    details: Mapped[JsonObject] = mapped_column(JSON)
    references: Mapped[list[object]] = mapped_column(JSON)
    properties: Mapped[JsonObject] = mapped_column("metadata", JSON)
    provenance: Mapped[JsonObject] = mapped_column(JSON)
    source_work_item_id: Mapped[UUID | None]
    source_actor_id: Mapped[UUID | None]
    source_knowledge_record_id: Mapped[UUID | None]
    decision_type: Mapped[str | None] = mapped_column(Text)
    decision_status: Mapped[str | None] = mapped_column(Text)
    accepted_by: Mapped[UUID | None]
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_content_revision: Mapped[int | None]
    rejected_by: Mapped[UUID | None]
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    assessment: Mapped[str | None] = mapped_column(Text)
    assessed_by: Mapped[UUID | None]
    assessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    assessment_reason: Mapped[str | None] = mapped_column(Text)
    review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    risk_status: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int]
    content_revision: Mapped[int]

    def to_domain(self) -> KnowledgeRecord:
        kind = KnowledgeKind(self.kind)
        payload = dict(self.details)
        if self.decision_type is not None:
            payload["decision_type"] = self.decision_type
        if self.review_at is not None:
            payload["review_at"] = stored_utc(self.review_at).isoformat()
        details = to_knowledge_details(kind, payload)
        if isinstance(details, DecisionDetails):
            details = replace(
                details,
                status=DecisionStatus(self.decision_status),
                accepted_by=self.accepted_by,
                accepted_at=optional_stored_utc(self.accepted_at),
                accepted_content_revision=self.accepted_content_revision,
                rejected_by=self.rejected_by,
                rejected_at=optional_stored_utc(self.rejected_at),
                rejection_reason=self.rejection_reason,
            )
        elif isinstance(details, AssumptionDetails):
            details = replace(
                details,
                assessment=AssumptionAssessment(self.assessment),
                assessed_by=self.assessed_by,
                assessed_at=optional_stored_utc(self.assessed_at),
                assessment_reason=self.assessment_reason,
            )
        elif isinstance(details, RiskDetails):
            details = replace(details, status=RiskStatus(self.risk_status))
        return KnowledgeRecord(
            id=self.id,
            workspace_id=self.workspace_id,
            kind=kind,
            title=Title(self.title),
            content=self.content,
            summary=self.summary,
            scope=KnowledgeScope(
                ScopeKind(self.scope_kind),
                self.work_item_id or self.collection_id,
                to_references([_REFERENCE.validate_python(self.external_scope)])[0]
                if self.external_scope is not None
                else None,
            ),
            details=details,
            metadata=self.properties,
            references=to_references(_REFERENCES.validate_python(self.references)),
            provenance=to_provenance(_PROVENANCE.validate_python(self.provenance)),
            created_by=self.created_by,
            created_at=stored_utc(self.created_at),
            updated_at=stored_utc(self.updated_at),
            archived_at=optional_stored_utc(self.archived_at),
            deleted_at=optional_stored_utc(self.deleted_at),
            version=self.version,
            content_revision=self.content_revision,
        )


class DecisionRevisionRow(Base):
    __tablename__ = "decision_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "record_id"],
            ["knowledge_records.workspace_id", "knowledge_records.id"],
            name="fk_decision_revision_record",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "recorded_by"],
            ["actors.workspace_id", "actors.id"],
            name="fk_decision_revision_actor",
        ),
        CheckConstraint("content_revision >= 1", name="ck_decision_revision_number"),
    )
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    record_id: Mapped[UUID] = mapped_column(primary_key=True)
    content_revision: Mapped[int] = mapped_column(primary_key=True)
    snapshot: Mapped[JsonObject] = mapped_column(JSON)
    recorded_by: Mapped[UUID]
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)

    def to_domain(self) -> DecisionRevision:
        return DecisionRevision(
            self.workspace_id,
            self.record_id,
            self.content_revision,
            self.recorded_by,
            stored_utc(self.recorded_at),
            self.snapshot,
            self.reason,
        )
