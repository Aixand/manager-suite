from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    LargeBinary,
    Select,
    and_,
    exists,
    func,
    or_,
    select,
    tuple_,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.queries import HistoryQuery
from work_manager.application.queries import Page, SortDirection
from work_manager.core.documents import timestamp
from work_manager.core.history import (
    SNAPSHOT_SCHEMA_VERSION,
    HistoryIntegrity,
    Revision,
    RevisionKind,
    Snapshot,
    read_field_changes,
)
from work_manager.core.history_documents import snapshot_for
from work_manager.core.history_links import (
    HistoryLink,
    HistoryRelation,
    RecordedDocument,
    document_links,
)
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import CriterionAssessment
from work_manager.core.productivity import PRODUCTIVITY_KINDS
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
)
from work_manager.persistence.history_audit import audit_history
from work_manager.persistence.history_models import HistoryOperationRow, RevisionRow
from work_manager.persistence.history_writes import HistoryWrites
from work_manager.persistence.knowledge_models import DecisionRevisionRow, KnowledgeRow
from work_manager.persistence.models import (
    ActivityRow,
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
    AcceptanceRow,
    AssessmentRow,
    CriterionRow,
    EvidenceRow,
    WorkResultRow,
)
from work_manager.persistence.outcomes import OutcomeRepository
from work_manager.persistence.productivity import ProductivityRepository
from work_manager.persistence.shared import fetch_page

_MUTABLE_ROWS = {
    ResourceKind.WORK_ITEM: WorkItemRow,
    ResourceKind.COLLECTION: CollectionRow,
    ResourceKind.MEMBERSHIP: MembershipRow,
    ResourceKind.ACTOR: ActorRow,
    ResourceKind.ASSIGNMENT: AssignmentRow,
    ResourceKind.RELATIONSHIP: RelationshipRow,
    ResourceKind.STATUS_DEFINITION: StatusRow,
    ResourceKind.STATUS_TRANSITION: StatusTransitionRow,
    ResourceKind.KNOWLEDGE_RECORD: KnowledgeRow,
    ResourceKind.ACCEPTANCE_CRITERION: CriterionRow,
    ResourceKind.WORK_BLOCKER: WorkBlockerRow,
    ResourceKind.EVIDENCE: EvidenceRow,
}

_LEGACY_CORRECTIONS = (
    ActivityType.WORK_ITEM_ACTUAL_EFFORT_CORRECTED,
    ActivityType.WORK_ITEM_PROGRESS_CORRECTED,
    ActivityType.DECISION_CORRECTED,
    ActivityType.EVIDENCE_INVALIDATED,
    ActivityType.WORK_RESULT_SUPERSEDED,
    ActivityType.OUTCOME_ACCEPTANCE_WITHDRAWN,
)


def _select_revision(scope: UUID, target: ResourceRef | None) -> Select[RevisionRow]:
    query = select(RevisionRow).where(RevisionRow.workspace_id == scope)
    if target is not None:
        query = query.where(
            RevisionRow.target_kind == target.kind.value,
            RevisionRow.target_id == target.id,
        )
    return query


def _time_filters(
    query: HistoryQuery,
    column: ColumnElement[datetime] | InstrumentedAttribute[datetime],
) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = []
    if query.recorded_from is not None:
        clauses.append(column >= query.recorded_from)
    if query.recorded_to is not None:
        clauses.append(column <= query.recorded_to)
    return clauses


def _path_filter(column: ColumnElement[object], path: str) -> ColumnElement[bool]:
    return (column == path) | column.startswith(path + "/", autoescape=True)


@dataclass(slots=True)
class HistoryReads:
    _session: Session
    _writes: HistoryWrites
    _outcomes: OutcomeRepository
    _productivity: ProductivityRepository

    def audit_history(self, scope: UUID, limit: int) -> HistoryIntegrity:
        return audit_history(
            self._session,
            scope,
            limit,
            self._revision_payload,
            self._writes.complete_snapshot,
        )

    def history_storage_bytes(self, scope: UUID) -> tuple[int, int]:
        snapshots, changes = self._session.execute(
            select(
                func.coalesce(
                    func.sum(func.length(sql_cast(RevisionRow.snapshot, LargeBinary))),
                    0,
                ),
                func.coalesce(
                    func.sum(func.length(sql_cast(RevisionRow.changes, LargeBinary))), 0
                ),
            ).where(RevisionRow.workspace_id == scope)
        ).one()
        return int(snapshots), int(changes)

    def history_document(
        self,
        scope: UUID,
        target: ResourceRef,
        at: datetime | None = None,
    ) -> RecordedDocument | None:
        if target.kind is ResourceKind.WORK_RESULT:
            result = self._outcomes.get_work_result(scope, target.id)
            if result is not None and (at is None or result.reported_at <= at):
                return RecordedDocument(
                    target, result.reported_at, outcome_document(result)
                )
            return None
        if target.kind is ResourceKind.OUTCOME_ACCEPTANCE:
            acceptance = self._session.scalar(
                select(AcceptanceRow).where(
                    AcceptanceRow.workspace_id == scope,
                    AcceptanceRow.id == target.id,
                )
            )
            if acceptance is None:
                return None
            decision = acceptance.to_domain()
            if at is None or decision.decided_at <= at:
                return RecordedDocument(
                    target, decision.decided_at, outcome_document(decision)
                )
            return None
        if target.kind in {
            ResourceKind.CRITERION_ASSESSMENT,
            ResourceKind.OUTCOME_ASSESSMENT,
        }:
            assessed = self._outcomes.get_assessment(scope, target.id)
            if assessed is None or (at is not None and assessed.assessed_at > at):
                return None
            kind = (
                ResourceKind.CRITERION_ASSESSMENT
                if isinstance(assessed, CriterionAssessment)
                else ResourceKind.OUTCOME_ASSESSMENT
            )
            if target.kind != kind:
                return None
            return RecordedDocument(
                target, assessed.assessed_at, outcome_document(assessed)
            )
        state = self.history_revision_number(
            scope,
            target,
            RevisionKind.RESOURCE_STATE,
            None,
            as_of=at,
        )
        if target.kind is ResourceKind.EVIDENCE:
            evidence = self._outcomes.get_evidence(scope, target.id)
            if evidence is None or (at is not None and evidence.recorded_at > at):
                return None
            document = outcome_document(evidence)
            if state is None:
                for field in (
                    "version",
                    "status",
                    "state_changed_at",
                    "state_changed_by",
                    "state_reason",
                ):
                    document.pop(field, None)
            else:
                document.update(state.snapshot)
            return RecordedDocument(target, evidence.recorded_at, document)
        return (
            RecordedDocument(target, state.recorded_at, state.snapshot)
            if state is not None
            else None
        )

    def _reverse_history(
        self,
        scope: UUID,
        target: ResourceRef,
        at: datetime | None,
        limit: int,
        structural_only: bool,
    ) -> list[HistoryLink]:
        rules: list[tuple[ResourceKind, str, HistoryRelation]] = []
        if target.kind is ResourceKind.WORK_ITEM:
            rules.append(
                (
                    ResourceKind.WORK_ITEM,
                    "$.parent_id",
                    HistoryRelation.STRUCTURAL_CHILD,
                )
            )
            if not structural_only:
                rules += [
                    (
                        ResourceKind.WORK_ITEM,
                        "$.provenance.source_work_item_id",
                        HistoryRelation.DERIVED_WORK,
                    ),
                    (
                        ResourceKind.KNOWLEDGE_RECORD,
                        "$.provenance.source_work_item_id",
                        HistoryRelation.RELATED_KNOWLEDGE,
                    ),
                    (
                        ResourceKind.KNOWLEDGE_RECORD,
                        "$.scope.resource_id",
                        HistoryRelation.RELATED_KNOWLEDGE,
                    ),
                    (
                        ResourceKind.ACCEPTANCE_CRITERION,
                        "$.work_item_id",
                        HistoryRelation.CRITERION,
                    ),
                    (
                        ResourceKind.ASSIGNMENT,
                        "$.work_item_id",
                        HistoryRelation.ASSIGNMENT,
                    ),
                    (
                        ResourceKind.MEMBERSHIP,
                        "$.work_item_id",
                        HistoryRelation.MEMBERSHIP,
                    ),
                    (
                        ResourceKind.WORK_BLOCKER,
                        "$.work_item_id",
                        HistoryRelation.BLOCKER,
                    ),
                    (ResourceKind.EVIDENCE, "$.work_item_id", HistoryRelation.EVIDENCE),
                ]
        if target.kind is ResourceKind.COLLECTION:
            rules.append(
                (
                    ResourceKind.COLLECTION,
                    "$.parent_collection_id",
                    HistoryRelation.STRUCTURAL_CHILD,
                )
            )
            if not structural_only:
                rules += [
                    (
                        ResourceKind.KNOWLEDGE_RECORD,
                        "$.scope.resource_id",
                        HistoryRelation.RELATED_KNOWLEDGE,
                    ),
                    (
                        ResourceKind.MEMBERSHIP,
                        "$.collection_id",
                        HistoryRelation.COLLECTION_MEMBER,
                    ),
                ]
        if target.kind is ResourceKind.KNOWLEDGE_RECORD and not structural_only:
            rules += [
                (
                    ResourceKind.WORK_ITEM,
                    "$.provenance.source_knowledge_record_id",
                    HistoryRelation.DERIVED_WORK,
                ),
                (
                    ResourceKind.KNOWLEDGE_RECORD,
                    "$.provenance.source_knowledge_record_id",
                    HistoryRelation.RELATED_KNOWLEDGE,
                ),
            ]
        if target.kind is ResourceKind.ACTOR and not structural_only:
            rules.append(
                (ResourceKind.ASSIGNMENT, "$.actor_id", HistoryRelation.ASSIGNMENT)
            )
        if not structural_only:
            rules += [
                (
                    ResourceKind.RELATIONSHIP,
                    "$.source.id",
                    HistoryRelation.RELATIONSHIP,
                ),
                (
                    ResourceKind.RELATIONSHIP,
                    "$.target.id",
                    HistoryRelation.RELATIONSHIP,
                ),
            ]
        if not rules:
            return []
        newest = aliased(RevisionRow)
        later = select(1).where(
            newest.workspace_id == scope,
            newest.target_kind == RevisionRow.target_kind,
            newest.target_id == RevisionRow.target_id,
            newest.revision_kind == RevisionKind.RESOURCE_STATE.value,
            newest.revision_number > RevisionRow.revision_number,
        )
        outer = _select_revision(scope, None).where(
            RevisionRow.revision_kind == RevisionKind.RESOURCE_STATE.value,
            or_(
                *[
                    (RevisionRow.target_kind == kind.value)
                    & (func.json_extract(RevisionRow.snapshot, path) == str(target.id))
                    for kind, path, _ in rules
                ]
            ),
        )
        if at is not None:
            later = later.where(newest.recorded_at <= at)
            outer = outer.where(RevisionRow.recorded_at <= at)
        rows = self._session.scalars(
            outer.where(~later.exists())
            .order_by(RevisionRow.recorded_at.desc(), RevisionRow.sequence.desc())
            .limit(limit),
        )
        linked: list[HistoryLink] = []
        for row in rows:
            kind = ResourceKind(row.target_kind)
            if row.snapshot is None:
                continue
            ref = ResourceRef(kind, row.target_id)
            for clause_kind, path, relationship in rules:
                if clause_kind is not kind:
                    continue
                value = row.snapshot.get(path.split(".")[1])
                for part in path.split(".")[2:]:
                    value = value.get(part) if isinstance(value, dict) else None
                if value == str(target.id):
                    linked.append(HistoryLink(ref, relationship))
        return list(dict.fromkeys(linked))

    def history_neighbors(
        self,
        scope: UUID,
        target: ResourceRef,
        at: datetime | None,
        limit: int,
        *,
        structural_only: bool = False,
    ) -> tuple[HistoryLink, ...]:
        links = self._reverse_history(scope, target, at, limit, structural_only)
        if structural_only:
            return tuple(links[:limit])
        document = self.history_document(scope, target, at)
        if document is not None:
            links.extend(document_links(target, document.snapshot))
        if target.kind is ResourceKind.WORK_ITEM:
            results = select(WorkResultRow.id).where(
                WorkResultRow.workspace_id == scope,
                WorkResultRow.work_item_id == target.id,
            )
            assessments = select(AssessmentRow.id, AssessmentRow.criterion_id).where(
                AssessmentRow.workspace_id == scope,
                AssessmentRow.work_item_id == target.id,
            )
            decisions = select(AcceptanceRow.id).where(
                AcceptanceRow.workspace_id == scope,
                AcceptanceRow.work_item_id == target.id,
            )
            if at is not None:
                results = results.where(WorkResultRow.reported_at <= at)
                assessments = assessments.where(AssessmentRow.assessed_at <= at)
                decisions = decisions.where(AcceptanceRow.decided_at <= at)
            links.extend(
                HistoryLink(
                    ResourceRef(ResourceKind.WORK_RESULT, identifier),
                    HistoryRelation.RESULT,
                )
                for identifier in self._session.scalars(
                    results.order_by(WorkResultRow.sequence.desc()).limit(limit)
                )
            )
            links.extend(
                HistoryLink(
                    ResourceRef(
                        ResourceKind.CRITERION_ASSESSMENT
                        if criterion is not None
                        else ResourceKind.OUTCOME_ASSESSMENT,
                        identifier,
                    ),
                    HistoryRelation.ASSESSMENT,
                )
                for identifier, criterion in self._session.execute(
                    assessments.order_by(
                        AssessmentRow.assessed_at.desc(), AssessmentRow.id
                    ).limit(limit)
                )
            )
            links.extend(
                HistoryLink(
                    ResourceRef(ResourceKind.OUTCOME_ACCEPTANCE, identifier),
                    HistoryRelation.ACCEPTANCE,
                )
                for identifier in self._session.scalars(
                    decisions.order_by(AcceptanceRow.sequence.desc()).limit(limit)
                )
            )
        return tuple(list(dict.fromkeys(links))[:limit])

    def history_current(self, scope: UUID, target: ResourceRef) -> Snapshot | None:
        if target.kind in PRODUCTIVITY_KINDS:
            value = self._productivity.productivity_get(scope, target)
            return value.snapshot() if value is not None else None
        if target.kind is ResourceKind.WORKSPACE:
            workspace = (
                self._session.get(WorkspaceRow, scope) if scope == target.id else None
            )
            return (
                self._writes.complete_snapshot(snapshot_for(workspace.to_domain()))
                if workspace is not None
                else None
            )
        model = _MUTABLE_ROWS.get(target.kind)
        if model is None:
            return None
        row = self._session.scalar(
            select(model).where(model.workspace_id == scope, model.id == target.id)
        )
        if row is None:
            return None
        resource = (
            row.to_domain(()) if isinstance(row, EvidenceRow) else row.to_domain()
        )
        return self._writes.complete_snapshot(snapshot_for(resource))

    def history_target_exists(self, scope: UUID, target: ResourceRef) -> bool:
        if target.kind in PRODUCTIVITY_KINDS:
            return self._productivity.productivity_get(scope, target) is not None
        if target.kind in _MUTABLE_ROWS or target.kind is ResourceKind.WORKSPACE:
            return self.history_current(scope, target) is not None
        if target.kind is ResourceKind.WORK_RESULT:
            return self._outcomes.get_work_result(scope, target.id) is not None
        if target.kind is ResourceKind.OUTCOME_ACCEPTANCE:
            return (
                self._session.scalar(
                    select(AcceptanceRow.id).where(
                        AcceptanceRow.workspace_id == scope,
                        AcceptanceRow.id == target.id,
                    )
                )
                is not None
            )
        assessment = self._outcomes.get_assessment(scope, target.id)
        if assessment is None:
            return False
        if isinstance(assessment, CriterionAssessment):
            return target.kind is ResourceKind.CRITERION_ASSESSMENT
        return target.kind is ResourceKind.OUTCOME_ASSESSMENT

    def _revision_payload(self, row: RevisionRow) -> JsonObject:
        if row.snapshot_schema_version != SNAPSHOT_SCHEMA_VERSION:
            raise WorkManagerError(
                ErrorCode.SNAPSHOT_SCHEMA_UNSUPPORTED,
                "Unsupported historical snapshot schema",
                {"snapshot_schema_version": row.snapshot_schema_version},
            )
        if row.snapshot_source == "inline":
            payload: object = row.snapshot
            if not isinstance(payload, dict):
                raise ValueError("An inline snapshot must be a JSON object")
            return payload
        if row.snapshot_source == "work_baseline":
            baseline = self._outcomes.get_baseline(
                row.workspace_id, row.target_id, row.revision_number
            )
            if baseline is not None:
                return outcome_document(baseline)
        if row.snapshot_source in {"decision_content", "accepted_decision"}:
            content = self._session.get(
                DecisionRevisionRow,
                (row.workspace_id, row.target_id, row.revision_number),
            )
            if content is not None:
                if row.snapshot_source == "accepted_decision":
                    return {
                        "content": content.snapshot,
                        "content_revision": row.revision_number,
                        "accepted_at": timestamp(stored_utc(row.recorded_at)),
                        "accepted_by": str(row.recorded_by)
                        if row.recorded_by
                        else None,
                    }
                return content.snapshot
        raise WorkManagerError(
            ErrorCode.HISTORY_INTEGRITY_ERROR,
            "The revision snapshot is missing",
            {"revision_id": str(row.id)},
        )

    def read_revision(self, row: RevisionRow) -> Revision:
        target = ResourceRef(ResourceKind(row.target_kind), row.target_id)
        snapshot = self._revision_payload(row)
        changes = read_field_changes(row.changes)
        return Revision(
            row.id,
            row.workspace_id,
            target,
            RevisionKind(row.revision_kind),
            row.revision_number,
            row.resource_version,
            row.definition_revision,
            row.content_revision,
            row.snapshot_schema_version,
            snapshot,
            stored_utc(row.recorded_at),
            row.recorded_by,
            row.reason,
            row.correlation_id,
            row.operation_id,
            row.restored_from_revision_id,
            row.backfilled,
            changes,
        )

    def history_revision(self, scope: UUID, identifier: UUID) -> Revision | None:
        row = self._session.scalar(
            _select_revision(scope, None).where(RevisionRow.id == identifier)
        )
        return self.read_revision(row) if row is not None else None

    def history_revisions(
        self,
        scope: UUID,
        target: ResourceRef | None,
        query: HistoryQuery,
        *,
        targets: tuple[ResourceRef, ...] | None = None,
    ) -> Page[Revision]:
        statement = _select_revision(scope, target).where(
            *_time_filters(query, RevisionRow.recorded_at)
        )
        if targets is not None:
            statement = statement.where(
                tuple_(RevisionRow.target_kind, RevisionRow.target_id).in_(
                    [(item.kind.value, item.id) for item in targets]
                )
            )
        columns = (
            (RevisionRow.target_kind, query.resource_kind),
            (RevisionRow.target_id, query.resource_id),
            (RevisionRow.revision_kind, query.revision_kind),
            (RevisionRow.resource_version, query.resource_version),
            (RevisionRow.definition_revision, query.definition_revision),
            (RevisionRow.content_revision, query.content_revision),
            (RevisionRow.recorded_by, query.actor_id),
            (RevisionRow.correlation_id, query.correlation_id),
            (RevisionRow.operation_id, query.operation_id),
            (RevisionRow.restored_from_revision_id, query.restoration_source_id),
        )
        statement = statement.where(
            *(column == value for column, value in columns if value is not None)
        )
        if query.has_reason is not None:
            statement = statement.where(
                RevisionRow.reason.is_not(None)
                if query.has_reason
                else RevisionRow.reason.is_(None)
            )
        if query.restorations:
            statement = statement.where(
                RevisionRow.restored_from_revision_id.is_not(None)
            )
        if (
            query.event_type is not None
            or query.source_actor_id is not None
            or query.correction is not None
        ):
            event = (
                select(1)
                .select_from(ActivityRow)
                .where(
                    ActivityRow.workspace_id == scope,
                    ActivityRow.operation_id == RevisionRow.operation_id,
                )
            )
            if query.event_type is not None:
                event = event.where(ActivityRow.event_type == query.event_type.value)
            if query.source_actor_id is not None:
                event = event.where(
                    ActivityRow.source_actor_id == query.source_actor_id
                )
            if query.correction is not None:
                event = event.where(
                    ActivityRow.history_correction.is_(query.correction)
                )
            statement = statement.where(event.exists())
        if query.changed_path is not None:
            change = func.json_each(RevisionRow.changes).table_valued("value")
            statement = statement.where(
                exists(
                    select(1)
                    .select_from(change)
                    .where(
                        _path_filter(
                            func.json_extract(change.c.value, "$.path"),
                            query.changed_path,
                        )
                    )
                )
            )
        order = (RevisionRow.recorded_at, RevisionRow.sequence)
        return fetch_page(
            self._session,
            statement.order_by(
                *(
                    a.asc() if query.direction is SortDirection.ASC else a.desc()
                    for a in order
                )
            ),
            query,
            self.read_revision,
        )

    def history_revision_number(
        self,
        scope: UUID,
        target: ResourceRef,
        kind: RevisionKind,
        number: int | None,
        *,
        before: int | None = None,
        as_of: datetime | None = None,
        first: bool = False,
    ) -> Revision | None:
        statement = _select_revision(scope, target).where(
            RevisionRow.revision_kind == kind.value
        )
        if number is not None:
            statement = statement.where(RevisionRow.revision_number == number)
        if before is not None:
            statement = statement.where(RevisionRow.revision_number < before)
        if as_of is not None:
            statement = statement.where(RevisionRow.recorded_at <= as_of).order_by(
                RevisionRow.recorded_at.desc(), RevisionRow.sequence.desc()
            )
        else:
            statement = statement.order_by(
                RevisionRow.revision_number.asc()
                if first
                else RevisionRow.revision_number.desc()
            )
        row = self._session.scalar(statement.limit(1))
        return self.read_revision(row) if row is not None else None

    def history_activity(
        self,
        scope: UUID,
        query: HistoryQuery,
        targets: tuple[ResourceRef, ...] | None = None,
        *,
        touched: bool = False,
        participant: UUID | None = None,
        occurred_order: bool = False,
    ) -> Page[ActivityEvent]:
        recorded = func.coalesce(ActivityRow.recorded_at, ActivityRow.occurred_at)
        statement = (
            select(ActivityRow)
            .outerjoin(
                HistoryOperationRow, HistoryOperationRow.id == ActivityRow.operation_id
            )
            .where(ActivityRow.workspace_id == scope, *_time_filters(query, recorded))
        )
        if targets is not None:
            direct = tuple_(ActivityRow.target_kind, ActivityRow.target_id)
            matches = direct.in_([(item.kind.value, item.id) for item in targets])
            if touched:
                transition = func.json_each(
                    ActivityRow.history_details, "$.revisions"
                ).table_valued("value")
                related = tuple_(
                    func.json_extract(transition.c.value, "$.target.kind"),
                    func.json_extract(transition.c.value, "$.target.id"),
                )
                matches |= exists(
                    select(1)
                    .select_from(transition)
                    .where(
                        related.in_(
                            [(item.kind.value, str(item.id)) for item in targets]
                        )
                    )
                )
            if participant is not None:
                matches |= ActivityRow.actor_id == participant
            statement = statement.where(matches)
        columns = (
            (ActivityRow.target_kind, query.resource_kind),
            (ActivityRow.target_id, query.resource_id),
            (ActivityRow.event_type, query.event_type),
            (ActivityRow.actor_id, query.actor_id),
            (ActivityRow.source_actor_id, query.source_actor_id),
            (ActivityRow.correlation_id, query.correlation_id),
            (ActivityRow.operation_id, query.operation_id),
            (ActivityRow.restored_from_revision_id, query.restoration_source_id),
        )
        statement = statement.where(
            *(column == value for column, value in columns if value is not None)
        )
        if query.has_reason is not None:
            statement = statement.where(
                ActivityRow.reason.is_not(None)
                if query.has_reason
                else ActivityRow.reason.is_(None)
            )
        if query.correction is not None:
            is_correction = func.coalesce(
                ActivityRow.history_correction,
                ActivityRow.event_type.in_(_LEGACY_CORRECTIONS),
            )
            statement = statement.where(is_correction == query.correction)
        if query.restorations:
            statement = statement.where(
                ActivityRow.restored_from_revision_id.is_not(None)
            )
        if query.changed_path is not None:
            change = func.json_each(
                ActivityRow.history_details, "$.field_changes"
            ).table_valued("value")
            legacy = func.json_each(ActivityRow.changes).table_valued("key")
            legacy_path = "/" + func.replace(
                func.replace(legacy.c.key, "~", "~0"), "/", "~1"
            )
            statement = statement.where(
                exists(
                    select(1)
                    .select_from(change)
                    .where(
                        _path_filter(
                            func.json_extract(change.c.value, "$.path"),
                            query.changed_path,
                        )
                    )
                )
                | (
                    ActivityRow.history_details.is_(None)
                    & exists(
                        select(1)
                        .select_from(legacy)
                        .where(_path_filter(legacy_path, query.changed_path))
                    )
                )
            )
        if query.revision_kind is not None:
            revisions = (
                select(1)
                .select_from(RevisionRow)
                .where(
                    RevisionRow.workspace_id == scope,
                    RevisionRow.operation_id == ActivityRow.operation_id,
                    RevisionRow.target_id == ActivityRow.target_id,
                    RevisionRow.target_kind == ActivityRow.target_kind,
                    RevisionRow.revision_kind == query.revision_kind.value,
                )
            )
            statement = statement.where(revisions.exists())
        version_filters = tuple(
            (stored, activity, number)
            for stored, activity, number in (
                ("after", "version", query.resource_version),
                ("definition_after", "definition_revision", query.definition_revision),
                ("content_after", "content_revision", query.content_revision),
            )
            if number is not None
        )
        if version_filters:
            changes = func.json_each(
                ActivityRow.history_details, "$.revisions"
            ).table_valued("value")
            statement = statement.where(
                exists(
                    select(1)
                    .select_from(changes)
                    .where(
                        *(
                            func.json_extract(changes.c.value, "$." + field) == number
                            for field, _, number in version_filters
                        )
                    )
                )
                | and_(
                    *(
                        func.json_extract(ActivityRow.changes, "$." + field + ".after")
                        == number
                        for _, field, number in version_filters
                    )
                )
            )
        order = (
            ActivityRow.occurred_at if occurred_order else recorded,
            HistoryOperationRow.sequence,
            ActivityRow.operation_index,
            ActivityRow.id,
        )
        return fetch_page(
            self._session,
            statement.order_by(
                *(
                    a.asc() if query.direction is SortDirection.ASC else a.desc()
                    for a in order
                )
            ),
            query,
            ActivityRow.to_domain,
        )
