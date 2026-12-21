from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import chain
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from work_manager.application.errors import WorkManagerError
from work_manager.core.history import (
    SNAPSHOT_SCHEMA_VERSION,
    HistoryIntegrity,
    HistoryIssue,
    HistoryIssueCode,
    RevisionKind,
    Snapshot,
    read_field_changes,
)
from work_manager.core.history_documents import snapshot_for
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef
from work_manager.persistence.history_models import HistoryOperationRow, RevisionRow
from work_manager.persistence.history_seed import resources_at_upgrade
from work_manager.persistence.models import ActivityRow
from work_manager.persistence.outcome_models import (
    AcceptanceRow,
    AssessmentRow,
    BaselineRow,
    EvidenceRow,
    WorkResultRow,
)
from work_manager.persistence.productivity_models import ProductivityRow


@dataclass(slots=True)
class _Issues:
    limit: int
    examples: list[HistoryIssue] = field(default_factory=list[HistoryIssue])
    errors: int = 0
    gaps: int = 0

    def record(
        self,
        code: HistoryIssueCode,
        target: ResourceRef | None = None,
        revision_id: UUID | None = None,
        *,
        gap: bool = False,
    ) -> None:
        if gap:
            self.gaps += 1
        else:
            self.errors += 1
        if len(self.examples) < self.limit:
            self.examples.append(HistoryIssue(code, target, revision_id, gap))


def _missing_baselines(session: Session, scope: UUID) -> int:
    missing = 0
    for model in (WorkResultRow, EvidenceRow, AssessmentRow, AcceptanceRow):
        baseline = select(BaselineRow.work_item_id).where(
            BaselineRow.workspace_id == scope,
            BaselineRow.work_item_id == model.work_item_id,
            BaselineRow.definition_revision == model.definition_revision,
        )
        missing += (
            session.scalar(
                select(func.count())
                .select_from(model)
                .where(model.workspace_id == scope, ~baseline.exists())
            )
            or 0
        )
    return missing


def audit_history(
    session: Session,
    scope: UUID,
    limit: int,
    read_payload: Callable[[RevisionRow], JsonObject],
    complete_snapshot: Callable[[Snapshot], Snapshot],
) -> HistoryIntegrity:
    notes = _Issues(limit)
    revisions = select(RevisionRow).where(RevisionRow.workspace_id == scope)
    valid_json: ColumnElement[bool] = or_(
        RevisionRow.snapshot.is_(None),
        func.json_valid(RevisionRow.snapshot) == 1,
    ) & (func.json_valid(RevisionRow.changes) == 1)
    invalid = session.execute(
        revisions.with_only_columns(
            RevisionRow.id,
            RevisionRow.target_kind,
            RevisionRow.target_id,
        ).where(~valid_json)
    )
    bad_rows = 0
    for identifier, kind, target_id in invalid:
        bad_rows += 1
        target = (
            ResourceRef(ResourceKind(kind), target_id)
            if kind in ResourceKind._value2member_map_
            else None
        )
        notes.record(HistoryIssueCode.INVALID_SNAPSHOT, target, identifier)
    states: dict[ResourceRef, tuple[RevisionRow, JsonObject | None]] = {}
    prev: dict[tuple[ResourceRef, RevisionKind], int] = {}
    checked = bad_rows
    order = (
        RevisionRow.target_kind,
        RevisionRow.target_id,
        RevisionRow.revision_kind,
        RevisionRow.revision_number,
    )
    for row in session.scalars(revisions.where(valid_json).order_by(*order)).yield_per(
        100
    ):
        checked += 1
        try:
            target = ResourceRef(ResourceKind(row.target_kind), row.target_id)
            kind = RevisionKind(row.revision_kind)
        except ValueError:
            notes.record(HistoryIssueCode.TARGET_MISMATCH, revision_id=row.id)
            continue
        first = (target, kind) not in prev
        prior = prev.get((target, kind))
        if kind is RevisionKind.RESOURCE_STATE and first and row.backfilled:
            notes.record(
                HistoryIssueCode.MISSING_INITIAL_HISTORY, target, row.id, gap=True
            )
        if kind is RevisionKind.RESOURCE_STATE and (
            (prior is not None and row.revision_number != prior + 1)
            or (first and row.revision_number != 1 and not row.backfilled)
            or row.resource_version != row.revision_number
        ):
            notes.record(HistoryIssueCode.INVALID_REVISION_SEQUENCE, target, row.id)
        template_content = (
            kind is RevisionKind.DOMAIN_BASELINE
            and target.kind is ResourceKind.WORK_TEMPLATE
        )
        if template_content or kind in {
            RevisionKind.WORK_DEFINITION,
            RevisionKind.KNOWLEDGE_CONTENT,
        }:
            counter = (
                row.definition_revision
                if kind is RevisionKind.WORK_DEFINITION
                else row.content_revision
            )
            if (
                counter != row.revision_number
                or (
                    prior is not None
                    and not row.backfilled
                    and row.revision_number != prior + 1
                )
                or (first and not row.backfilled and row.revision_number != 1)
            ):
                notes.record(HistoryIssueCode.INVALID_REVISION_SEQUENCE, target, row.id)
        prev[(target, kind)] = row.revision_number
        payload: JsonObject | None = None
        if row.snapshot_schema_version != SNAPSHOT_SCHEMA_VERSION:
            notes.record(HistoryIssueCode.UNSUPPORTED_SNAPSHOT_SCHEMA, target, row.id)
        else:
            try:
                payload = read_payload(row)
                read_field_changes(row.changes)
            except WorkManagerError:
                notes.record(HistoryIssueCode.MISSING_SNAPSHOT_SOURCE, target, row.id)
            except (TypeError, ValueError, KeyError):
                notes.record(HistoryIssueCode.INVALID_SNAPSHOT, target, row.id)
        if kind is RevisionKind.RESOURCE_STATE:
            if payload is not None and (
                payload.get("id") != str(target.id)
                or payload.get("workspace_id", str(scope)) != str(scope)
                or payload.get("version") != row.resource_version
            ):
                notes.record(HistoryIssueCode.INVALID_SNAPSHOT, target, row.id)
            states[target] = row, payload
        if row.operation_id is not None:
            operation = session.scalar(
                select(HistoryOperationRow).where(
                    HistoryOperationRow.id == row.operation_id,
                    HistoryOperationRow.workspace_id == scope,
                )
            )
            if operation is None:
                notes.record(HistoryIssueCode.INVALID_OPERATION, target, row.id)
        if row.restored_from_revision_id is not None:
            source = session.scalar(
                select(RevisionRow.id).where(
                    RevisionRow.id == row.restored_from_revision_id,
                    RevisionRow.workspace_id == scope,
                    RevisionRow.sequence < row.sequence,
                )
            )
            if source is None:
                notes.record(
                    HistoryIssueCode.INVALID_RESTORATION_SOURCE, target, row.id
                )
    productivity = session.scalars(
        select(ProductivityRow).where(
            ProductivityRow.workspace_id == scope,
            ProductivityRow.state != "no_change",
        )
    ).yield_per(100)
    current = (
        (
            complete_snapshot(snapshot_for(resource))
            for resource in resources_at_upgrade(session, scope)
        ),
        (value.to_domain().snapshot() for value in productivity),
    )
    current_targets: set[ResourceRef] = set()
    for snapshot in chain.from_iterable(current):
        current_targets.add(snapshot.target)
        latest = states.get(snapshot.target)
        if latest is None:
            notes.record(HistoryIssueCode.MISSING_CURRENT_SNAPSHOT, snapshot.target)
        else:
            row, payload = latest
            if snapshot.version != row.resource_version or (
                payload is not None and snapshot.document != payload
            ):
                notes.record(
                    HistoryIssueCode.CURRENT_STATE_MISMATCH, snapshot.target, row.id
                )
        if (
            snapshot.definition_revision is not None
            and snapshot.target.kind is ResourceKind.WORK_ITEM
        ):
            if (
                session.get(
                    BaselineRow,
                    (scope, snapshot.target.id, snapshot.definition_revision),
                )
                is None
            ):
                notes.record(
                    HistoryIssueCode.MISSING_EVALUATION_BASELINE, snapshot.target
                )
    for missing in states.keys() - current_targets:
        notes.record(HistoryIssueCode.TARGET_MISMATCH, missing)
    for _ in range(_missing_baselines(session, scope)):
        notes.record(HistoryIssueCode.MISSING_EVALUATION_BASELINE)
    activity = session.execute(
        select(
            ActivityRow.id,
            ActivityRow.operation_id,
            ActivityRow.operation_index,
            HistoryOperationRow.workspace_id,
            HistoryOperationRow.partial,
        )
        .outerjoin(
            HistoryOperationRow, HistoryOperationRow.id == ActivityRow.operation_id
        )
        .where(ActivityRow.workspace_id == scope)
        .order_by(
            HistoryOperationRow.sequence, ActivityRow.operation_index, ActivityRow.id
        )
    )
    activity_count = 0
    previous_operation: UUID | None = None
    index = 0
    for _, operation, position, operation_scope, partial in activity:
        activity_count += 1
        if operation is None:
            continue
        if operation != previous_operation:
            previous_operation, index = operation, 0
        if (
            position is None
            or (position <= index if partial else position != index + 1)
            or operation_scope != scope
        ):
            notes.record(HistoryIssueCode.INVALID_OPERATION)
        index = position if partial and position is not None else index + 1
    return HistoryIntegrity(
        checked,
        activity_count,
        notes.errors,
        notes.gaps,
        tuple(notes.examples),
        notes.errors + notes.gaps > len(notes.examples),
    )
