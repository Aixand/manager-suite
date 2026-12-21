from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.assignments.queries import page_query
from work_manager.application.common import (
    check_version,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import context_reason
from work_manager.application.knowledge.records import FLAG, ID, VERSION
from work_manager.application.knowledge.rules import (
    require_available,
    require_knowledge,
    require_visible,
    save_knowledge,
)
from work_manager.application.organization.navigation import historical_view
from work_manager.application.organization.rules import (
    require_active,
    visible_work_item,
)
from work_manager.application.ports import Storage
from work_manager.application.queries import Page, PageQuery
from work_manager.application.reference_validation import (
    checked_reference,
    reference_key,
)
from work_manager.application.validation import (
    CallerContext,
    ExternalReferenceInput,
    Pagination,
    to_references,
    validate,
)
from work_manager.application.work.mutations import save_item
from work_manager.core.knowledge import KnowledgeRecord
from work_manager.core.shared import ActivityType, ResourceKind, utc_now
from work_manager.core.work import ExternalReference, WorkItem

_REFERENCE = TypeAdapter(ExternalReferenceInput)


def reference_page(
    references: tuple[ExternalReference, ...], page: PageQuery
) -> Page[ExternalReference]:
    return Page(
        list(references[page.offset : page.offset + page.limit]),
        len(references),
        page.limit,
        page.offset,
    )


def _references(
    previous: tuple[ExternalReference, ...],
    value: ExternalReference,
    adding: bool,
) -> tuple[ExternalReference, ...]:
    key = reference_key(value)
    if adding:
        return (
            previous
            if any(reference_key(ref) == key for ref in previous)
            else (*previous, value)
        )
    return tuple(ref for ref in previous if reference_key(ref) != key)


@dataclass(slots=True)
class KnowledgeReferences:
    _storage: Storage

    def add_knowledge_reference(
        self,
        workspace_id: UUID,
        record_id: UUID,
        reference: ExternalReferenceInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._change_knowledge_reference(
            workspace_id,
            record_id,
            reference,
            expected_version,
            context_reason(caller_context(context), reason),
            adding=True,
        )

    def remove_knowledge_reference(
        self,
        workspace_id: UUID,
        record_id: UUID,
        reference: ExternalReferenceInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> KnowledgeRecord:
        return self._change_knowledge_reference(
            workspace_id,
            record_id,
            reference,
            expected_version,
            context_reason(caller_context(context), reason),
            adding=False,
        )

    def _change_knowledge_reference(
        self,
        workspace_id: UUID,
        record_id: UUID,
        reference: ExternalReferenceInput,
        expected_version: int,
        ctx: CallerContext,
        *,
        adding: bool,
    ) -> KnowledgeRecord:
        scope, identifier = validate(ID, workspace_id), validate(ID, record_id)
        value = to_references([validate(_REFERENCE, reference)])[0]
        if adding:
            value = checked_reference(value)
        version = validate(VERSION, expected_version)
        event = (
            ActivityType.KNOWLEDGE_REFERENCE_ADDED
            if adding
            else ActivityType.KNOWLEDGE_REFERENCE_REMOVED
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            prior = require_knowledge(repo, scope, identifier)
            check_version(version, prior.version)
            require_available(prior)
            changed = replace(
                prior, references=_references(prior.references, value, adding)
            )
            return save_knowledge(repo, prior, changed, actor, event, ctx, utc_now())

    def list_knowledge_references(
        self,
        workspace_id: UUID,
        record_id: UUID,
        query: Pagination | None = None,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> Page[ExternalReference]:
        scope, identifier = validate(ID, workspace_id), validate(ID, record_id)
        archived, deleted = (
            validate(FLAG, include_archived),
            validate(FLAG, include_deleted),
        )
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            record = require_visible(
                require_knowledge(repo, scope, identifier),
                include_archived=archived,
                include_deleted=deleted,
            )
            return reference_page(record.references, page)

    def add_work_reference(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        reference: ExternalReferenceInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_work_reference(
            workspace_id,
            work_item_id,
            reference,
            expected_version,
            context_reason(caller_context(context), reason),
            adding=True,
        )

    def remove_work_reference(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        reference: ExternalReferenceInput,
        expected_version: int,
        context: CallerContext | None = None,
        *,
        reason: str | None = None,
    ) -> WorkItem:
        return self._change_work_reference(
            workspace_id,
            work_item_id,
            reference,
            expected_version,
            context_reason(caller_context(context), reason),
            adding=False,
        )

    def _change_work_reference(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        reference: ExternalReferenceInput,
        expected_version: int,
        ctx: CallerContext,
        *,
        adding: bool,
    ) -> WorkItem:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        value = to_references([validate(_REFERENCE, reference)])[0]
        if adding:
            value = checked_reference(value)
        version = validate(VERSION, expected_version)
        event = (
            ActivityType.WORK_REFERENCE_ADDED
            if adding
            else ActivityType.WORK_REFERENCE_REMOVED
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            prior = require_work_item(repo, scope, identifier)
            check_version(version, prior.version)
            require_active(repo, ResourceKind.WORK_ITEM, prior)
            changed = replace(
                prior, references=_references(prior.references, value, adding)
            )
            return save_item(repo, prior, changed, actor, event, ctx, utc_now())

    def list_work_references(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        query: Pagination | None = None,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> Page[ExternalReference]:
        scope, identifier = validate(ID, workspace_id), validate(ID, work_item_id)
        view = historical_view(include_archived, include_deleted)
        page = page_query(query)
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            item = visible_work_item(repo, scope, identifier, view)
            return reference_page(item.references, page)
