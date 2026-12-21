from dataclasses import dataclass, replace
from datetime import datetime
from typing import Annotated, Literal, NotRequired
from uuid import UUID

from pydantic import Field, TypeAdapter, ValidationError, with_config
from typing_extensions import TypedDict

from work_manager.application.common import (
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.discovery.fields import REGISTRY
from work_manager.application.discovery.queries import DiscoveryQueries
from work_manager.application.discovery.validation import (
    ID,
    SPEC,
    STRICT,
    MetricInput,
    QuerySpecInput,
    parse_query,
    query_document,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.queries import HistoryQuery
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import (
    ProductivityContextStore,
    Storage,
    WorkRepository,
)
from work_manager.application.productivity import (
    BoundStorage,
    amend_productivity,
    find_productivity,
    map_page,
    new_productivity,
    record_productivity,
)
from work_manager.application.queries import Page, PageQuery
from work_manager.application.validation import (
    CallerContext,
    Name,
    Pagination,
    Text,
    Version,
    validate,
)
from work_manager.core.discovery import (
    DiscoveryRecord,
    QueryAggregation,
    QueryPage,
    QuerySpec,
    ResourceFamily,
)
from work_manager.core.history import Revision
from work_manager.core.outcome_documents import structured_document
from work_manager.core.productivity import ProductivityRecord
from work_manager.core.shared import ActivityType, JsonObject, ResourceKind

Layout = Literal["list", "table", "board", "tree", "calendar", "timeline"]


@with_config(STRICT)
class ViewPresentation(TypedDict):
    layout: Layout
    group_by: NotRequired[str]
    visible_fields: NotRequired[Annotated[list[str], Field(max_length=40)]]


@with_config(STRICT)
class CreateSavedView(TypedDict):
    name: Name
    filter: QuerySpecInput
    description: NotRequired[Text]
    presentation: NotRequired[ViewPresentation | None]


@with_config(STRICT)
class SavedViewPatch(TypedDict, total=False):
    name: Name
    description: Text
    filter: QuerySpecInput
    presentation: ViewPresentation | None


@with_config(STRICT)
class SavedViewQuery(Pagination, total=False):
    include_archived: bool


@dataclass(frozen=True, slots=True)
class SavedView:
    id: UUID
    workspace_id: UUID
    name: str
    description: str
    filter: JsonObject
    presentation: ViewPresentation | None
    version: int
    archived: bool
    created_by: UUID
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class SavedViewContext:
    view: SavedView
    query: QuerySpec | None
    diagnostics: tuple[str, ...]
    revisions: Page[Revision]


_PRESENTATION = TypeAdapter(ViewPresentation)
_CREATE = TypeAdapter(CreateSavedView)
_PATCH = TypeAdapter(SavedViewPatch)
_LIST = TypeAdapter(SavedViewQuery)
_NAME = TypeAdapter(Name)
_VERSION = TypeAdapter(Version)
_KIND = ResourceKind.SAVED_VIEW
_ACTIVE = frozenset({"active"})


def _stored(value: ProductivityRecord) -> SavedView:
    query = value.payload.get("filter")
    presentation = value.payload.get("presentation")
    summary = value.payload.get("description", "")
    return SavedView(
        value.target.id,
        value.workspace_id,
        value.name,
        str(summary),
        query if isinstance(query, dict) else {},
        _PRESENTATION.validate_python(presentation)
        if presentation is not None
        else None,
        value.version,
        value.state == "archived",
        value.created_by,
        value.created_at,
        value.updated_at,
    )


def _view(
    repo: ProductivityContextStore,
    scope: UUID,
    view_id: UUID,
    *,
    include_archived: bool = False,
) -> ProductivityRecord:
    return find_productivity(
        repo,
        scope,
        _KIND,
        view_id,
        ErrorCode.SAVED_VIEW_NOT_FOUND,
        states=None if include_archived else _ACTIVE,
    )


def _check_presentation(
    query: QuerySpec,
    presentation: ViewPresentation | None,
) -> None:
    if presentation is None:
        return
    field = presentation.get("group_by")
    layout = presentation["layout"]
    available = REGISTRY[query.family]
    if (field is None and layout == "board") or (
        field is not None and (field not in available or not available[field].groupable)
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_VIEW_GROUPING, "Unsupported view grouping"
        )
    columns = presentation.get("visible_fields", [])
    if len(set(columns)) != len(columns) or any(
        column not in available for column in columns
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_VIEW_CONFIGURATION,
            "A displayed field is unavailable for the query family",
        )
    if (
        layout == "tree"
        and query.family not in {ResourceFamily.WORK_ITEM, ResourceFamily.COLLECTION}
    ) or (
        layout in {"calendar", "timeline"}
        and query.family is not ResourceFamily.WORK_ITEM
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_VIEW_CONFIGURATION,
            "The layout requires structural or planned work",
        )


def _view_payload(
    query: QuerySpec, description: str, presentation: ViewPresentation | None
) -> JsonObject:
    return {
        "description": description,
        "filter": query_document(query),
        "presentation": structured_document(presentation)
        if presentation is not None
        else None,
    }


def _configuration_error(exc: ValidationError) -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.INVALID_VIEW_CONFIGURATION,
        "Invalid saved view configuration",
        {"path": [str(part) for part in exc.errors(include_input=False)[0]["loc"]]},
    )


@dataclass(slots=True)
class SavedViewOperations:
    _storage: Storage

    def validate_saved_view(
        self,
        filter: QuerySpecInput,
        presentation: ViewPresentation | None = None,
    ) -> QuerySpec:
        query = parse_query(filter)
        try:
            configured = (
                _PRESENTATION.validate_python(presentation)
                if presentation is not None
                else None
            )
        except ValidationError as exc:
            raise _configuration_error(exc) from exc
        _check_presentation(query, configured)
        return query

    def create_saved_view(
        self,
        workspace_id: UUID,
        command: CreateSavedView,
        *,
        context: CallerContext | None = None,
    ) -> SavedView:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        query = parse_query(command["filter"]) if "filter" in command else None
        try:
            options = _CREATE.validate_python(command)
        except ValidationError as exc:
            raise _configuration_error(exc) from exc
        if query is None:
            raise WorkManagerError(
                ErrorCode.INVALID_VIEW_CONFIGURATION, "A saved query is required"
            )
        presentation = options.get("presentation")
        _check_presentation(query, presentation)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            value = new_productivity(
                scope,
                _KIND,
                options["name"],
                "active",
                actor,
                _view_payload(query, options.get("description", ""), presentation),
            )
            return _stored(
                record_productivity(
                    repo, value, actor, ctx, ActivityType.SAVED_VIEW_CREATED
                )
            )

    def get_saved_view(
        self, workspace_id: UUID, view_id: UUID, *, include_archived: bool = False
    ) -> SavedView:
        scope, target = validate(ID, workspace_id), validate(ID, view_id)
        with self._storage.transaction() as repo:
            return _stored(
                _view(repo, scope, target, include_archived=include_archived)
            )

    def list_saved_views(
        self, workspace_id: UUID, query: SavedViewQuery | None = None
    ) -> Page[SavedView]:
        scope, opts = validate(ID, workspace_id), validate(_LIST, query or {})
        spec = PageQuery(limit=opts.get("limit", 50), offset=opts.get("offset", 0))
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            page = repo.productivity_list(
                scope,
                _KIND,
                spec,
                state=None if opts.get("include_archived") else "active",
            )
            return map_page(page, [_stored(value) for value in page.items])

    def update_saved_view(
        self,
        workspace_id: UUID,
        view_id: UUID,
        patch: SavedViewPatch,
        expected_version: int,
        *,
        context: CallerContext | None = None,
    ) -> SavedView:
        scope, target, version = (
            validate(ID, workspace_id),
            validate(ID, view_id),
            validate(_VERSION, expected_version),
        )
        query = parse_query(patch["filter"]) if "filter" in patch else None
        try:
            options = _PATCH.validate_python(patch)
        except ValidationError as exc:
            raise _configuration_error(exc) from exc
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            record = _view(repo, scope, target)
            view = _stored(record)
            effective = query if query is not None else parse_query(view.filter)
            presentation = options.get("presentation", view.presentation)
            _check_presentation(effective, presentation)
            proposed = replace(
                record,
                name=options.get("name", view.name),
                payload=_view_payload(
                    effective,
                    options.get("description", view.description),
                    presentation,
                ),
            )
            return _stored(
                amend_productivity(
                    repo,
                    record,
                    proposed,
                    version,
                    actor,
                    ctx,
                    ActivityType.SAVED_VIEW_UPDATED,
                )
            )

    def duplicate_saved_view(
        self,
        workspace_id: UUID,
        view_id: UUID,
        *,
        name: str | None = None,
        context: CallerContext | None = None,
    ) -> SavedView:
        scope, target, ctx = (
            validate(ID, workspace_id),
            validate(ID, view_id),
            caller_context(context),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            previous = _view(repo, scope, target, include_archived=True)
            view = _stored(previous)
            query = parse_query(view.filter)
            _check_presentation(query, view.presentation)
            copied = new_productivity(
                scope,
                _KIND,
                validate(_NAME, name if name is not None else view.name),
                "active",
                actor,
                _view_payload(query, view.description, view.presentation),
            )
            return _stored(
                record_productivity(
                    repo, copied, actor, ctx, ActivityType.SAVED_VIEW_DUPLICATED
                )
            )

    def archive_saved_view(
        self,
        workspace_id: UUID,
        view_id: UUID,
        expected_version: int,
        *,
        context: CallerContext | None = None,
    ) -> SavedView:
        return self._saved_view_state(
            workspace_id,
            view_id,
            expected_version,
            "archived",
            ActivityType.SAVED_VIEW_ARCHIVED,
            context,
        )

    def restore_saved_view(
        self,
        workspace_id: UUID,
        view_id: UUID,
        expected_version: int,
        *,
        context: CallerContext | None = None,
    ) -> SavedView:
        return self._saved_view_state(
            workspace_id,
            view_id,
            expected_version,
            "active",
            ActivityType.SAVED_VIEW_RESTORED,
            context,
        )

    def _saved_view_state(
        self,
        workspace_id: UUID,
        view_id: UUID,
        expected: int,
        state: str,
        event: ActivityType,
        context: CallerContext | None,
    ) -> SavedView:
        scope, target, version = (
            validate(ID, workspace_id),
            validate(ID, view_id),
            validate(_VERSION, expected),
        )
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            value = _view(repo, scope, target, include_archived=True)
            return _stored(
                amend_productivity(
                    repo, value, replace(value, state=state), version, actor, ctx, event
                )
            )

    def execute_saved_view(
        self,
        workspace_id: UUID,
        view_id: UUID,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[DiscoveryRecord]:
        scope, target = validate(ID, workspace_id), validate(ID, view_id)
        with self._storage.transaction() as repo:
            view = _stored(_view(repo, scope, target))
            return self._execute_saved_query(
                repo, view, page_size, cursor, as_of, context
            )

    @staticmethod
    def _execute_saved_query(
        repo: WorkRepository,
        view: SavedView,
        page_size: int | None,
        cursor: str | None,
        as_of: datetime | None,
        context: CallerContext | None,
    ) -> QueryPage[DiscoveryRecord]:
        query = parse_query(view.filter)
        reader = _ViewQueryExecutor(BoundStorage(repo))
        return reader.run(view, query, page_size, cursor, as_of, context)

    def aggregate_saved_view(
        self,
        workspace_id: UUID,
        view_id: UUID,
        *,
        group_by: list[str] | None = None,
        metrics: list[MetricInput] | None = None,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryAggregation:
        scope, target = validate(ID, workspace_id), validate(ID, view_id)
        with self._storage.transaction() as repo:
            view = _stored(_view(repo, scope, target))
            query = SPEC.validate_python(query_document(parse_query(view.filter)))
            return DiscoveryQueries(BoundStorage(repo)).aggregate_resources(
                scope,
                {
                    "query": query,
                    "group_by": group_by or [],
                    "metrics": metrics
                    if metrics is not None
                    else [{"operation": "count"}],
                },
                as_of=as_of,
                context=context,
            )

    def get_saved_view_context(
        self,
        workspace_id: UUID,
        view_id: UUID,
        *,
        limit: int = 20,
        include_archived: bool = False,
    ) -> SavedViewContext:
        scope, target = validate(ID, workspace_id), validate(ID, view_id)
        maximum = validate(
            TypeAdapter(Annotated[int, Field(ge=1, le=100, strict=True)]), limit
        )
        with self._storage.transaction() as repo:
            record = _view(repo, scope, target, include_archived=include_archived)
            view = _stored(record)
            revisions = repo.history_revisions(
                scope, record.target, HistoryQuery(limit=maximum)
            )
            try:
                return SavedViewContext(view, parse_query(view.filter), (), revisions)
            except WorkManagerError as exc:
                return SavedViewContext(view, None, (exc.code.value,), revisions)


class _ViewQueryExecutor(DiscoveryQueries):
    def run(
        self,
        view: SavedView,
        query: QuerySpec,
        page_size: int | None,
        cursor: str | None,
        as_of: datetime | None,
        context: CallerContext | None,
    ) -> QueryPage[DiscoveryRecord]:
        return self._query_resources(
            view.workspace_id,
            query,
            page_size,
            cursor,
            as_of,
            context,
            binding={"view_id": str(view.id), "version": view.version},
        )
