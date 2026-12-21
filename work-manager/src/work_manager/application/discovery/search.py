import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError

from work_manager.application.common import require_writable_workspace
from work_manager.application.discovery.fields import MAX_CANDIDATES, TEXT_FAMILIES
from work_manager.application.discovery.queries import (
    bound_session,
    execution,
    matching,
    page_items,
)
from work_manager.application.discovery.validation import (
    ID,
    SEARCH,
    FamilyInput,
    QuerySpecInput,
    SearchInput,
    VisibilityInput,
    parse_query,
    query_document,
)
from work_manager.application.discovery.values import snapshot_text
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import RequestScope, Storage
from work_manager.application.validation import CallerContext, validate
from work_manager.core.discovery import (
    DiscoveryVisibility,
    QueryAll,
    QueryPage,
    QuerySpec,
    ResourceFamily,
    SearchDocument,
    SearchHit,
    SearchIndexIntegrity,
)
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef

_PART = re.compile(r'"([^"\r\n]*)"|([^\s"]+)')
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class SearchTerms:
    phrases: tuple[str, ...]
    text: str

    @property
    def match(self) -> str:
        return " AND ".join('"' + value + '"' for value in self.phrases)


def search_terms(raw: str) -> SearchTerms:
    source = unicodedata.normalize("NFC", raw).strip()
    phrases: list[str] = []
    end = 0
    for part in _PART.finditer(source):
        if source[end : part.start()].strip():
            raise WorkManagerError(
                ErrorCode.INVALID_SEARCH_REQUEST,
                "Search phrases require balanced quotes",
            )
        end = part.end()
        quoted, plain = part.groups()
        terms = _WORD.findall(quoted if quoted is not None else plain)
        if quoted is not None:
            if not terms:
                raise WorkManagerError(
                    ErrorCode.INVALID_SEARCH_REQUEST, "Search phrase is empty"
                )
            phrases.append(" ".join(terms))
        else:
            phrases.extend(terms)
    if (
        source[end:].strip()
        or not 1 <= len(phrases) <= 24
        or sum(len(term) for term in phrases) > 512
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_SEARCH_REQUEST,
            "Search requires bounded terms and balanced quotes",
        )
    return SearchTerms(tuple(dict.fromkeys(phrases)), source)


def _normalized(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value).casefold()
    return " ".join(
        _WORD.findall(
            "".join(char for char in folded if not unicodedata.combining(char))
        )
    )


def _text(document: JsonObject, *fields: str) -> str:
    for field in fields:
        value = document.get(field)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _clip(value: str, size: int) -> str:
    content = value.encode("utf-8")
    return (
        value
        if len(content) <= size
        else content[: size - 3].decode("utf-8", "ignore") + "…"
    )


def _hit(
    view: DiscoveryView,
    source: SearchDocument,
    terms: SearchTerms,
    include_excerpt: bool,
) -> SearchHit | None:
    target = ResourceRef(ResourceKind(source.family.value), source.resource_id)
    record = view.record(target, source.family)
    if record is None:
        return None
    version = record.document.get("version")
    if source.resource_version is not None and source.resource_version != version:
        return None
    title = _text(source.fields, "title", "summary")
    summary = _text(
        source.fields,
        "summary",
        "description",
        "content",
        "decision",
        "observation",
        "statement",
    )
    exact = bool(title) and _normalized(title) == _normalized(terms.text)
    matches = source.matched_fields
    score = (
        (1_000 if exact else 0)
        + (100 if "title" in matches else 0)
        + (20 if "summary" in matches else 0)
        + len(matches)
    )
    excerpt = _text(
        source.fields, *(field for field in matches if field != "title"), *matches
    )
    return SearchHit(
        target,
        source.family,
        _clip(title, 240),
        _clip(summary, 360),
        matches,
        score,
        version if isinstance(version, int) else None,
        _clip(excerpt, 480) if include_excerpt and excerpt else None,
    )


def _historical_documents(
    population: list[JsonObject], terms: SearchTerms
) -> list[SearchDocument]:
    result: list[SearchDocument] = []
    fragments = tuple(_normalized(value) for value in terms.phrases)
    for document in population:
        body = snapshot_text(document)
        if body is None:
            continue
        haystack = " " + _normalized(body) + " "
        if not all(" " + term + " " in haystack for term in fragments):
            continue
        snapshot = document.get("snapshot")
        index = document.get("id")
        if not isinstance(snapshot, dict) or not isinstance(index, str):
            continue
        definition = snapshot.get("definition")
        if isinstance(definition, dict):
            snapshot = definition
        title = _text(snapshot, "title", "name")
        title_words = " " + _normalized(title) + " "
        fields = (
            ("title", "snapshot_text")
            if any(" " + term + " " in title_words for term in fragments)
            else ("snapshot_text",)
        )
        result.append(
            SearchDocument(
                ResourceFamily.REVISION,
                UUID(index),
                None,
                {
                    "title": title,
                    "snapshot_text": body,
                },
                fields,
            )
        )
    return result


def _indexed_documents(
    view: DiscoveryView, terms: SearchTerms, families: tuple[ResourceFamily, ...]
) -> list[SearchDocument]:
    documents: list[SearchDocument] = []
    if not families:
        return documents
    with view.repo.discovery_search_documents(
        view.scope, terms.match, families
    ) as candidates:
        for source in candidates:
            target = ResourceRef(ResourceKind(source.family.value), source.resource_id)
            if not view.visible(target):
                continue
            if len(documents) == MAX_CANDIDATES:
                raise WorkManagerError(
                    ErrorCode.SEARCH_LIMIT_EXCEEDED,
                    "Search matches exceed the exact candidate limit",
                )
            documents.append(source)
    return documents


@dataclass(slots=True)
class SearchOperations:
    _storage: Storage

    def search_resources(
        self,
        workspace_id: UUID,
        text: str,
        families: list[FamilyInput],
        filters: dict[FamilyInput, QuerySpecInput] | None = None,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        visibility: VisibilityInput = "available",
        include_excerpt: bool = False,
        historical: bool = False,
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[SearchHit]:
        try:
            data = SEARCH.validate_python(
                {
                    "text": text,
                    "families": families,
                    "filters": filters or {},
                    "visibility": visibility,
                    "historical": historical,
                    "include_excerpt": include_excerpt,
                }
            )
        except ValidationError as exc:
            family_error = any(
                len(error["loc"]) > 1 and error["loc"][0] == "families"
                for error in exc.errors()
            )
            code = (
                ErrorCode.UNSUPPORTED_SEARCH_FAMILY
                if family_error
                else ErrorCode.INVALID_SEARCH_REQUEST
            )
            raise WorkManagerError(code, "Invalid search request") from exc
        return self._search_resources(
            workspace_id, data, page_size, cursor, as_of, context
        )

    def _search_resources(
        self,
        workspace_id: UUID,
        request: SearchInput,
        page_size: int | None,
        cursor: str | None,
        as_of: datetime | None,
        context: CallerContext | None,
    ) -> QueryPage[SearchHit]:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        limit, after, at = execution(page_size, cursor, as_of)
        terms = search_terms(request["text"])
        families = tuple(
            sorted({ResourceFamily(value) for value in request["families"]})
        )
        mode = DiscoveryVisibility(request.get("visibility", "available"))
        excerpts = request.get("include_excerpt", False)
        filters: dict[ResourceFamily, QuerySpec] = {}
        for key, value in request.get("filters", {}).items():
            spec = parse_query(value)
            if spec.family.value != key or spec.family not in families:
                raise WorkManagerError(
                    ErrorCode.INVALID_SEARCH_REQUEST,
                    "Search filter must target a selected family",
                )
            if spec.sort or ("visibility" in value and spec.visibility != mode):
                raise WorkManagerError(
                    ErrorCode.INVALID_SEARCH_REQUEST,
                    "Search filters use one visibility and relevance order",
                )
            filters[spec.family] = replace(spec, visibility=mode)
        if any(
            family not in TEXT_FAMILIES and family is not ResourceFamily.REVISION
            for family in families
        ):
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_SEARCH_FAMILY,
                "One or more families are not searchable",
            )
        if ResourceFamily.REVISION in families and not request.get("historical", False):
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_HISTORICAL_QUERY,
                "Explicit historical mode is required",
            )
        effective: JsonObject = {
            "search": list(terms.phrases),
            "search_text": terms.text,
            "families": [value.value for value in families],
            "visibility": mode.value,
            "include_excerpt": excerpts,
            "historical": request.get("historical", False),
            "filters": {
                family.value: query_document(value) for family, value in filters.items()
            },
        }
        with self._storage.transaction() as repo:
            work = bound_session(
                repo,
                scope,
                ctx,
                effective,
                at,
                after,
                bind_history_visibility=True,
            )
            view = DiscoveryView(repo, scope, mode)
            indexed = tuple(value for value in families if value in TEXT_FAMILIES)
            documents = _indexed_documents(view, terms, indexed)
            if ResourceFamily.REVISION in families:
                historical_spec = filters.get(
                    ResourceFamily.REVISION,
                    QuerySpec(1, ResourceFamily.REVISION, QueryAll(()), (), mode),
                )
                resources = matching(repo, view, historical_spec, work.evaluated_at)
                documents.extend(
                    _historical_documents(
                        [value.record.document for value in resources], terms
                    )
                )
            allowed = self._search_filters(
                repo, view, filters, documents, work.evaluated_at
            )
            hits: dict[ResourceRef, SearchHit] = {}
            for source in documents:
                if (
                    source.family in allowed
                    and source.resource_id not in allowed[source.family]
                ):
                    continue
                value = _hit(view, source, terms, excerpts)
                if value is None:
                    continue
                previous = hits.get(value.target)
                if previous is None or value.score > previous.score:
                    hits[value.target] = value
            ordered = sorted(
                hits.values(),
                key=lambda value: (-value.score, value.family.value, value.target.id),
            )
            return page_items(
                ordered,
                work,
                limit,
                lambda value: f"{value.family.value}:{value.target.id.hex}",
            )

    @staticmethod
    def _search_filters(
        repo: RequestScope,
        view: DiscoveryView,
        filters: dict[ResourceFamily, QuerySpec],
        documents: list[SearchDocument],
        at: datetime,
    ) -> dict[ResourceFamily, set[UUID]]:
        return {
            family: {
                value.record.target.id
                for value in matching(
                    repo,
                    view,
                    spec,
                    at,
                    identifiers=tuple(
                        sorted(
                            {
                                doc.resource_id
                                for doc in documents
                                if doc.family is family
                            }
                        )
                    ),
                )
            }
            for family, spec in filters.items()
        }

    def search_work_items(
        self,
        workspace_id: UUID,
        text: str,
        filters: QuerySpecInput | None = None,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        visibility: VisibilityInput = "available",
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[SearchHit]:
        return self.search_resources(
            workspace_id,
            text,
            ["work_item"],
            {"work_item": filters} if filters is not None else None,
            page_size=page_size,
            cursor=cursor,
            visibility=visibility,
            as_of=as_of,
            context=context,
        )

    def search_knowledge_records(
        self,
        workspace_id: UUID,
        text: str,
        filters: QuerySpecInput | None = None,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        visibility: VisibilityInput = "available",
        as_of: datetime | None = None,
        context: CallerContext | None = None,
    ) -> QueryPage[SearchHit]:
        return self.search_resources(
            workspace_id,
            text,
            ["knowledge_record"],
            {"knowledge_record": filters} if filters is not None else None,
            page_size=page_size,
            cursor=cursor,
            visibility=visibility,
            as_of=as_of,
            context=context,
        )

    def rebuild_search_index(
        self,
        workspace_id: UUID,
        context: CallerContext | None = None,
    ) -> SearchIndexIntegrity:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        with self._storage.transaction(write=True) as repo:
            bound_session(
                repo, scope, ctx, {"operation": "rebuild_search_index"}, None, None
            )
            view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
            require_writable_workspace(view.workspace)
            return repo.discovery_rebuild_index(scope)

    def check_search_index_integrity(
        self,
        workspace_id: UUID,
        context: CallerContext | None = None,
    ) -> SearchIndexIntegrity:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        with self._storage.transaction() as repo:
            bound_session(
                repo,
                scope,
                ctx,
                {"operation": "check_search_index_integrity"},
                None,
                None,
            )
            return repo.discovery_index_integrity(scope)
