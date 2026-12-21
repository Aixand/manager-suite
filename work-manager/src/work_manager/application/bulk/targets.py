from uuid import UUID

from pydantic import ValidationError

from work_manager.application.bulk.models import (
    BULK_TARGET,
    BulkTargetInput,
    BulkTargets,
    SelectedWork,
)
from work_manager.application.common import check_version
from work_manager.application.discovery.queries import (
    bound_session,
    matching,
    sort_matches,
)
from work_manager.application.discovery.tokens import fingerprint
from work_manager.application.discovery.validation import parse_query, query_document
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import WorkRepository
from work_manager.application.validation import CallerContext
from work_manager.core.discovery import DiscoveryVisibility, ResourceFamily
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef


def select_targets(
    repo: WorkRepository,
    scope: UUID,
    raw: BulkTargetInput,
    context: CallerContext,
    maximum: int,
    *,
    token: str | None = None,
    expected: bool = False,
) -> BulkTargets:
    spec = parse_query(raw["query"]) if "query" in raw else None
    try:
        request = BULK_TARGET.validate_python(raw)
    except ValidationError as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_BULK_COMMAND, "Invalid bulk target selection"
        ) from exc
    if ("identifiers" in request) == (spec is not None):
        raise WorkManagerError(
            ErrorCode.INVALID_BULK_COMMAND,
            "Choose either work identities or a work query",
        )
    limit = min(maximum, request.get("maximum_targets", maximum))
    if spec is not None and (
        spec.family is not ResourceFamily.WORK_ITEM
        or spec.visibility is not DiscoveryVisibility.AVAILABLE
    ):
        raise WorkManagerError(
            ErrorCode.INVALID_BULK_COMMAND,
            "Bulk mutation queries must select available work",
        )
    if spec is not None and expected and token is None:
        raise WorkManagerError(
            ErrorCode.BULK_SELECTION_STALE,
            "A reviewed query selection needs its selection token",
        )
    explicit: dict[UUID, int | None] = {}
    for entry in request.get("identifiers", []):
        identifier, version = (
            (entry, None)
            if isinstance(entry, UUID)
            else (entry["id"], entry.get("expected_version"))
        )
        previous = explicit.get(identifier)
        if previous is not None and version is not None and version != previous:
            raise WorkManagerError(
                ErrorCode.BULK_TARGET_CONFLICT,
                "One selected resource has conflicting expected versions",
            )
        explicit[identifier] = version if version is not None else previous
    if len(explicit) > limit:
        raise WorkManagerError(
            ErrorCode.BULK_TARGET_LIMIT_EXCEEDED, "Selection exceeds the target limit"
        )
    selection: JsonObject = {
        "maximum": limit,
        "query": query_document(spec) if spec is not None else None,
        "identifiers": [
            {"id": str(identifier), "version": version}
            for identifier, version in explicit.items()
        ],
    }
    try:
        session = bound_session(
            repo,
            scope,
            context,
            {"bulk_selection": selection},
            request.get("as_of"),
            token,
        )
    except WorkManagerError as exc:
        if token is None or exc.code is ErrorCode.WORKSPACE_NOT_FOUND:
            raise
        raise WorkManagerError(
            ErrorCode.BULK_SELECTION_STALE,
            "The reviewed bulk selection is no longer valid",
        ) from exc
    view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
    if spec is not None:
        try:
            matches = matching(repo, view, spec, session.evaluated_at)
        except WorkManagerError as exc:
            if exc.code is not ErrorCode.QUERY_EVALUATION_LIMIT:
                raise
            raise WorkManagerError(
                ErrorCode.BULK_TARGET_LIMIT_EXCEEDED,
                "Query exceeds the target evaluation limit",
            ) from exc
        if len(matches) > limit:
            raise WorkManagerError(
                ErrorCode.BULK_TARGET_LIMIT_EXCEEDED, "Query matched too many targets"
            )
        identifiers = [value.record.target.id for value in sort_matches(matches, spec)]
    else:
        identifiers = list(explicit)
    targets: list[SelectedWork] = []
    for identifier in identifiers:
        doc = view.require(ResourceRef(ResourceKind.WORK_ITEM, identifier))
        version = doc.get("version")
        if type(version) is not int:
            raise WorkManagerError(
                ErrorCode.HISTORY_INTEGRITY_ERROR,
                "A work item has no canonical version",
            )
        version_requirement = explicit.get(identifier)
        if version_requirement is not None:
            check_version(version_requirement, version)
        targets.append(SelectedWork(identifier, version))
    digest = fingerprint(
        {"members": [structured_document(target) for target in targets]}
    )
    if session.after is not None and digest != session.after:
        raise WorkManagerError(
            ErrorCode.BULK_SELECTION_STALE,
            "The reviewed work versions or population changed",
        )
    return BulkTargets(tuple(targets), session.read_cut, session.cursor(digest))
