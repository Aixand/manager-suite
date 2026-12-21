from dataclasses import dataclass, replace
from typing import Literal, NotRequired
from uuid import UUID

from pydantic import TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.assignments.queries import page_query
from work_manager.application.common import (
    check_version,
    record_activity,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
    write_conflict,
)
from work_manager.application.discovery.fields import MAX_CANDIDATES
from work_manager.application.discovery.queries import (
    visible_query_records,
)
from work_manager.application.discovery.validation import (
    ID,
    STRICT,
    normalized_label_key,
)
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.validation import HistoryTarget, history_target
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import DiscoveryStore, Storage
from work_manager.application.queries import Page
from work_manager.application.validation import (
    CallerContext,
    Name,
    Pagination,
    Text,
    Version,
    validate,
)
from work_manager.core.discovery import DiscoveryVisibility, QueryAll, ResourceFamily
from work_manager.core.labels import (
    Label,
    LabelLink,
    label_document,
    label_link_document,
)
from work_manager.core.shared import (
    ActivityType,
    ResourceKind,
    ResourceRef,
    new_id,
    utc_now,
)


@with_config(STRICT)
class CreateLabel(TypedDict):
    name: Name
    key: NotRequired[Name]
    description: NotRequired[Text]
    color: NotRequired[Text | None]


@with_config(STRICT)
class LabelPatch(TypedDict, total=False):
    name: Name
    description: Text
    color: Text | None


@with_config(STRICT)
class LabelQuery(Pagination, total=False):
    include_archived: bool


_CREATE = TypeAdapter(CreateLabel)
_PATCH = TypeAdapter(LabelPatch)
_QUERY = TypeAdapter(LabelQuery)
_VERSION = TypeAdapter(Version)
_FLAG = TypeAdapter(bool)
LabelTarget = ResourceRef | HistoryTarget


def _label(repo: DiscoveryStore, scope: UUID, identifier: UUID) -> Label:
    value = repo.discovery_label(scope, identifier)
    if value is None:
        raise WorkManagerError(
            ErrorCode.LABEL_NOT_FOUND, "Label is unavailable in this workspace"
        )
    return value


def _target(target: LabelTarget) -> ResourceRef:
    ref = history_target(target)
    if ref.kind not in {ResourceKind.WORK_ITEM, ResourceKind.KNOWLEDGE_RECORD}:
        raise WorkManagerError(
            ErrorCode.INVALID_LABEL_TARGET, "Only work and knowledge support labels"
        )
    return ref


@dataclass(slots=True)
class LabelOperations:
    _storage: Storage

    def create_label(
        self,
        workspace_id: UUID,
        command: CreateLabel,
        context: CallerContext | None = None,
    ) -> Label:
        scope, data = validate(ID, workspace_id), validate(_CREATE, command)
        key = normalized_label_key(data.get("key", data["name"]))
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            if repo.discovery_label_by_key(scope, key) is not None:
                raise WorkManagerError(
                    ErrorCode.LABEL_KEY_CONFLICT,
                    "Label key already exists in this workspace",
                )
            at = utc_now()
            label = Label(
                id=new_id(),
                workspace_id=scope,
                key=key,
                name=data["name"],
                description=data.get("description", ""),
                color=data.get("color"),
                created_by=actor,
                created_at=at,
                updated_at=at,
            )
            repo.discovery_add_label(label)
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.LABEL, label.id),
                ActivityType.LABEL_CREATED,
                {},
                label_document(label),
                ctx,
                occurred_at=at,
            )
            return label

    def get_label(
        self, workspace_id: UUID, label_id: UUID, *, include_archived: bool = False
    ) -> Label:
        scope, identifier = validate(ID, workspace_id), validate(ID, label_id)
        mode = (
            DiscoveryVisibility.INCLUDE_ARCHIVED
            if validate(_FLAG, include_archived)
            else DiscoveryVisibility.AVAILABLE
        )
        with self._storage.transaction() as repo:
            value = _label(repo, scope, identifier)
            view = DiscoveryView(repo, scope, mode)
            if not view.visible(ResourceRef(ResourceKind.LABEL, value.id)):
                raise WorkManagerError(
                    ErrorCode.LABEL_NOT_FOUND, "Label is unavailable"
                )
            return value

    def list_labels(
        self, workspace_id: UUID, query: LabelQuery | None = None
    ) -> Page[Label]:
        scope = validate(ID, workspace_id)
        data = validate(_QUERY, query or {})
        limit, offset = data.get("limit", 50), data.get("offset", 0)
        mode = (
            DiscoveryVisibility.INCLUDE_ARCHIVED
            if data.get("include_archived", False)
            else DiscoveryVisibility.AVAILABLE
        )
        with self._storage.transaction() as repo:
            view = DiscoveryView(repo, scope, mode)
            values = [
                _label(repo, scope, record.target.id)
                for record in visible_query_records(
                    view, ResourceFamily.LABEL, QueryAll(())
                )
            ]
            values.sort(key=lambda label: (label.name.casefold(), label.id))
            return Page(values[offset : offset + limit], len(values), limit, offset)

    def update_label(
        self,
        workspace_id: UUID,
        label_id: UUID,
        patch: LabelPatch,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Label:
        data = validate(_PATCH, patch)
        return self._write_label(
            workspace_id, label_id, expected_version, context, "update", data
        )

    def archive_label(
        self,
        workspace_id: UUID,
        label_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Label:
        return self._write_label(
            workspace_id, label_id, expected_version, context, "archive", {}
        )

    def restore_label(
        self,
        workspace_id: UUID,
        label_id: UUID,
        expected_version: int,
        context: CallerContext | None = None,
    ) -> Label:
        return self._write_label(
            workspace_id, label_id, expected_version, context, "restore", {}
        )

    def _write_label(
        self,
        workspace_id: UUID,
        label_id: UUID,
        expected_version: int,
        context: CallerContext | None,
        action: Literal["update", "archive", "restore"],
        data: LabelPatch,
    ) -> Label:
        scope, identifier = validate(ID, workspace_id), validate(ID, label_id)
        expected, ctx = validate(_VERSION, expected_version), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            label = _label(repo, scope, identifier)
            check_version(expected, label.version)
            at = utc_now()
            if action == "archive":
                proposed, event = (
                    replace(label, archived_at=label.archived_at or at),
                    ActivityType.LABEL_ARCHIVED,
                )
            elif action == "restore":
                proposed, event = (
                    replace(label, archived_at=None),
                    ActivityType.LABEL_RESTORED,
                )
            else:
                if label.archived_at is not None:
                    raise WorkManagerError(
                        ErrorCode.RESOURCE_ARCHIVED, "Restore the label before editing"
                    )
                proposed, event = replace(label, **data), ActivityType.LABEL_UPDATED
            if proposed == label:
                return label
            value = replace(proposed, version=expected + 1, updated_at=at)
            if not repo.discovery_save_label(value, expected):
                raise write_conflict(expected)
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.LABEL, value.id),
                event,
                label_document(label),
                label_document(value),
                ctx,
                occurred_at=at,
            )
            return value

    def attach_label(
        self,
        workspace_id: UUID,
        label_id: UUID,
        target: LabelTarget,
        context: CallerContext | None = None,
    ) -> LabelLink:
        return self._label_link(workspace_id, label_id, target, True, context, None)

    def detach_label(
        self,
        workspace_id: UUID,
        label_id: UUID,
        target: LabelTarget,
        context: CallerContext | None = None,
        *,
        expected_version: int | None = None,
    ) -> LabelLink:
        return self._label_link(
            workspace_id, label_id, target, False, context, expected_version
        )

    def _label_link(
        self,
        workspace_id: UUID,
        label_id: UUID,
        target: LabelTarget,
        attaching: bool,
        context: CallerContext | None,
        expected_version: int | None,
    ) -> LabelLink:
        scope, label, ref = (
            validate(ID, workspace_id),
            validate(ID, label_id),
            _target(target),
        )
        ctx = caller_context(context)
        expected = (
            validate(_VERSION, expected_version)
            if expected_version is not None
            else None
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            resource = _label(repo, scope, label)
            view = DiscoveryView(
                repo,
                scope,
                DiscoveryVisibility.AVAILABLE
                if attaching
                else DiscoveryVisibility.HISTORICAL,
            )
            view.require(ref)
            if attaching and resource.archived_at is not None:
                raise WorkManagerError(
                    ErrorCode.RESOURCE_ARCHIVED, "Restore the label before attaching it"
                )
            prior = repo.discovery_label_link(scope, label, ref)
            at = utc_now()
            if prior is None:
                if not attaching:
                    raise WorkManagerError(
                        ErrorCode.RESOURCE_NOT_FOUND,
                        "The label association is unavailable",
                    )
                value = LabelLink(
                    id=new_id(),
                    workspace_id=scope,
                    label_id=label,
                    target=ref,
                    created_by=actor,
                    created_at=at,
                    updated_at=at,
                )
                repo.discovery_add_label_link(value)
            else:
                if expected is not None:
                    check_version(expected, prior.version)
                if attaching and prior.detached_at is None:
                    raise WorkManagerError(
                        ErrorCode.LABEL_ASSOCIATION_EXISTS,
                        "The resource already has this label",
                    )
                if not attaching and prior.detached_at is not None:
                    return prior
                value = replace(
                    prior,
                    detached_at=None if attaching else at,
                    version=prior.version + 1,
                    updated_at=at,
                )
                if not repo.discovery_save_label_link(value, prior.version):
                    raise write_conflict(prior.version)
            record_activity(
                repo,
                scope,
                actor,
                ResourceRef(ResourceKind.LABEL_LINK, value.id),
                ActivityType.LABEL_ATTACHED
                if attaching
                else ActivityType.LABEL_DETACHED,
                label_link_document(prior) if prior is not None else {},
                label_link_document(value),
                ctx,
                occurred_at=at,
                include_unchanged=("label_id", "target"),
            )
            return value

    def list_resource_labels(
        self,
        workspace_id: UUID,
        target: LabelTarget,
        query: Pagination | None = None,
        *,
        historical: bool = False,
    ) -> Page[Label]:
        scope, ref = validate(ID, workspace_id), _target(target)
        page, history = page_query(query), validate(_FLAG, historical)
        with self._storage.transaction() as repo:
            view = DiscoveryView(
                repo,
                scope,
                DiscoveryVisibility.HISTORICAL
                if history
                else DiscoveryVisibility.AVAILABLE,
            )
            view.require(ref)
            links = repo.discovery_label_links(
                scope, page, target=ref, historical=history
            )
            return Page(
                [_label(repo, scope, link.label_id) for link in links.items],
                links.total,
                links.limit,
                links.offset,
            )

    def list_labeled_resources(
        self,
        workspace_id: UUID,
        label_id: UUID,
        query: Pagination | None = None,
        *,
        historical: bool = False,
    ) -> Page[ResourceRef]:
        scope, label = validate(ID, workspace_id), validate(ID, label_id)
        page, history = page_query(query), validate(_FLAG, historical)
        with self._storage.transaction() as repo:
            view = DiscoveryView(
                repo,
                scope,
                DiscoveryVisibility.HISTORICAL
                if history
                else DiscoveryVisibility.AVAILABLE,
            )
            view.require(ResourceRef(ResourceKind.LABEL, label))
            refs: list[ResourceRef] = []
            with repo.scan_label_links(scope, label, historical=history) as links:
                for link in links:
                    if not view.visible(link.target):
                        continue
                    if len(refs) == MAX_CANDIDATES:
                        raise WorkManagerError(
                            ErrorCode.QUERY_EVALUATION_LIMIT,
                            "Label membership exceeds the exact limit",
                        )
                    refs.append(link.target)
            return Page(
                refs[page.offset : page.offset + page.limit],
                len(refs),
                page.limit,
                page.offset,
            )
