from collections import Counter
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from work_manager.application.discovery.context import ContextOperations
from work_manager.application.discovery.context_models import ContextOptions, Section
from work_manager.application.discovery.redaction import redact_context
from work_manager.application.documentation.resources import (
    documentation_view,
    inline,
    markdown_export,
    object_value,
    reference_markdown,
    text_value,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import Storage
from work_manager.application.productivity import BoundStorage
from work_manager.application.queries import HierarchyPage
from work_manager.application.validation import CallerContext, validate
from work_manager.application.visibility import ID, LIMIT, VisibilityInput
from work_manager.core.documentation import DocumentationExport
from work_manager.core.history_links import ref_for
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef

_ProjectReport = Literal[
    "overview", "handover", "status", "change_log", "issues", "technical_debt"
]


def _listed(
    values: tuple[JsonObject, ...], *, family: ResourceKind | None = None
) -> str:
    lines: list[str] = []
    for value in values:
        source = object_value(value.get("record")) or value
        label = next(
            (
                text_value(source.get(key))
                for key in (
                    "title",
                    "name",
                    "summary",
                    "statement",
                    "reason",
                    "message",
                    "event_type",
                    "status",
                    "kind",
                )
                if isinstance(source.get(key), str) and source[key]
            ),
            "",
        )
        identifier = text_value(source.get("id")) or text_value(
            source.get("work_item_id")
        )
        ref = (
            f"`{family.value}:{identifier}`"
            if family is not None and identifier
            else f"`{identifier}`"
            if identifier
            else ""
        )
        recorded = text_value(source.get("occurred_at"))
        if line := " · ".join(part for part in (inline(label), ref, recorded) if part):
            lines.append("- " + line)
    return "\n".join(lines)


@dataclass(slots=True)
class ProjectDocumentation:
    _storage: Storage

    def _project_document(
        self,
        workspace_id: UUID,
        project_id: UUID,
        report: _ProjectReport,
        options: ContextOptions | None,
        context: CallerContext | None,
        label_id: UUID | None = None,
    ) -> DocumentationExport:
        scope, identifier = validate(ID, workspace_id), validate(ID, project_id)
        label = (
            ResourceRef(ResourceKind.LABEL, validate(ID, label_id))
            if label_id is not None
            else None
        )
        requested: ContextOptions = {**(options or {})}
        if options is None or "profile" not in options:
            requested["profile"] = "handover"
        if report == "handover":
            requested["include"] = list(
                dict.fromkeys(
                    [
                        *requested.get("include", []),
                        *(
                            name
                            for name in ("assumptions", "results")
                            if name not in requested.get("exclude", [])
                        ),
                    ]
                )
            )
        target = ResourceRef(ResourceKind.WORK_ITEM, identifier)
        with self._storage.transaction() as repo:
            package = ContextOperations(BoundStorage(repo)).get_project_context(
                scope,
                identifier,
                requested,
                context=context,
            )
            view = documentation_view(
                repo, scope, requested.get("visibility", "available"), context
            )
            root = redact_context(view, view.require(target))
            sections = {key: section.data for key, section in package.sections.items()}
            descendants = sections.get(Section.DESCENDANTS, ())
            work = (root, *descendants)
            if label is not None:
                view.require(label)
                work = tuple(
                    doc
                    for doc in work
                    if (ref := ref_for(ResourceKind.WORK_ITEM, doc.get("id")))
                    is not None
                    and label.id in repo.discovery_active_labels(scope, ref)
                )
            status_counts: Counter[str] = Counter()
            outstanding: list[JsonObject] = []
            selected: list[JsonObject] = []
            planning: list[str] = []
            for document in work:
                if (status_id := document.get("status_id")) and isinstance(
                    status_id, str
                ):
                    if (status := repo.get_status(scope, UUID(status_id))) is not None:
                        status_counts[status.category.value] += 1
                        if not status.category.terminal:
                            outstanding.append(document)
                if document.get("disposition") == "selected":
                    selected.append(document)
                if isinstance(plan := document.get("planning"), dict):
                    fields = [
                        f"{name.replace('_', ' ')} {plan[name]}"
                        for name in (
                            "priority",
                            "due_at",
                            "planned_start_at",
                            "planned_end_at",
                            "estimated_minutes",
                        )
                        if plan.get(name) is not None
                    ]
                    if fields:
                        planning.append(
                            f"- {inline(text_value(document.get('title')))} · "
                            + " · ".join(fields)
                        )
            heading = {
                "overview": "Project overview",
                "handover": "Project handover",
                "status": "Project status report",
                "change_log": "Change log",
                "issues": "Known issues",
                "technical_debt": "Technical debt",
            }[report]
            rendered = [
                (
                    "Purpose",
                    text_value(root.get("description"))
                    or text_value(root.get("intent")),
                ),
                (
                    "Generation context",
                    package.read_cut.evaluated_at.isoformat()
                    if "as_of" in requested
                    else "",
                ),
            ]
            if report == "change_log":
                rendered.extend(
                    (
                        (
                            "Recent recorded activity",
                            _listed(sections.get(Section.RECENT_ACTIVITY, ())),
                        ),
                        (
                            "History coverage",
                            "Historical coverage is incomplete."
                            if package.manifest.history_coverage_complete is False
                            else "",
                        ),
                    )
                )
            elif label is not None:
                rendered.extend(
                    (
                        ("Classification", f"`label:{label.id}`"),
                        (
                            "Work with this classification",
                            _listed(work, family=ResourceKind.WORK_ITEM),
                        ),
                        (
                            "Outstanding",
                            _listed(tuple(outstanding), family=ResourceKind.WORK_ITEM),
                        ),
                    )
                )
            else:
                rendered.extend(
                    (
                        (
                            "Work hierarchy",
                            _listed(descendants, family=ResourceKind.WORK_ITEM),
                        ),
                        (
                            "Recorded lifecycle",
                            "\n".join(
                                f"- {key} · {count}"
                                for key, count in sorted(status_counts.items())
                            ),
                        ),
                        (
                            "Outstanding work",
                            _listed(tuple(outstanding), family=ResourceKind.WORK_ITEM),
                        ),
                        (
                            "Selected work",
                            _listed(tuple(selected), family=ResourceKind.WORK_ITEM),
                        ),
                        ("Blockers", _listed(sections.get(Section.BLOCKERS, ()))),
                        ("Planning", "\n".join(planning)),
                    )
                )
                if report in {"status", "handover"}:
                    rendered.extend(
                        (
                            (
                                "Verification",
                                _listed(sections.get(Section.OUTCOMES, ())),
                            ),
                            (
                                "Acceptance",
                                "\n".join(
                                    f"- {value.get('state')}"
                                    + (
                                        " · recorded exception"
                                        if object_value(value.get("record")).get(
                                            "exception"
                                        )
                                        is not None
                                        else ""
                                    )
                                    for value in sections.get(Section.ACCEPTANCE, ())
                                ),
                            ),
                        )
                    )
                if report == "handover":
                    for section, title, kind in (
                        (
                            Section.DECISIONS,
                            "Applicable decisions",
                            ResourceKind.KNOWLEDGE_RECORD,
                        ),
                        (Section.FINDINGS, "Findings", ResourceKind.KNOWLEDGE_RECORD),
                        (
                            Section.ASSUMPTIONS,
                            "Assumptions",
                            ResourceKind.KNOWLEDGE_RECORD,
                        ),
                        (Section.RISKS, "Risks", ResourceKind.KNOWLEDGE_RECORD),
                        (
                            Section.RESULTS,
                            "Recorded implementation results",
                            ResourceKind.WORK_RESULT,
                        ),
                    ):
                        rendered.append(
                            (title, _listed(sections.get(section, ()), family=kind))
                        )
                    rendered.append(
                        ("References", reference_markdown(root.get("references")))
                    )
            if package.diagnostics:
                rendered.append(
                    (
                        "Coverage notes",
                        "\n".join(f"- {value.detail}" for value in package.diagnostics),
                    )
                )
            data: JsonObject = {
                "project": root,
                "work": list(work),
                "lifecycle_counts": dict(status_counts),
                "context": structured_document(package)
                if label is None
                else {
                    "manifest": structured_document(package.manifest),
                },
                "classification": structured_document(label)
                if label is not None
                else None,
            }
            return markdown_export(
                f"{heading} — {root.get('title')}",
                target,
                data,
                rendered,
                read_cut=package.read_cut,
                truncated=package.manifest.truncated,
            )

    def render_project_overview(
        self,
        workspace_id: UUID,
        project_id: UUID,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._project_document(
            workspace_id, project_id, "overview", options, context
        )

    def render_project_handover(
        self,
        workspace_id: UUID,
        project_id: UUID,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._project_document(
            workspace_id, project_id, "handover", options, context
        )

    def render_project_status_report(
        self,
        workspace_id: UUID,
        project_id: UUID,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._project_document(
            workspace_id, project_id, "status", options, context
        )

    def render_change_log(
        self,
        workspace_id: UUID,
        project_id: UUID,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._project_document(
            workspace_id, project_id, "change_log", options, context
        )

    def render_known_issues_report(
        self,
        workspace_id: UUID,
        project_id: UUID,
        label_id: UUID,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._project_document(
            workspace_id, project_id, "issues", options, context, label_id
        )

    def render_technical_debt_report(
        self,
        workspace_id: UUID,
        project_id: UUID,
        label_id: UUID,
        options: ContextOptions | None = None,
        *,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._project_document(
            workspace_id, project_id, "technical_debt", options, context, label_id
        )

    def render_release_summary(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        *,
        limit: int = 50,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        scope, identifier, size = (
            validate(ID, workspace_id),
            validate(ID, collection_id),
            validate(LIMIT, limit),
        )
        target = ResourceRef(ResourceKind.COLLECTION, identifier)
        with self._storage.transaction() as repo:
            view = documentation_view(repo, scope, visibility, context)
            collection = redact_context(view, view.require(target))
            if collection.get("kind") != "release":
                raise WorkManagerError(
                    ErrorCode.INVALID_DOCUMENTATION_SCOPE,
                    "A release collection is required",
                )
            page = repo.list_members(
                scope, HierarchyPage(limit=size), collection_id=identifier
            )
            data = tuple(
                redact_context(
                    view,
                    view.require(ResourceRef(ResourceKind.WORK_ITEM, member.item.id)),
                )
                for member in page.items
                if view.visible(
                    ResourceRef(ResourceKind.MEMBERSHIP, member.membership.id)
                )
            )
            return markdown_export(
                f"Release summary — {collection.get('name')}",
                target,
                {"collection": collection, "members": list(data)},
                (
                    ("Purpose", text_value(collection.get("description"))),
                    (
                        "Release membership",
                        _listed(data, family=ResourceKind.WORK_ITEM),
                    ),
                ),
                truncated=page.has_more,
            )
