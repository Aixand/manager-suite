from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError

from work_manager.application.discovery.adapters import (
    historical_in_view,
)
from work_manager.application.discovery.budget import SectionPlan, fit_context
from work_manager.application.discovery.context_models import (
    OPTIONS,
    PROFILE,
    PROFILES,
    REQUEST,
    ContextDiagnostic,
    ContextManifest,
    ContextOptions,
    ContextPackage,
    ContextProfile,
    ContextRequest,
    ProfileInput,
    Section,
)
from work_manager.application.discovery.queries import bound_session
from work_manager.application.discovery.reader import pinned_reader
from work_manager.application.discovery.sections import (
    ContextExpansion,
    SectionAssembler,
)
from work_manager.application.discovery.validation import ID
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.revisions import coverage_for
from work_manager.application.history.validation import (
    HistoricalAnchorInput,
    HistoryTarget,
    history_target,
)
from work_manager.application.intake.creation import caller_context
from work_manager.application.ports import Storage
from work_manager.application.validation import CallerContext, validate
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef

_PRIORITY = (
    Section.DEFINITION,
    Section.HISTORICAL,
    Section.BLOCKERS,
    Section.DEPENDENCIES,
    Section.CRITERIA,
    Section.OUTCOMES,
    Section.ACCEPTANCE,
    Section.LIFECYCLE,
    Section.DECISIONS,
    Section.FINDINGS,
    Section.ASSUMPTIONS,
    Section.RISKS,
    Section.DOCUMENTS,
)
_SECTION_ORDER = (*_PRIORITY, *(value for value in Section if value not in _PRIORITY))
_KNOWLEDGE = {
    Section.KNOWLEDGE,
    Section.DECISIONS,
    Section.FINDINGS,
    Section.ASSUMPTIONS,
    Section.RISKS,
    Section.DOCUMENTS,
}
_HISTORY = {
    Section.RECENT_ACTIVITY,
    Section.DEFINITION_CHANGES,
    Section.HISTORY,
    Section.HISTORICAL,
}
_ANCHOR_KEYS = {"resource_version", "definition_revision", "content_revision", "as_of"}


def _check_anchor(
    options: ContextOptions, required: bool
) -> HistoricalAnchorInput | None:
    anchor = options.get("historical_anchor")
    if anchor is not None or required:
        if anchor is None or len(_ANCHOR_KEYS & anchor.keys()) != 1:
            raise WorkManagerError(
                ErrorCode.UNSUPPORTED_HISTORICAL_QUERY,
                "Provide exactly one historical anchor",
            )
    if options.get("include_later") and anchor is None:
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_HISTORICAL_QUERY,
            "Later records require a historical anchor",
        )
    return anchor


def _context_error(exc: ValidationError) -> WorkManagerError:
    location = exc.errors(include_input=False, include_url=False)[0]["loc"]
    first = str(location[0]) if location else ""
    code = {
        "profile": ErrorCode.INVALID_CONTEXT_PROFILE,
        "include": ErrorCode.INVALID_CONTEXT_SECTION,
        "exclude": ErrorCode.INVALID_CONTEXT_SECTION,
        "section_offsets": ErrorCode.INVALID_CONTEXT_SECTION,
        "expansion": ErrorCode.INVALID_CONTEXT_EXPANSION,
        "budget": ErrorCode.INVALID_CONTEXT_BUDGET,
        "historical_anchor": ErrorCode.UNSUPPORTED_HISTORICAL_QUERY,
    }.get(first, ErrorCode.INVALID_CONTEXT_EXPANSION)
    return WorkManagerError(
        code, "Invalid context request", {"path": [str(part) for part in location]}
    )


def _options(options: ContextOptions | None) -> ContextOptions:
    try:
        return OPTIONS.validate_python({} if options is None else options)
    except ValidationError as exc:
        raise _context_error(exc) from exc


def _revision_number(document: JsonObject, key: str) -> int | None:
    value = document.get(key)
    return value if type(value) is int else None


@dataclass(slots=True)
class ContextOperations:
    _storage: Storage

    def list_context_profiles(self) -> tuple[ContextProfile, ...]:
        return tuple(PROFILES.values())

    def get_context_profile(self, name: ProfileInput) -> ContextProfile:
        try:
            return PROFILES[PROFILE.validate_python(name)]
        except ValidationError as exc:
            raise WorkManagerError(
                ErrorCode.INVALID_CONTEXT_PROFILE, "Unknown context profile"
            ) from exc

    def build_context(
        self,
        workspace_id: UUID,
        request: ContextRequest,
        *,
        context: CallerContext | None = None,
    ) -> ContextPackage:
        try:
            decoded = REQUEST.validate_python(request)
        except ValidationError as exc:
            raise _context_error(exc) from exc
        options = {
            key: value
            for key, value in decoded.items()
            if key not in {"subject", "project"}
        }
        return self._assemble_context(
            workspace_id,
            history_target(decoded["subject"]),
            OPTIONS.validate_python(options),
            project=decoded.get("project", False),
            default="implementation",
            context=context,
        )

    def get_resource_context(
        self,
        workspace_id: UUID,
        target: ResourceRef | HistoryTarget,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> ContextPackage:
        ref = history_target(target)
        return self._assemble_context(
            workspace_id,
            ref,
            _options(options),
            project=False,
            default="implementation"
            if ref.kind is ResourceKind.WORK_ITEM
            else "minimal",
            context=context,
        )

    def get_work_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> ContextPackage:
        return self.get_resource_context(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, validate(ID, work_item_id)),
            options,
            context=context,
        )

    def get_project_context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> ContextPackage:
        return self._assemble_context(
            workspace_id,
            ResourceRef(ResourceKind.WORK_ITEM, validate(ID, work_item_id)),
            _options(options),
            project=True,
            default="handover",
            context=context,
        )

    def _assemble_context(
        self,
        workspace_id: UUID,
        target: ResourceRef,
        options: ContextOptions,
        *,
        project: bool,
        default: ProfileInput,
        context: CallerContext | None,
    ) -> ContextPackage:
        scope = validate(ID, workspace_id)
        visibility = DiscoveryVisibility(options.get("visibility", "available"))
        profile = self.get_context_profile(options.get("profile", default))
        included = {Section(section) for section in options.get("include", [])}
        excluded = {Section(section) for section in options.get("exclude", [])}
        selected = (set(profile.sections) | included) - excluded
        if included & excluded or (
            profile.name == "historical" and selected != {Section.HISTORICAL}
        ):
            raise WorkManagerError(
                ErrorCode.INVALID_CONTEXT_SECTION,
                "Context section selection is incompatible with the profile",
            )
        if project and target.kind is not ResourceKind.WORK_ITEM:
            raise WorkManagerError(
                ErrorCode.INVALID_CONTEXT_EXPANSION,
                "Project context requires a work item",
            )
        anchor = _check_anchor(options, Section.HISTORICAL in selected)
        budget = options.get("budget", {})
        expansion = options.get("expansion", {})
        maximum_depth = budget.get("maximum_depth", 3)
        offsets = {
            Section(name): offset
            for name, offset in options.get("section_offsets", {}).items()
        }
        limits = {
            Section(name): size
            for name, size in budget.get("section_limits", {}).items()
        }
        if offsets.keys() - selected:
            raise WorkManagerError(
                ErrorCode.INVALID_CONTEXT_SECTION,
                "Continuation references an unselected section",
            )
        critical_offset = options.get("critical_offset", 0)
        with self._storage.transaction() as repo:
            session = bound_session(
                repo,
                scope,
                caller_context(context),
                {
                    "target": structured_document(target),
                    "options": structured_document(options),
                    "project": project,
                    "profile": profile.name,
                },
                options.get("as_of"),
                None,
                bind_history_visibility=True,
            )
            view = DiscoveryView(repo, scope, visibility)
            reader = pinned_reader(repo)
            assembler = SectionAssembler(
                reader,
                view,
                target,
                ContextExpansion(
                    min(
                        maximum_depth,
                        expansion.get("ancestor_depth", profile.ancestor_depth),
                    ),
                    min(
                        maximum_depth,
                        expansion.get("descendant_depth", profile.descendant_depth),
                    ),
                    min(
                        maximum_depth,
                        expansion.get("dependency_depth", profile.dependency_depth),
                    ),
                    project,
                    anchor,
                    options.get("include_later", False),
                    session.read_cut.evaluated_at,
                ),
            )
            document = assembler.document
            version = _revision_number(document, "version")
            definition = _revision_number(document, "definition_revision")
            content = _revision_number(document, "content_revision")
            history_complete: bool | None = None
            mandatory: tuple[ContextDiagnostic, ...] = ()
            critical: tuple[ContextDiagnostic, ...] = ()
            critical_more = False
            critical_unavailable = False
            if profile.name == "historical" and anchor is not None:
                history = historical_in_view(
                    reader, view, target, anchor, options.get("include_later", False)
                )
                revision = history.state.revision if history.state else None
                version = revision.resource_version if revision else None
                definition = revision.definition_revision if revision else None
                content = revision.content_revision if revision else None
                history_complete = not history.coverage_missing
            else:
                mandatory, critical, critical_more, critical_unavailable = (
                    assembler.critical(critical_offset)
                )
                if selected & _HISTORY and target.kind in {
                    ResourceKind.WORK_ITEM,
                    ResourceKind.KNOWLEDGE_RECORD,
                }:
                    history_complete = coverage_for(repo, scope, target).complete
            if history_complete is False:
                mandatory += (
                    ContextDiagnostic(
                        "history_coverage_incomplete",
                        "Some historical state is unavailable.",
                        True,
                    ),
                )
            plans: dict[Section, SectionPlan] = {}
            for section in _SECTION_ORDER:
                if section not in selected:
                    continue
                default_limit = 20
                if section in _KNOWLEDGE:
                    default_limit = expansion.get(
                        "knowledge_limit", profile.knowledge_limit or 20
                    )
                elif section in _HISTORY:
                    default_limit = expansion.get(
                        "history_limit", profile.history_limit or 10
                    )
                limit = (
                    min(limits.get(section, default_limit), default_limit)
                    if section in _KNOWLEDGE | _HISTORY
                    else limits.get(section, default_limit)
                )
                plans[section] = assembler.plan(section, limit, offsets.get(section, 0))
            package = ContextPackage(
                target,
                version,
                definition,
                content,
                profile.name,
                profile.version,
                session.read_cut,
                {},
                mandatory,
                ContextManifest(
                    (), (), 1, 0, 0, False, (), history_complete, True, None
                ),
            )
            return fit_context(
                package,
                plans,
                budget,
                critical,
                critical_more=critical_more,
                critical_unavailable=critical_unavailable,
                critical_offset=critical_offset,
            )
