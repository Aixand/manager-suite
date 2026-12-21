from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TypeVar, cast
from uuid import UUID

from sqlalchemy import ColumnExpressionArgument, select
from sqlalchemy.orm import Session

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.outputs import export_revision
from work_manager.application.knowledge.outputs import export_decision_revision
from work_manager.application.outputs import (
    activity_document,
    export_lifecycle_configuration,
    export_relationship,
)
from work_manager.core.documents import (
    actor_document,
    assignment_document,
    collection_document,
    membership_document,
    status_document,
    timestamp,
    transition_document,
    work_blocker_document,
    work_item_document,
    workspace_document,
)
from work_manager.core.events import DomainEvent
from work_manager.core.history import RevisionKind
from work_manager.core.history_documents import snapshot_for
from work_manager.core.knowledge import DecisionRevision, KnowledgeKind, KnowledgeRecord
from work_manager.core.knowledge_documents import knowledge_content, knowledge_document
from work_manager.core.labels import label_document, label_link_document
from work_manager.core.outcome_documents import outcome_document, structured_document
from work_manager.core.outcomes import (
    BaselineCriterion,
    WorkDefinition,
    WorkDefinitionBaseline,
)
from work_manager.core.shared import JsonObject
from work_manager.core.work import WorkItem
from work_manager.persistence.discovery_models import LabelLinkRow, LabelRow
from work_manager.persistence.event_models import ImportReceiptRow
from work_manager.persistence.history_models import HistoryOperationRow, RevisionRow
from work_manager.persistence.history_reads import HistoryReads
from work_manager.persistence.history_seed import resources_at_upgrade
from work_manager.persistence.history_writes import HistoryWrites, Recording
from work_manager.persistence.knowledge import KnowledgeRepository
from work_manager.persistence.knowledge_models import DecisionRevisionRow, KnowledgeRow
from work_manager.persistence.lifecycle import LifecycleRepository
from work_manager.persistence.models import (
    ActivityRow,
    ActorRow,
    AssignmentRow,
    Base,
    CollectionRow,
    DefaultsRow,
    ExternalIdentityRow,
    MembershipRow,
    RelationshipRow,
    StatusRow,
    StatusTransitionRow,
    WorkBlockerRow,
    WorkItemRow,
    WorkspaceRow,
    WorkTypeRow,
    stored_utc,
)
from work_manager.persistence.outcome_models import (
    AcceptanceRow,
    AssessmentRow,
    BaselineRow,
    CriterionRow,
    EvidenceAssociationRow,
    EvidenceRow,
    WorkResultRow,
)
from work_manager.persistence.outcomes import OutcomeRepository
from work_manager.persistence.portability_hydration import (
    hydrate_workspace,
    scoped_identity_collisions,
)
from work_manager.persistence.productivity_models import ProductivityRow

Row = TypeVar("Row", bound=Base)


@dataclass(slots=True)
class PortabilityCatalogRepository:
    _session: Session
    _writes: HistoryWrites
    _reads: HistoryReads
    _outcomes: OutcomeRepository
    _knowledge: KnowledgeRepository
    _lifecycle: LifecycleRepository
    _publish: Callable[[DomainEvent], None]

    def seed_portable_history(
        self,
        scope: UUID,
        actor: UUID,
        at: datetime,
        *,
        independent: bool,
    ) -> None:
        recording = Recording(
            at, actor, "Imported canonical state", backfilled=not independent
        )
        for resource in resources_at_upgrade(self._session, scope):
            snapshot = self._writes.complete_snapshot(snapshot_for(resource))
            if (
                self._writes.last_revision(
                    scope, snapshot.target, RevisionKind.RESOURCE_STATE
                )
                is not None
            ):
                continue
            content = (
                knowledge_content(resource)
                if isinstance(resource, KnowledgeRecord)
                else None
            )
            if (
                independent
                and isinstance(resource, KnowledgeRecord)
                and resource.kind is KnowledgeKind.DECISION
                and content is not None
            ):
                self._knowledge.add_decision_revision(
                    DecisionRevision(scope, resource.id, 1, actor, at, content, None)
                )
            self._writes.write_state(snapshot, content, recording)
            if isinstance(resource, WorkItem) and independent:
                self._outcomes.add_baseline(
                    WorkDefinitionBaseline(
                        scope,
                        resource.id,
                        1,
                        WorkDefinition.from_item(resource),
                        tuple(
                            BaselineCriterion(
                                value.id,
                                value.criterion_revision,
                                value.title,
                                value.description,
                                value.required,
                            )
                            for value in self._outcomes.active_criteria(
                                scope, resource.id
                            )
                        ),
                        at,
                        actor,
                    )
                )
        for row in self._session.scalars(
            select(ProductivityRow).where(ProductivityRow.workspace_id == scope)
        ):
            if row.state == "no_change":
                continue
            value = row.to_domain()
            if (
                self._writes.last_revision(
                    scope, value.target, RevisionKind.RESOURCE_STATE
                )
                is None
            ):
                self._writes.write_state(value.snapshot(), value.payload, recording)
        self._writes.flush_baselines(recording)

    def hydrate_portable_workspace(
        self, resources: dict[str, list[JsonObject]]
    ) -> None:
        hydrate_workspace(self._session, resources)

    def portability_collisions(
        self, scope: UUID, identities: dict[str, tuple[UUID, ...]]
    ) -> frozenset[tuple[str, str]]:
        return scoped_identity_collisions(self._session, scope, identities)

    def add_import_receipt(
        self, scope: UUID, package_id: UUID, event: DomainEvent, result: JsonObject
    ) -> None:
        self._session.add(
            HistoryOperationRow(
                id=event.operation_id,
                workspace_id=scope,
                recorded_at=event.published_at,
            )
        )
        self._session.flush()
        self._session.add(
            ImportReceiptRow(
                operation_id=event.operation_id,
                workspace_id=scope,
                package_id=package_id,
                imported_at=event.published_at,
                result=result,
            )
        )
        self._publish(event)

    def import_receipt(self, scope: UUID, identifier: UUID) -> JsonObject | None:
        return self._session.scalar(
            select(ImportReceiptRow.result).where(
                ImportReceiptRow.workspace_id == scope,
                ImportReceiptRow.operation_id == identifier,
            )
        )

    def portability_catalog(
        self,
        scope: UUID,
        families: frozenset[str],
        maximum: int,
    ) -> dict[str, list[JsonObject]]:
        remaining = maximum
        catalog: dict[str, list[JsonObject]] = {}

        def add(
            name: str,
            model: type[Row],
            predicate: ColumnExpressionArgument[bool],
            order: tuple[ColumnExpressionArgument[object], ...],
            encode: Callable[[Row], JsonObject],
        ) -> None:
            nonlocal remaining
            if name not in families:
                return
            found = list(
                self._session.scalars(
                    select(model).where(predicate).order_by(*order).limit(remaining + 1)
                )
            )
            if len(found) > remaining:
                raise WorkManagerError(
                    ErrorCode.EXPORT_LIMIT_EXCEEDED,
                    "Export inventory exceeds the resource limit",
                )
            remaining -= len(found)
            catalog[name] = [encode(row) for row in found]

        add(
            "workspaces",
            WorkspaceRow,
            WorkspaceRow.id == scope,
            (WorkspaceRow.id,),
            lambda row: workspace_document(row.to_domain()),
        )
        add(
            "actors",
            ActorRow,
            ActorRow.workspace_id == scope,
            (ActorRow.id,),
            lambda row: actor_document(row.to_domain()),
        )
        add(
            "actor_external_identities",
            ExternalIdentityRow,
            ExternalIdentityRow.workspace_id == scope,
            (
                ExternalIdentityRow.actor_id,
                ExternalIdentityRow.namespace,
                ExternalIdentityRow.external_id,
            ),
            lambda row: structured_document(row.to_domain()),
        )
        add(
            "work_types",
            WorkTypeRow,
            WorkTypeRow.workspace_id == scope,
            (WorkTypeRow.id,),
            lambda row: structured_document(row.to_domain()),
        )
        add(
            "statuses",
            StatusRow,
            StatusRow.workspace_id == scope,
            (StatusRow.id,),
            lambda row: status_document(row.to_domain()),
        )
        add(
            "status_transitions",
            StatusTransitionRow,
            StatusTransitionRow.workspace_id == scope,
            (StatusTransitionRow.id,),
            lambda row: transition_document(row.to_domain()),
        )
        if (config := self._lifecycle.get_lifecycle_config(scope)) is not None:
            catalog["lifecycle_configurations"] = [
                cast(JsonObject, export_lifecycle_configuration(config))
            ]
        if (defaults := self._session.get(DefaultsRow, scope)) is not None:
            catalog["workspace_defaults"] = [structured_document(defaults.to_domain())]
        add(
            "work_items",
            WorkItemRow,
            WorkItemRow.workspace_id == scope,
            (WorkItemRow.id,),
            lambda row: work_item_document(row.to_domain()),
        )
        add(
            "collections",
            CollectionRow,
            CollectionRow.workspace_id == scope,
            (CollectionRow.id,),
            lambda row: collection_document(row.to_domain()),
        )
        add(
            "memberships",
            MembershipRow,
            MembershipRow.workspace_id == scope,
            (MembershipRow.id,),
            lambda row: membership_document(row.to_domain()),
        )
        add(
            "relationships",
            RelationshipRow,
            RelationshipRow.workspace_id == scope,
            (RelationshipRow.id,),
            lambda row: cast(JsonObject, export_relationship(row.to_domain())),
        )
        add(
            "work_blockers",
            WorkBlockerRow,
            WorkBlockerRow.workspace_id == scope,
            (WorkBlockerRow.id,),
            lambda row: work_blocker_document(row.to_domain()),
        )
        add(
            "assignments",
            AssignmentRow,
            AssignmentRow.workspace_id == scope,
            (AssignmentRow.id,),
            lambda row: assignment_document(row.to_domain()),
        )
        add(
            "labels",
            LabelRow,
            LabelRow.workspace_id == scope,
            (LabelRow.id,),
            lambda row: label_document(row.to_domain()),
        )
        add(
            "label_links",
            LabelLinkRow,
            LabelLinkRow.workspace_id == scope,
            (LabelLinkRow.id,),
            lambda row: label_link_document(row.to_domain()),
        )
        add(
            "knowledge_records",
            KnowledgeRow,
            KnowledgeRow.workspace_id == scope,
            (KnowledgeRow.id,),
            lambda row: knowledge_document(row.to_domain()),
        )
        add(
            "decision_revisions",
            DecisionRevisionRow,
            DecisionRevisionRow.workspace_id == scope,
            (DecisionRevisionRow.record_id, DecisionRevisionRow.content_revision),
            lambda row: cast(JsonObject, export_decision_revision(row.to_domain())),
        )
        add(
            "acceptance_criteria",
            CriterionRow,
            CriterionRow.workspace_id == scope,
            (CriterionRow.id,),
            lambda row: outcome_document(row.to_domain()),
        )
        add(
            "work_definition_baselines",
            BaselineRow,
            BaselineRow.workspace_id == scope,
            (BaselineRow.work_item_id, BaselineRow.definition_revision),
            lambda row: outcome_document(self._writes.baseline_value(row)),
        )
        add(
            "work_results",
            WorkResultRow,
            WorkResultRow.workspace_id == scope,
            (WorkResultRow.id,),
            lambda row: outcome_document(row.to_domain()),
        )

        def evidence(row: EvidenceRow) -> JsonObject:
            value = self._outcomes.get_evidence(scope, row.id)
            assert value is not None
            return outcome_document(value)

        def association(row: EvidenceAssociationRow) -> JsonObject:
            value = self._outcomes.get_evidence_association(scope, row.id)
            assert value is not None
            return outcome_document(value)

        def assessment(row: AssessmentRow) -> JsonObject:
            value = self._outcomes.get_assessment(scope, row.id)
            assert value is not None
            return outcome_document(value)

        add(
            "evidence",
            EvidenceRow,
            EvidenceRow.workspace_id == scope,
            (EvidenceRow.id,),
            evidence,
        )
        add(
            "evidence_associations",
            EvidenceAssociationRow,
            EvidenceAssociationRow.workspace_id == scope,
            (EvidenceAssociationRow.id,),
            association,
        )
        add(
            "criterion_assessments",
            AssessmentRow,
            (AssessmentRow.workspace_id == scope)
            & AssessmentRow.criterion_id.is_not(None),
            (AssessmentRow.id,),
            assessment,
        )
        add(
            "outcome_assessments",
            AssessmentRow,
            (AssessmentRow.workspace_id == scope)
            & AssessmentRow.criterion_id.is_(None),
            (AssessmentRow.id,),
            assessment,
        )
        add(
            "outcome_acceptances",
            AcceptanceRow,
            AcceptanceRow.workspace_id == scope,
            (AcceptanceRow.id,),
            lambda row: outcome_document(row.to_domain()),
        )
        add(
            "productivity_records",
            ProductivityRow,
            ProductivityRow.workspace_id == scope,
            (ProductivityRow.kind, ProductivityRow.id),
            lambda row: {
                key: value
                for key, value in row.to_domain().snapshot().document.items()
                if key != "archived_at"
            },
        )
        add(
            "history_operations",
            HistoryOperationRow,
            HistoryOperationRow.workspace_id == scope,
            (HistoryOperationRow.sequence,),
            lambda row: {
                "id": str(row.id),
                "workspace_id": str(scope),
                "recorded_at": timestamp(stored_utc(row.recorded_at)),
                "partial": row.partial,
            },
        )
        add(
            "revisions",
            RevisionRow,
            RevisionRow.workspace_id == scope,
            (RevisionRow.sequence,),
            lambda row: cast(
                JsonObject, export_revision(self._reads.read_revision(row))
            ),
        )
        add(
            "activity_events",
            ActivityRow,
            ActivityRow.workspace_id == scope,
            (
                ActivityRow.recorded_at,
                ActivityRow.operation_id,
                ActivityRow.operation_index,
                ActivityRow.id,
            ),
            lambda row: activity_document(row.to_domain()),
        )
        return catalog
