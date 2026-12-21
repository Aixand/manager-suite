from collections.abc import Iterator
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from work_manager.core.history import RevisionKind, diff_documents
from work_manager.core.history_documents import SnapshotResource, snapshot_for
from work_manager.core.knowledge import DecisionDetails, KnowledgeRecord
from work_manager.core.knowledge_documents import knowledge_content
from work_manager.core.shared import ResourceKind, ResourceRef, utc_now
from work_manager.persistence.history_writes import (
    HistoryEntry,
    HistoryWrites,
    Recording,
)
from work_manager.persistence.knowledge_models import DecisionRevisionRow, KnowledgeRow
from work_manager.persistence.models import (
    ActorRow,
    AssignmentRow,
    CollectionRow,
    MembershipRow,
    RelationshipRow,
    StatusRow,
    StatusTransitionRow,
    WorkBlockerRow,
    WorkItemRow,
    WorkspaceRow,
    stored_utc,
)
from work_manager.persistence.outcome_models import (
    BaselineRow,
    CriterionRow,
    EvidenceRow,
)


def resources_at_upgrade(
    session: Session, scope: UUID | None = None
) -> Iterator[SnapshotResource]:
    workspaces = select(WorkspaceRow).order_by(WorkspaceRow.id)
    if scope is not None:
        workspaces = workspaces.where(WorkspaceRow.id == scope)
    for workspace in session.scalars(workspaces):
        yield workspace.to_domain()
    for model in (
        WorkItemRow,
        CollectionRow,
        MembershipRow,
        ActorRow,
        AssignmentRow,
        RelationshipRow,
        StatusRow,
        StatusTransitionRow,
        KnowledgeRow,
        CriterionRow,
        WorkBlockerRow,
    ):
        statement = select(model).order_by(model.id)
        if scope is not None:
            statement = statement.where(model.workspace_id == scope)
        for row in session.scalars(statement).yield_per(100):
            yield row.to_domain()
    evidence_rows = select(EvidenceRow).order_by(EvidenceRow.id)
    if scope is not None:
        evidence_rows = evidence_rows.where(EvidenceRow.workspace_id == scope)
    for evidence in session.scalars(evidence_rows).yield_per(100):
        yield evidence.to_domain(())


class HistorySeed(HistoryWrites):
    def capture(self) -> None:
        at = utc_now()
        self._link_baselines_and_decisions()
        for resource in resources_at_upgrade(self._session):
            snapshot = self.complete_snapshot(snapshot_for(resource))
            content = (
                knowledge_content(resource)
                if isinstance(resource, KnowledgeRecord)
                else None
            )
            self.write_state(snapshot, content, Recording(at, backfilled=True))
            if isinstance(resource, KnowledgeRecord) and isinstance(
                resource.details, DecisionDetails
            ):
                details = resource.details
                if (
                    details.accepted_at is not None
                    and details.accepted_content_revision is not None
                ):
                    self._link_accepted(
                        resource.workspace_id,
                        resource.id,
                        details.accepted_content_revision,
                        details.accepted_at,
                        details.accepted_by,
                    )
        self._session.flush()

    def _link_baselines_and_decisions(self) -> None:
        for row in self._session.scalars(
            select(BaselineRow).order_by(
                BaselineRow.workspace_id,
                BaselineRow.work_item_id,
                BaselineRow.definition_revision,
            )
        ).yield_per(100):
            value = self.baseline_value(row)
            self._write_baseline(
                value,
                None,
                Recording(value.captured_at, actor=value.captured_by, backfilled=True),
            )
        for row in self._session.scalars(
            select(DecisionRevisionRow).order_by(
                DecisionRevisionRow.workspace_id,
                DecisionRevisionRow.record_id,
                DecisionRevisionRow.content_revision,
            )
        ).yield_per(100):
            target = ResourceRef(ResourceKind.KNOWLEDGE_RECORD, row.record_id)
            before = self._knowledge_payload(
                self.last_revision(
                    row.workspace_id, target, RevisionKind.KNOWLEDGE_CONTENT
                )
            )
            self._write_revision(
                HistoryEntry(
                    row.workspace_id,
                    target,
                    RevisionKind.KNOWLEDGE_CONTENT,
                    row.content_revision,
                    None,
                    content=row.content_revision,
                    source="decision_content",
                ),
                Recording(
                    stored_utc(row.recorded_at),
                    row.recorded_by,
                    row.reason,
                    backfilled=True,
                ),
                changes=diff_documents(before, row.snapshot)
                if before is not None
                else (),
            )
        self._session.flush()

    def _link_accepted(
        self, scope: UUID, target: UUID, content: int, at: datetime, actor: UUID | None
    ) -> None:
        self._write_revision(
            HistoryEntry(
                scope,
                ResourceRef(ResourceKind.KNOWLEDGE_RECORD, target),
                RevisionKind.DOMAIN_BASELINE,
                content,
                None,
                content=content,
                source="accepted_decision",
            ),
            Recording(at, actor, backfilled=True),
        )
