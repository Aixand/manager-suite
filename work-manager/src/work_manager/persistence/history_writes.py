from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.documents import (
    external_identity_document,
    lifecycle_defaults_document,
)
from work_manager.core.history import (
    SNAPSHOT_SCHEMA_VERSION,
    FieldChange,
    RevisionKind,
    Snapshot,
    diff_documents,
    field_change_document,
)
from work_manager.core.history_documents import (
    SnapshotResource,
    definition_fields,
    snapshot_for,
)
from work_manager.core.knowledge import KnowledgeRecord
from work_manager.core.knowledge_documents import knowledge_content
from work_manager.core.outcome_documents import outcome_document
from work_manager.core.outcomes import WorkDefinitionBaseline
from work_manager.core.shared import (
    ActivityEvent,
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
    RevisionTransition,
    new_id,
    utc_now,
)
from work_manager.persistence.history_models import HistoryOperationRow, RevisionRow
from work_manager.persistence.knowledge_models import DecisionRevisionRow
from work_manager.persistence.models import (
    DefaultsRow,
    ExternalIdentityRow,
    WorkItemRow,
    WorkspaceLifecycleRow,
)
from work_manager.persistence.outcome_models import BaselineCriterionRow, BaselineRow


@dataclass(frozen=True, slots=True)
class Recording:
    at: datetime
    actor: UUID | None = None
    reason: str | None = None
    correlation_id: str | None = None
    operation_id: UUID | None = None
    restoration_source: UUID | None = None
    backfilled: bool = False


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    scope: UUID
    target: ResourceRef
    kind: RevisionKind
    number: int
    version: int | None
    definition: int | None = None
    content: int | None = None
    source: str = "inline"
    payload: JsonObject | None = None


_CORRECTIONS = frozenset(
    {
        ActivityType.WORK_ITEM_ACTUAL_EFFORT_CORRECTED,
        ActivityType.WORK_ITEM_PROGRESS_CORRECTED,
        ActivityType.DECISION_CORRECTED,
        ActivityType.EVIDENCE_INVALIDATED,
        ActivityType.WORK_RESULT_SUPERSEDED,
        ActivityType.OUTCOME_ACCEPTANCE_WITHDRAWN,
    }
)


def _document_actor(document: JsonObject) -> UUID | None:
    provenance = document.get("provenance")
    source = document.get("source_actor_id") or (
        provenance.get("source_actor_id") if isinstance(provenance, dict) else None
    )
    return UUID(source) if isinstance(source, str) else None


class HistoryWrites:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._pending_snapshots: list[tuple[Snapshot, JsonObject | None]] = []
        self._pending_baselines: list[tuple[WorkDefinitionBaseline, int | None]] = []
        self._history_operation: HistoryOperationRow | None = None
        self._history_event_index = 0

    def stage_snapshot(self, resource: SnapshotResource) -> None:
        content = (
            knowledge_content(resource)
            if isinstance(resource, KnowledgeRecord)
            else None
        )
        self._pending_snapshots.append((snapshot_for(resource), content))

    def stage_save(self, succeeded: bool, resource: SnapshotResource) -> bool:
        if succeeded:
            self.stage_snapshot(resource)
        return succeeded

    def stage_productivity_snapshot(
        self, snapshot: Snapshot, content: JsonObject
    ) -> None:
        self._pending_snapshots.append((snapshot, content))

    def stage_baseline(self, value: WorkDefinitionBaseline) -> None:
        version = self._session.scalar(
            select(WorkItemRow.version).where(
                WorkItemRow.workspace_id == value.workspace_id,
                WorkItemRow.id == value.work_item_id,
                WorkItemRow.definition_revision == value.definition_revision,
            )
        )
        self._pending_baselines.append((value, version))

    def complete_snapshot(self, value: Snapshot) -> Snapshot:
        data = dict(value.document)
        if value.target.kind is ResourceKind.WORKSPACE:
            defaults = self._session.get(DefaultsRow, value.workspace_id)
            config = self._session.get(WorkspaceLifecycleRow, value.workspace_id)
            if defaults is not None:
                data["defaults"] = {
                    "system_actor_id": str(defaults.system_actor_id),
                    "work_type_id": str(defaults.work_type_id),
                    "status_id": str(defaults.status_id),
                }
                if config is not None:
                    lifecycle = config.to_domain(defaults.status_id, value.version)
                    data["transition_mode"] = lifecycle.mode.value
                    data["lifecycle_defaults"] = lifecycle_defaults_document(
                        lifecycle.defaults
                    )
        if value.target.kind is ResourceKind.ACTOR:
            identities = self._session.scalars(
                select(ExternalIdentityRow)
                .where(
                    ExternalIdentityRow.workspace_id == value.workspace_id,
                    ExternalIdentityRow.actor_id == value.target.id,
                )
                .order_by(
                    ExternalIdentityRow.namespace, ExternalIdentityRow.external_id
                )
            )
            data["external_identities"] = [
                external_identity_document(row.to_domain()) for row in identities
            ]
        return replace(value, document=data)

    def last_revision(
        self, scope: UUID, target: ResourceRef, kind: RevisionKind
    ) -> RevisionRow | None:
        return self._session.scalar(
            select(RevisionRow)
            .where(
                RevisionRow.workspace_id == scope,
                RevisionRow.target_kind == target.kind.value,
                RevisionRow.target_id == target.id,
                RevisionRow.revision_kind == kind.value,
            )
            .order_by(RevisionRow.revision_number.desc())
            .limit(1)
        )

    def _write_revision(
        self,
        entry: HistoryEntry,
        context: Recording,
        previous: JsonObject | None = None,
        *,
        changes: tuple[FieldChange, ...] | None = None,
    ) -> None:
        recorded_changes = (
            changes
            if changes is not None
            else (
                diff_documents(
                    previous,
                    entry.payload,
                    definition_fields=definition_fields(entry.target.kind),
                )
                if previous is not None and entry.payload is not None
                else ()
            )
        )
        self._session.add(
            RevisionRow(
                id=new_id(),
                workspace_id=entry.scope,
                target_kind=entry.target.kind.value,
                target_id=entry.target.id,
                revision_kind=entry.kind.value,
                revision_number=entry.number,
                resource_version=entry.version,
                definition_revision=entry.definition,
                content_revision=entry.content,
                snapshot_schema_version=SNAPSHOT_SCHEMA_VERSION,
                snapshot_source=entry.source,
                snapshot=entry.payload,
                changes=[field_change_document(value) for value in recorded_changes],
                recorded_at=context.at,
                recorded_by=context.actor,
                reason=context.reason,
                correlation_id=context.correlation_id,
                operation_id=context.operation_id,
                restored_from_revision_id=context.restoration_source,
                backfilled=context.backfilled,
            )
        )

    def write_state(
        self, state: Snapshot, semantic_content: JsonObject | None, context: Recording
    ) -> RevisionTransition:
        prior = self.last_revision(
            state.workspace_id, state.target, RevisionKind.RESOURCE_STATE
        )
        if prior is not None and state.version != prior.revision_number + 1:
            raise WorkManagerError(
                ErrorCode.HISTORY_INTEGRITY_ERROR,
                "A resource-state revision is out of sequence",
            )
        if prior is None and state.version != 1 and not context.backfilled:
            raise WorkManagerError(
                ErrorCode.HISTORY_INTEGRITY_ERROR,
                "Resource mutation lacks its previous snapshot",
            )
        self._write_revision(
            HistoryEntry(
                state.workspace_id,
                state.target,
                RevisionKind.RESOURCE_STATE,
                state.version,
                state.version,
                state.definition_revision,
                state.content_revision,
                payload=state.document,
            ),
            context,
            prior.snapshot if prior is not None else None,
        )
        if state.content_revision is not None and (
            prior is None or prior.content_revision != state.content_revision
        ):
            if state.target.kind is ResourceKind.KNOWLEDGE_RECORD:
                self._write_content(state, semantic_content, context)
            else:
                previous_content = self.last_revision(
                    state.workspace_id, state.target, RevisionKind.DOMAIN_BASELINE
                )
                if not (
                    context.backfilled
                    and previous_content is not None
                    and previous_content.revision_number == state.content_revision
                ):
                    self._write_revision(
                        HistoryEntry(
                            state.workspace_id,
                            state.target,
                            RevisionKind.DOMAIN_BASELINE,
                            state.content_revision,
                            state.version,
                            content=state.content_revision,
                            payload=semantic_content,
                        ),
                        context,
                        previous_content.snapshot if previous_content else None,
                    )
        return RevisionTransition(
            target=state.target,
            before=prior.resource_version if prior is not None else None,
            after=state.version,
            definition_before=prior.definition_revision if prior is not None else None,
            definition_after=state.definition_revision,
            content_before=prior.content_revision if prior is not None else None,
            content_after=state.content_revision,
        )

    def _write_content(
        self, state: Snapshot, payload: JsonObject | None, context: Recording
    ) -> None:
        number = state.content_revision
        if number is None:
            return
        prior = self.last_revision(
            state.workspace_id, state.target, RevisionKind.KNOWLEDGE_CONTENT
        )
        if prior is not None and number <= prior.revision_number:
            if number == prior.revision_number and context.backfilled:
                return
            raise WorkManagerError(
                ErrorCode.HISTORY_INTEGRITY_ERROR,
                "A knowledge revision is out of sequence",
            )
        canonical = self._session.get(
            DecisionRevisionRow, (state.workspace_id, state.target.id, number)
        )
        old = self._knowledge_payload(prior)
        new = canonical.snapshot if canonical is not None else payload
        self._write_revision(
            HistoryEntry(
                state.workspace_id,
                state.target,
                RevisionKind.KNOWLEDGE_CONTENT,
                number,
                state.version,
                content=number,
                source="decision_content" if canonical is not None else "inline",
                payload=payload if canonical is None else None,
            ),
            context,
            changes=diff_documents(old, new)
            if old is not None and new is not None
            else (),
        )

    def _knowledge_payload(self, revision: RevisionRow | None) -> JsonObject | None:
        if revision is None or revision.snapshot is not None:
            return revision.snapshot if revision is not None else None
        canonical = self._session.get(
            DecisionRevisionRow,
            (revision.workspace_id, revision.target_id, revision.revision_number),
        )
        return canonical.snapshot if canonical is not None else None

    def baseline_value(self, row: BaselineRow) -> WorkDefinitionBaseline:
        criteria = self._session.scalars(
            select(BaselineCriterionRow)
            .where(
                BaselineCriterionRow.workspace_id == row.workspace_id,
                BaselineCriterionRow.work_item_id == row.work_item_id,
                BaselineCriterionRow.definition_revision == row.definition_revision,
            )
            .order_by(BaselineCriterionRow.criterion_id)
        )
        return row.to_domain(tuple(value.to_domain() for value in criteria))

    def _write_baseline(
        self, baseline: WorkDefinitionBaseline, version: int | None, context: Recording
    ) -> None:
        scope = baseline.workspace_id
        target = ResourceRef(ResourceKind.WORK_ITEM, baseline.work_item_id)
        prior = self.last_revision(scope, target, RevisionKind.WORK_DEFINITION)
        previous = (
            self._session.get(BaselineRow, (scope, target.id, prior.revision_number))
            if prior is not None
            else None
        )
        changes: tuple[FieldChange, ...] = ()
        if previous is not None:
            before, after = (
                outcome_document(self.baseline_value(previous)),
                outcome_document(baseline),
            )
            fields = frozenset({"definition", "criteria"})
            changes = diff_documents(
                {key: before[key] for key in fields},
                {key: after[key] for key in fields},
                definition_fields=fields,
            )
        self._write_revision(
            HistoryEntry(
                scope,
                target,
                RevisionKind.WORK_DEFINITION,
                baseline.definition_revision,
                version,
                definition=baseline.definition_revision,
                source="work_baseline",
            ),
            replace(context, actor=baseline.captured_by),
            changes=changes,
        )

    def _write_accepted_baseline(self, state: Snapshot, context: Recording) -> None:
        content = state.content_revision
        if content is not None:
            self._write_revision(
                HistoryEntry(
                    state.workspace_id,
                    state.target,
                    RevisionKind.DOMAIN_BASELINE,
                    content,
                    state.version,
                    content=content,
                    source="accepted_decision",
                ),
                context,
            )

    def prepare_activity(self, event: ActivityEvent) -> ActivityEvent:
        operation = self._history_operation
        if operation is None:
            operation = HistoryOperationRow(
                id=new_id(), workspace_id=event.workspace_id, recorded_at=utc_now()
            )
            self._session.add(operation)
            self._session.flush()
            self._history_operation = operation
        if operation.workspace_id != event.workspace_id:
            raise WorkManagerError(
                ErrorCode.HISTORY_INTEGRITY_ERROR, "Activity spans different workspaces"
            )
        context = Recording(
            operation.recorded_at,
            event.actor_id,
            event.reason,
            event.correlation_id,
            operation.id,
            event.restored_from_revision_id,
        )
        transitions: list[RevisionTransition] = []
        source_actor = event.source_actor_id
        for snapshot, content in self._pending_snapshots:
            state = self.complete_snapshot(snapshot)
            transitions.append(self.write_state(state, content, context))
            if state.target == event.target:
                source_actor = source_actor or _document_actor(state.document)
                if event.event_type is ActivityType.DECISION_ACCEPTED:
                    self._write_accepted_baseline(
                        state, replace(context, at=event.occurred_at)
                    )
        self.flush_baselines(context)
        self._pending_snapshots.clear()
        self._history_event_index += 1
        return replace(
            event,
            operation_id=operation.id,
            operation_index=self._history_event_index,
            recorded_at=operation.recorded_at,
            revisions=tuple(transitions),
            source_actor_id=source_actor,
            correction=event.correction or event.event_type in _CORRECTIONS,
        )

    @property
    def operation_id(self) -> UUID | None:
        operation = self._history_operation
        return operation.id if operation is not None else None

    @property
    def activity_count(self) -> int:
        return self._history_event_index

    def flush_baselines(self, context: Recording) -> None:
        for baseline, version in self._pending_baselines:
            self._write_baseline(baseline, version, context)
        self._pending_baselines.clear()

    def assert_history_recorded(self) -> None:
        if self._pending_snapshots or self._pending_baselines:
            raise WorkManagerError(
                ErrorCode.HISTORY_INTEGRITY_ERROR, "A write has unattributed history"
            )
