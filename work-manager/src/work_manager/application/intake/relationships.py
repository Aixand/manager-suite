from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import (
    context_reason,
    mutation_target,
)
from work_manager.application.ports import Storage
from work_manager.application.relationships.rules import (
    create_relationship_record,
    relationship_event,
    revise_relationship,
)
from work_manager.application.relationships.validation import RelationshipFields
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Version,
    validate,
)
from work_manager.application.work.mutations import save_item
from work_manager.core.documents import relationship_document
from work_manager.core.relationships import RelationshipKind
from work_manager.core.shared import (
    utc_now,
)
from work_manager.core.work import WorkItem

_ID = TypeAdapter(Identifier)
_VERSION = TypeAdapter(Version)


@dataclass(slots=True)
class IntakeOperations:
    _storage: Storage

    def mark_duplicate(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        canonical_work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._link(
            workspace_id,
            work_item_id,
            canonical_work_item_id,
            expected_version,
            context,
            reason,
            RelationshipKind.DUPLICATES,
        )

    def supersede_work_item(
        self,
        workspace_id: UUID,
        previous_work_item_id: UUID,
        replacement_work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._link(
            workspace_id,
            previous_work_item_id,
            replacement_work_item_id,
            expected_version,
            context,
            reason,
            RelationshipKind.SUPERSEDES,
        )

    def _link(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        other_work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        kind: RelationshipKind,
    ) -> WorkItem:
        scope, identifier, other = (
            validate(_ID, workspace_id),
            validate(_ID, work_item_id),
            validate(_ID, other_work_item_id),
        )
        expected, ctx = (
            validate(_VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        duplicate = kind is RelationshipKind.DUPLICATES
        with self._storage.transaction(write=True) as repo:
            current, actor = mutation_target(repo, scope, identifier, expected, ctx)
            existing = repo.intake_relationship(
                scope, identifier, kind, incoming=not duplicate
            )
            source, target = (identifier, other) if duplicate else (other, identifier)
            if existing is not None:
                if (existing.source.id, existing.target.id) == (source, target):
                    return current
                code = (
                    ErrorCode.DUPLICATE_TARGET_CONFLICT
                    if duplicate
                    else ErrorCode.SUPERSESSION_CONFLICT
                )
                raise WorkManagerError(
                    code, "An active relationship already exists for this work item"
                )
            fields: RelationshipFields = {}
            if "reason" in ctx:
                fields["reason"] = ctx["reason"]
            prior, relation = create_relationship_record(
                repo,
                scope,
                actor,
                kind,
                source,
                target,
                fields,
                ctx,
                legacy=True,
            )
            event = relationship_event(
                kind, activating=True, restored=prior is not None
            )
            field = "duplicate_target_id" if duplicate else "successor_id"
            return save_item(
                repo,
                current,
                current,
                actor,
                event,
                ctx,
                relation.updated_at,
                extra={
                    field: {"before": None, "after": str(other)},
                    "relationship_id": {"before": None, "after": str(relation.id)},
                    "relationship": {
                        "before": relationship_document(prior) if prior else None,
                        "after": relationship_document(relation),
                    },
                },
            )

    def unmark_duplicate(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._remove_link(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            reason,
            RelationshipKind.DUPLICATES,
        )

    def remove_supersession(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._remove_link(
            workspace_id,
            work_item_id,
            expected_version,
            context,
            reason,
            RelationshipKind.SUPERSEDES,
        )

    def _remove_link(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        reason: str | None,
        kind: RelationshipKind,
    ) -> WorkItem:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        expected, ctx = (
            validate(_VERSION, expected_version),
            context_reason(caller_context(context), reason),
        )
        duplicate = kind is RelationshipKind.DUPLICATES
        with self._storage.transaction(write=True) as repo:
            current, actor = mutation_target(repo, scope, identifier, expected, ctx)
            relation = repo.intake_relationship(
                scope, identifier, kind, incoming=not duplicate
            )
            if relation is None:
                return current
            now = utc_now()
            removed = revise_relationship(
                repo, relation, replace(relation, deleted_at=now), now
            )
            event = relationship_event(kind, activating=False)
            field = "duplicate_target_id" if duplicate else "successor_id"
            related = relation.target if duplicate else relation.source
            return save_item(
                repo,
                current,
                current,
                actor,
                event,
                ctx,
                now,
                extra={
                    field: {"before": str(related.id), "after": None},
                    "relationship_id": {"before": str(relation.id), "after": None},
                    "relationship": {
                        "before": relationship_document(relation),
                        "after": relationship_document(removed),
                    },
                },
            )
