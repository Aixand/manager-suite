from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import require_work_item, require_workspace
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.organization.navigation import (
    hierarchy_page,
    organization_context,
)
from work_manager.application.organization.validation import OrganizationPageInput
from work_manager.application.planning.time import planning_filter
from work_manager.application.ports import Storage
from work_manager.application.queries import (
    IntakeContext,
    LeafKind,
    Page,
    PageQuery,
    SortDirection,
    SortField,
    Visibility,
    WorkItemQuery,
)
from work_manager.application.validation import (
    Identifier,
    Pagination,
    Timestamp,
    WorkItemQueryInput,
    validate,
)
from work_manager.core.accountability import AssignmentRole, AssignmentState
from work_manager.core.intake import (
    IntakeSummary,
    Relationship,
    RelationshipKind,
    RelationshipState,
)
from work_manager.core.shared import ActorKind, ResourceKind, ResourceRef, utc_now
from work_manager.core.work import (
    Disposition,
    Maturity,
    Origin,
    StatusCategory,
    WorkItem,
)

_ITEM_QUERY = TypeAdapter(WorkItemQueryInput)
_ID = TypeAdapter(Identifier)
_TIME = TypeAdapter(Timestamp)
_PAGING = TypeAdapter(Pagination)
_FLAG = TypeAdapter(bool)


def work_query(
    query: WorkItemQueryInput | None, *, queue: bool = False
) -> WorkItemQuery:
    q = validate(_ITEM_QUERY, {} if query is None else query)
    if "archive_state" in q and "effective_archive_state" in q:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "Provide only one archive filter"
        )
    if q.get("root_only") and q.get("parent_id") is not None:
        raise WorkManagerError(
            ErrorCode.VALIDATION_ERROR, "A root filter cannot name a parent"
        )
    page = WorkItemQuery(
        limit=q.get("limit", 50),
        offset=q.get("offset", 0),
        sort=SortField(q.get("sort", "created_at")),
        direction=SortDirection(q.get("direction", "desc")),
        archive_state=Visibility(
            q.get("effective_archive_state", q.get("archive_state", "active"))
        ),
        deletion_state=Visibility(q.get("deletion_state", "active")),
        actor_id=q.get("actor_id"),
        actor_kind=ActorKind(q["actor_kind"]) if "actor_kind" in q else None,
        assignment_role=AssignmentRole(q["assignment_role"])
        if "assignment_role" in q
        else None,
        assignment_state=AssignmentState(q["assignment_state"])
        if "assignment_state" in q
        else None,
        has_owner=q.get("has_owner"),
        has_assignee=q.get("has_assignee"),
        planning=planning_filter(q),
        type_id=q.get("type_id"),
        status_id=q.get("status_id"),
        status_key=q.get("status_key"),
        lifecycle_category=StatusCategory(q["lifecycle_category"])
        if "lifecycle_category" in q
        else None,
        dependency_ready=q.get("dependency_ready"),
        dependency_blocked=q.get("dependency_blocked"),
        has_prerequisites=q.get("has_prerequisites"),
        has_dependents=q.get("has_dependents"),
        has_explicit_blockers=q.get("has_explicit_blockers"),
        has_unsatisfied_prerequisites=q.get("has_unsatisfied_prerequisites"),
        depends_on_id=q.get("depends_on_id"),
        required_by_id=q.get("required_by_id"),
        relationship_kind=RelationshipKind(q["relationship_kind"])
        if "relationship_kind" in q
        else None,
        related_work_item_id=q.get("related_work_item_id"),
        terminal=q.get("terminal"),
        started_from=q.get("started_from"),
        started_to=q.get("started_to"),
        completed_from=q.get("completed_from"),
        completed_to=q.get("completed_to"),
        cancelled_from=q.get("cancelled_from"),
        cancelled_to=q.get("cancelled_to"),
        status_changed_from=q.get("status_changed_from"),
        status_changed_to=q.get("status_changed_to"),
        title=q.get("title"),
        created_from=q.get("created_from"),
        created_to=q.get("created_to"),
        updated_from=q.get("updated_from"),
        updated_to=q.get("updated_to"),
        parent_id=q.get("parent_id"),
        parent_filtered="parent_id" in q,
        root_only=q.get("root_only", False),
        leaf_kind=LeafKind(q.get("leaf_kind", "structural"))
        if q.get("leaf_only") or "leaf_kind" in q
        else None,
        ancestor_id=q.get("ancestor_id"),
        collection_id=q.get("collection_id"),
        type_key=q.get("type_key"),
        origin=Origin(q["origin"]) if "origin" in q else None,
        source_work_item_id=q.get("source_work_item_id"),
        source_actor_id=q.get("source_actor_id"),
        maturity=Maturity(q["maturity"]) if "maturity" in q else None,
        disposition=Disposition(q["disposition"]) if "disposition" in q else None,
        review_from=q.get("review_from"),
        review_to=q.get("review_to"),
        duplicate_state=RelationshipState(
            q.get("duplicate_state", "exclude" if queue else "any")
        ),
        supersession_state=RelationshipState(
            q.get("supersession_state", "exclude" if queue else "any")
        ),
        include_terminal=q.get("include_terminal", not queue),
    )
    for start, end in (
        (page.created_from, page.created_to),
        (page.updated_from, page.updated_to),
        (page.review_from, page.review_to),
        (page.started_from, page.started_to),
        (page.completed_from, page.completed_to),
        (page.cancelled_from, page.cancelled_to),
        (page.status_changed_from, page.status_changed_to),
    ):
        if start is not None and end is not None and start > end:
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR, "Timestamp range starts after it ends"
            )
    return page


@dataclass(slots=True)
class IntakeQueries:
    _storage: Storage

    def _list_intake(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None,
        *,
        disposition: Disposition | None = None,
        origin: Origin | None = None,
        review_cutoff: datetime | None = None,
    ) -> Page[WorkItem]:
        scope = validate(_ID, workspace_id)
        page = work_query(query, queue=True)
        if (
            disposition is not None and page.disposition not in {None, disposition}
        ) or (origin is not None and page.origin not in {None, origin}):
            raise WorkManagerError(
                ErrorCode.VALIDATION_ERROR,
                "Query filter conflicts with the intake context",
            )
        to = page.review_to
        if review_cutoff is not None:
            to = min(review_cutoff, to) if to is not None else review_cutoff
        page = replace(
            page,
            disposition=disposition or page.disposition,
            origin=origin or page.origin,
            review_to=to,
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.list_work_items(scope, page)

    def list_inbox(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_intake(workspace_id, query, disposition=Disposition.INBOX)

    def count_inbox(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> int:
        return self.list_inbox(workspace_id, query).total

    def list_backlog(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_intake(workspace_id, query, disposition=Disposition.BACKLOG)

    def count_backlog(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> int:
        return self.list_backlog(workspace_id, query).total

    def list_deferred_work(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_intake(workspace_id, query, disposition=Disposition.DEFERRED)

    def list_selected_work(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_intake(workspace_id, query, disposition=Disposition.SELECTED)

    def list_discovered_work(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_intake(workspace_id, query, origin=Origin.DISCOVERED)

    def list_follow_up_work(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> Page[WorkItem]:
        return self._list_intake(workspace_id, query, origin=Origin.DERIVED)

    def list_deferred_work_due_for_review(
        self,
        workspace_id: UUID,
        query: WorkItemQueryInput | None = None,
        *,
        as_of: datetime | None = None,
    ) -> Page[WorkItem]:
        cutoff = validate(_TIME, as_of) if as_of is not None else utc_now()
        return self._list_intake(
            workspace_id, query, disposition=Disposition.DEFERRED, review_cutoff=cutoff
        )

    def get_intake_summary(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> IntakeSummary:
        scope, page = validate(_ID, workspace_id), work_query(query, queue=True)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            return repo.intake_summary(scope, page)

    def get_intake_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: OrganizationPageInput | None = None,
    ) -> IntakeContext:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        page = hierarchy_page(query)
        with self._storage.transaction() as repo:
            organization = organization_context(repo, scope, identifier, page)
            item = organization.item
            provenance = item.provenance
            source = (
                repo.get_work_item(scope, provenance.source_work_item_id)
                if provenance.source_work_item_id is not None
                else None
            )
            duplicate = repo.intake_relationship(
                scope, identifier, RelationshipKind.DUPLICATES
            )
            duplicate_target = (
                repo.get_work_item(scope, duplicate.target.id)
                if duplicate is not None
                else None
            )
            successor = repo.intake_relationship(
                scope, identifier, RelationshipKind.SUPERSEDES, incoming=True
            )
            predecessors = repo.list_intake_relationships(
                scope, identifier, RelationshipKind.SUPERSEDES, page
            )
            activity = repo.list_activity(
                scope, page, ResourceRef(ResourceKind.WORK_ITEM, identifier)
            )
            return IntakeContext(
                organization,
                provenance.original_content,
                provenance,
                source,
                duplicate_target,
                successor,
                predecessors,
                item.deferral,
                activity,
            )

    def get_duplicate_target(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> WorkItem | None:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            relation = repo.intake_relationship(
                scope, identifier, RelationshipKind.DUPLICATES
            )
            return (
                require_work_item(repo, scope, relation.target.id)
                if relation is not None
                else None
            )

    def list_duplicates(
        self,
        workspace_id: UUID,
        canonical_work_item_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> Page[WorkItem]:
        scope, identifier = (
            validate(_ID, workspace_id),
            validate(_ID, canonical_work_item_id),
        )
        page = replace(
            work_query(query),
            duplicate_target_id=identifier,
            duplicate_state=RelationshipState.ONLY,
        )
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.list_work_items(scope, page)

    def list_duplicate_history(
        self, workspace_id: UUID, work_item_id: UUID, query: Pagination | None = None
    ) -> Page[Relationship]:
        scope, identifier = validate(_ID, workspace_id), validate(_ID, work_item_id)
        bounds = validate(_PAGING, {} if query is None else query)
        page = PageQuery(limit=bounds.get("limit", 50), offset=bounds.get("offset", 0))
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            require_work_item(repo, scope, identifier)
            return repo.list_intake_relationships(
                scope,
                identifier,
                RelationshipKind.DUPLICATES,
                page,
                include_removed=True,
            )
