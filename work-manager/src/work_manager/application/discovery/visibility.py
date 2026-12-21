from dataclasses import dataclass
from uuid import UUID

from work_manager.application.common import require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import WorkRepository
from work_manager.core.discovery import (
    DiscoveryRecord,
    DiscoveryVisibility,
    ResourceFamily,
)
from work_manager.core.history_links import ref_for, typed_ref
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef

_BASELINE_RECORDS = frozenset(
    {
        ResourceKind.WORK_RESULT,
        ResourceKind.EVIDENCE,
        ResourceKind.CRITERION_ASSESSMENT,
        ResourceKind.OUTCOME_ASSESSMENT,
        ResourceKind.OUTCOME_ACCEPTANCE,
    }
)
_CACHE_SIZE = 1_024


@dataclass(frozen=True, slots=True)
class Availability:
    archived: bool
    deleted: bool

    @property
    def available(self) -> bool:
        return not (self.archived or self.deleted)

    def permits(self, visibility: DiscoveryVisibility) -> bool:
        if visibility is DiscoveryVisibility.HISTORICAL:
            return True
        if visibility is DiscoveryVisibility.INCLUDE_ARCHIVED:
            return not self.deleted
        return self.available


class DiscoveryView:
    def __init__(
        self, repo: WorkRepository, scope: UUID, visibility: DiscoveryVisibility
    ) -> None:
        self.repo = repo
        self.scope = scope
        self.visibility = visibility
        self.workspace = require_workspace(repo, scope)
        self._documents: dict[ResourceRef, JsonObject | None] = {}
        self._availability: dict[ResourceRef, Availability | None] = {}

    def document(self, ref: ResourceRef) -> JsonObject | None:
        if ref not in self._documents:
            if len(self._documents) >= _CACHE_SIZE:
                self._documents.clear()
            self._documents[ref] = self.repo.discovery_document(self.scope, ref)
        return self._documents[ref]

    def availability(self, ref: ResourceRef) -> Availability | None:
        if ref not in self._availability:
            if len(self._availability) >= _CACHE_SIZE:
                self._availability.clear()
            self._availability[ref] = self._compute_availability(ref)
        return self._availability[ref]

    def prefetch_work_records(self, identifiers: tuple[UUID, ...]) -> None:
        self.repo.check_request_deadline()
        if len(self._documents) + len(identifiers) > _CACHE_SIZE:
            self._documents.clear()
        if len(self._availability) + len(identifiers) > _CACHE_SIZE:
            self._availability.clear()
        records = self.repo.discovery_work_documents(self.scope, identifiers)
        for identifier, (document, archived) in records.items():
            ref = ResourceRef(ResourceKind.WORK_ITEM, identifier)
            self._documents[ref] = document
            self._availability[ref] = self._compute_availability(ref, archived)

    def _compute_availability(
        self, ref: ResourceRef, effective_archive: bool | None = None
    ) -> Availability | None:
        data = self.document(ref)
        if data is None:
            return None
        if (
            ref.kind is ResourceKind.ACTOR
            and not self.repo.allows_history
            and data.get("active") is not True
        ):
            return None
        archived = (
            self.workspace.archived_at is not None
            or data.get("archived_at") is not None
        )
        deleted = any(
            data.get(name) is not None for name in ("deleted_at", "detached_at")
        )
        if ref.kind is ResourceKind.ACCEPTANCE_CRITERION:
            deleted |= data.get("removed_at") is not None
        if ref.kind in {ResourceKind.WORK_ITEM, ResourceKind.COLLECTION}:
            if effective_archive is None:
                effective_archive = self.repo.effective_archive(
                    ref.kind, self.scope, ref.id
                )
            archived |= effective_archive
        parents: list[ResourceRef] = []
        if ref.kind is ResourceKind.ASSIGNMENT and not self.repo.allows_history:
            actor = ref_for(ResourceKind.ACTOR, data.get("actor_id"))
            if data.get("ended_at") is not None or actor is None:
                return None
            parents.append(actor)
        if ref.kind is ResourceKind.RELATIONSHIP:
            for endpoint in ("source", "target"):
                parent = typed_ref(data.get(endpoint))
                if parent is None:
                    return None
                parents.append(parent)
        if ref.kind in {
            ResourceKind.REVISION,
            ResourceKind.ACTIVITY_EVENT,
            ResourceKind.LABEL_LINK,
        }:
            parent = typed_ref(data.get("target"))
            if parent is None:
                return None
            parents.append(parent)
        if ref.kind in {
            ResourceKind.MEMBERSHIP,
            ResourceKind.ASSIGNMENT,
            ResourceKind.WORK_BLOCKER,
            ResourceKind.ACCEPTANCE_CRITERION,
            ResourceKind.EVIDENCE,
            ResourceKind.WORK_RESULT,
            ResourceKind.OUTCOME_ASSESSMENT,
            ResourceKind.OUTCOME_ACCEPTANCE,
            ResourceKind.CRITERION_ASSESSMENT,
        }:
            work = ref_for(ResourceKind.WORK_ITEM, data.get("work_item_id"))
            if work is None:
                return None
            if (
                ref.kind in _BASELINE_RECORDS
                and not self.repo.allows_history
                and not self._outcome_is_current(ref, work, data)
            ):
                return None
            parents.append(work)
        if ref.kind is ResourceKind.MEMBERSHIP:
            collection = ref_for(ResourceKind.COLLECTION, data.get("collection_id"))
            if collection is None:
                return None
            parents.append(collection)
        if ref.kind is ResourceKind.LABEL_LINK:
            label = ref_for(ResourceKind.LABEL, data.get("label_id"))
            if label is None:
                return None
            parents.append(label)
        if ref.kind is ResourceKind.KNOWLEDGE_RECORD:
            scope = data.get("scope")
            if isinstance(scope, dict) and scope.get("kind") in (
                "work_item",
                "collection",
            ):
                owner = typed_ref(
                    {"kind": scope.get("kind"), "id": scope.get("resource_id")}
                )
                if owner is not None:
                    parents.append(owner)
        for parent in parents:
            parent_view = self.availability(parent)
            if parent_view is None:
                return None
            archived |= parent_view.archived
            deleted |= parent_view.deleted
        return Availability(archived, deleted)

    def _outcome_is_current(
        self, target: ResourceRef, work: ResourceRef, record: JsonObject
    ) -> bool:
        definition = (self.document(work) or {}).get("definition_revision")
        if type(definition) is not int:
            return False
        if target.kind is not ResourceKind.EVIDENCE:
            return record.get("definition_revision") == definition
        if record.get("status") != "active":
            return False
        if record.get("definition_revision") == definition:
            return True

        from work_manager.application.outcomes.records import evidence_applicability

        evidence = self.repo.get_evidence(self.scope, target.id)
        baseline = self.repo.get_baseline(self.scope, work.id, definition)
        return (
            evidence is not None
            and baseline is not None
            and evidence_applicability(self.repo, evidence, baseline).applicable
        )

    def visible(self, ref: ResourceRef) -> bool:
        self.repo.check_request_deadline()
        value = self.availability(ref)
        return value is not None and value.permits(self.visibility)

    def require(self, ref: ResourceRef) -> JsonObject:
        data = self.document(ref)
        if data is None or not self.visible(ref):
            raise WorkManagerError(
                ErrorCode.RESOURCE_NOT_FOUND,
                "Resource is unavailable in this workspace",
            )
        return data

    def record(
        self, ref: ResourceRef, family: ResourceFamily
    ) -> DiscoveryRecord | None:
        data = self.document(ref)
        if data is None or not self.visible(ref):
            return None
        return DiscoveryRecord(ref, family, data)
