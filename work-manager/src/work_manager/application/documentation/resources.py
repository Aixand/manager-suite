import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from work_manager.application.common import require_workspace, resolve_caller
from work_manager.application.discovery.adapters import (
    KnowledgeDiscoveryInput,
    applicable_in_view,
)
from work_manager.application.discovery.fields import MAX_CANDIDATES
from work_manager.application.discovery.reader import pinned_reader
from work_manager.application.discovery.redaction import redact_context
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.knowledge.queries import KnowledgeQuery
from work_manager.application.knowledge.rules import decision_details
from work_manager.application.ports import (
    KnowledgeRelationshipStore,
    Storage,
    WorkRepository,
)
from work_manager.application.queries import PageQuery, RelationshipQuery, Visibility
from work_manager.application.validation import CallerContext, Version, validate
from work_manager.application.visibility import ID, LIMIT, VISIBILITY, VisibilityInput
from work_manager.core.discovery import DiscoveryVisibility, QueryReadCut
from work_manager.core.documentation import DocumentationExport
from work_manager.core.knowledge import (
    DecisionStatus,
    DecisionType,
    KnowledgeKind,
    KnowledgeRecord,
    ScopeKind,
)
from work_manager.core.knowledge_documents import decision_markdown_sections
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import JsonObject, JsonValue, ResourceKind, ResourceRef

_VERSION = TypeAdapter(Version)
DecisionSelection = Literal["accepted", "proposed", "rejected", "superseded", "history"]
_SELECTION = TypeAdapter(DecisionSelection)


def inline(value: str) -> str:
    return " ".join(value.replace("`", "'").splitlines())


def text_value(value: JsonValue) -> str:
    return value if isinstance(value, str) else ""


def object_value(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def objects(value: JsonValue) -> Iterable[JsonObject]:
    return (
        (entry for entry in value if isinstance(entry, dict))
        if isinstance(value, list)
        else ()
    )


def reference_markdown(value: JsonValue) -> str:
    rows: list[str] = []
    for reference in objects(value):
        if uri := text_value(reference.get("uri")):
            title = text_value(reference.get("title"))
            rows.append(
                f"- {inline(title)} · `{inline(uri)}`"
                if title
                else f"- `{inline(uri)}`"
            )
    return "\n".join(rows)


def markdown_export(
    title: str,
    subject: ResourceRef,
    data: JsonObject,
    sections: Iterable[tuple[str, str]],
    *,
    read_cut: QueryReadCut | None = None,
    truncated: bool = False,
    csv: str | None = None,
) -> DocumentationExport:
    slug = (
        re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or subject.kind.value
    )
    parts = [f"# {inline(title)}", f"Source `{subject.kind}:{subject.id}`"]
    parts.extend(
        f"## {name}\n\n{content}" for name, content in sections if content.strip()
    )
    if truncated:
        parts.append("## Coverage\n\nThe report reached a configured output limit.")
    return DocumentationExport(
        title,
        subject,
        f"{slug}-{subject.id.hex}.md",
        "\n\n".join(parts) + "\n",
        data,
        read_cut,
        truncated,
        csv,
    )


def documentation_view(
    repo: WorkRepository,
    scope: UUID,
    visibility: VisibilityInput,
    ctx: CallerContext | None,
) -> DiscoveryView:
    require_workspace(repo, scope)
    resolve_caller(repo, scope, caller_context(ctx))
    return DiscoveryView(
        repo, scope, DiscoveryVisibility(validate(VISIBILITY, visibility))
    )


def version_info(document: JsonObject) -> str:
    values = (
        ("Resource version", document.get("version")),
        ("Definition revision", document.get("definition_revision")),
        ("Content revision", document.get("content_revision")),
    )
    return "\n".join(
        f"- {label} `{number}`" for label, number in values if type(number) is int
    )


def _decision_export(
    repo: KnowledgeRelationshipStore,
    view: DiscoveryView,
    decision: KnowledgeRecord,
    *,
    history: bool,
    limit: int,
) -> DocumentationExport:
    ref = ResourceRef(ResourceKind.KNOWLEDGE_RECORD, decision.id)
    state = decision_details(decision)
    current = redact_context(view, view.require(ref))
    body = current
    accepted = None
    if state.accepted_content_revision is not None:
        accepted = repo.get_decision_revision(
            view.scope, decision.id, state.accepted_content_revision
        )
        if accepted is None:
            raise WorkManagerError(
                ErrorCode.DECISION_SNAPSHOT_NOT_FOUND,
                "Accepted decision snapshot is unavailable",
            )
        body = redact_context(view, accepted.snapshot)
    links = repo.list_relationships(
        view.scope, RelationshipQuery(knowledge_record_id=decision.id, limit=limit)
    )
    related: dict[ResourceRef, JsonObject] = {}
    for relation in links.items:
        if view.visible(ResourceRef(ResourceKind.RELATIONSHIP, relation.id)):
            other = relation.target if relation.source == ref else relation.source
            if view.visible(other):
                related[other] = {
                    "resource": structured_document(other),
                    "relationship": relation.kind.value,
                }
    if (
        decision.scope.kind is ScopeKind.WORK_ITEM
        and decision.scope.resource_id is not None
    ):
        owner = ResourceRef(ResourceKind.WORK_ITEM, decision.scope.resource_id)
        if view.visible(owner):
            related.setdefault(
                owner, {"resource": structured_document(owner), "relationship": "scope"}
            )
    related_lines = "\n".join(
        f"- `{target.kind}:{target.id}` · {entry['relationship']}"
        for target, entry in sorted(
            related.items(), key=lambda pair: (pair[0].kind, pair[0].id)
        )
    )
    historical = (
        repo.list_decision_revisions(view.scope, decision.id, PageQuery(limit=limit))
        if history
        else None
    )
    records = (
        []
        if historical is None
        else [
            redact_context(view, structured_document(value))
            for value in historical.items
        ]
    )
    title = text_value(body.get("title")) or decision.title.value
    return markdown_export(
        f"ADR — {title}" if state.decision_type is DecisionType.ARCHITECTURE else title,
        ref,
        {
            "record": current,
            "decision_content": body,
            "accepted_snapshot": None
            if accepted is None
            else redact_context(view, structured_document(accepted)),
            "related": list(related.values()),
            "history": list[JsonValue](records),
        },
        (
            (
                "Status",
                f"{state.status.value.capitalize()} · {state.decision_type.value}",
            ),
            *decision_markdown_sections(body),
            ("Related resources", related_lines),
            ("Documentation", text_value(body.get("content"))),
            ("References", reference_markdown(body.get("references"))),
            (
                "Historical information",
                "\n".join(
                    part
                    for part in (
                        version_info(current),
                        "- Accepted content revision "
                        f"`{state.accepted_content_revision}`"
                        if accepted
                        else "",
                        f"- Accepted by `{state.accepted_by}` "
                        f"at `{state.accepted_at.isoformat()}`"
                        if state.accepted_at and state.accepted_by and accepted
                        else "",
                        "\n".join(
                            f"- Content revision `{record.get('content_revision')}` "
                            f"recorded at `{record.get('recorded_at')}`"
                            for record in records
                        ),
                    )
                    if part
                ),
            ),
        ),
        truncated=links.has_more or (historical is not None and historical.has_more),
    )


def _bullets(value: JsonValue) -> str:
    return (
        "\n".join(f"- {entry}" for entry in value if isinstance(entry, str))
        if isinstance(value, list)
        else ""
    )


def _knowledge_sections(document: JsonObject) -> tuple[tuple[str, str], ...]:
    if document.get("kind") == "decision":
        return decision_markdown_sections(document)[1:]
    details = object_value(document.get("details"))
    return tuple(
        (label, text_value(details.get(field)))
        for label, field in (
            ("Observation", "observation"),
            ("Statement", "statement"),
            ("Context", "context"),
            ("Basis", "basis"),
            ("Status", "status"),
            ("Assessment", "assessment"),
            ("Confidence", "confidence"),
            ("Limitations", "limitations"),
            ("Implications", "implications"),
            ("Likelihood", "likelihood"),
            ("Impact", "impact"),
            ("Mitigation", "mitigation"),
        )
    )


@dataclass(slots=True)
class ResourceDocumentation:
    _storage: Storage

    def render_work_item_markdown(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._render_resource(
            workspace_id, ResourceKind.WORK_ITEM, work_item_id, visibility, context
        )

    def render_knowledge_record_markdown(
        self,
        workspace_id: UUID,
        record_id: UUID,
        *,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._render_resource(
            workspace_id, ResourceKind.KNOWLEDGE_RECORD, record_id, visibility, context
        )

    def render_work_result_markdown(
        self,
        workspace_id: UUID,
        result_id: UUID,
        *,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self._render_resource(
            workspace_id, ResourceKind.WORK_RESULT, result_id, visibility, context
        )

    def _render_resource(
        self,
        workspace_id: UUID,
        kind: ResourceKind,
        identifier: UUID,
        visibility: VisibilityInput,
        ctx: CallerContext | None,
    ) -> DocumentationExport:
        scope, ref = (
            validate(ID, workspace_id),
            ResourceRef(kind, validate(ID, identifier)),
        )
        with self._storage.transaction() as repo:
            view = documentation_view(repo, scope, visibility, ctx)
            source = redact_context(view, view.require(ref))
            name = text_value(source.get("title")) or f"Work result {ref.id}"
            status = (
                repo.get_status(scope, UUID(status_id))
                if isinstance(status_id := source.get("status_id"), str)
                else None
            )
            return markdown_export(
                name,
                ref,
                source,
                (
                    ("Revision", version_info(source)),
                    ("Recorded status", status.name if status is not None else ""),
                    ("Description", text_value(source.get("description"))),
                    ("Intent", text_value(source.get("intent"))),
                    ("Expected outcome", text_value(source.get("expected_outcome"))),
                    ("Summary", text_value(source.get("summary"))),
                    ("Content", text_value(source.get("content"))),
                    *(
                        _knowledge_sections(source)
                        if kind is ResourceKind.KNOWLEDGE_RECORD
                        else ()
                    ),
                    ("Details", text_value(source.get("details"))),
                    ("Limitations", _bullets(source.get("limitations"))),
                    ("References", reference_markdown(source.get("references"))),
                ),
            )

    def render_work_definition_markdown(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        definition_revision: int | None = None,
        visibility: VisibilityInput = "available",
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        scope, ref = (
            validate(ID, workspace_id),
            ResourceRef(ResourceKind.WORK_ITEM, validate(ID, work_item_id)),
        )
        number = (
            validate(_VERSION, definition_revision)
            if definition_revision is not None
            else None
        )
        with self._storage.transaction() as repo:
            view = documentation_view(repo, scope, visibility, context)
            source = view.require(ref)
            baseline = pinned_reader(repo).get_work_definition_baseline(
                scope, ref.id, number
            )
            mode = (
                "Current baseline"
                if baseline.definition_revision == source.get("definition_revision")
                else "Historical baseline"
            )
            definition = baseline.definition
            return markdown_export(
                definition.title,
                ref,
                redact_context(view, structured_document(baseline)),
                (
                    ("Definition revision", f"{mode} `{baseline.definition_revision}`"),
                    ("Description", definition.description),
                    ("Intent", definition.intent or ""),
                    ("Expected outcome", definition.expected_outcome or ""),
                    (
                        "Acceptance criteria",
                        "\n".join(
                            f"- {inline(criterion.title)} · "
                            f"{'required' if criterion.required else 'optional'} · "
                            f"`{criterion.criterion_id}` "
                            f"revision `{criterion.criterion_revision}`"
                            + (
                                f"\n\n{criterion.description}"
                                if criterion.description
                                else ""
                            )
                            for criterion in baseline.criteria
                        ),
                    ),
                    (
                        "References",
                        reference_markdown(
                            structured_document(definition)["references"]
                        ),
                    ),
                ),
            )

    def export_adr(
        self,
        workspace_id: UUID,
        decision_id: UUID,
        *,
        include_history: bool = False,
        visibility: VisibilityInput = "include_archived",
        limit: int = 50,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        scope, identifier = validate(ID, workspace_id), validate(ID, decision_id)
        size = validate(LIMIT, limit)
        with self._storage.transaction() as repo:
            view = documentation_view(repo, scope, visibility, context)
            view.require(ResourceRef(ResourceKind.KNOWLEDGE_RECORD, identifier))
            record = repo.get_knowledge(scope, identifier)
            if (
                record is None
                or decision_details(record).decision_type
                is not DecisionType.ARCHITECTURE
            ):
                raise WorkManagerError(
                    ErrorCode.KNOWLEDGE_RECORD_NOT_FOUND,
                    "Architectural decision is unavailable",
                )
            return _decision_export(
                repo, view, record, history=include_history, limit=size
            )

    def export_decision_log(
        self,
        workspace_id: UUID,
        *,
        project_id: UUID | None = None,
        selection: DecisionSelection = "accepted",
        limit: int = 50,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        scope, size = validate(ID, workspace_id), validate(LIMIT, limit)
        selected = validate(_SELECTION, selection)
        subject = (
            ResourceRef(ResourceKind.WORKSPACE, scope)
            if project_id is None
            else ResourceRef(ResourceKind.WORK_ITEM, validate(ID, project_id))
        )
        with self._storage.transaction() as repo:
            view = documentation_view(repo, scope, "include_archived", context)
            source = view.require(subject)
            if project_id is None:
                page = repo.list_knowledge(
                    scope,
                    KnowledgeQuery(
                        kind=KnowledgeKind.DECISION,
                        archive_state=Visibility.ANY,
                        decision_status=None
                        if selected == "history"
                        else DecisionStatus(selected),
                        limit=MAX_CANDIDATES,
                    ),
                )
                records = page.items
            else:
                query: KnowledgeDiscoveryInput = {
                    "include_historical": selected != "accepted",
                    "include_archived_work": True,
                    "limit": size,
                }
                if selected != "history":
                    query["decision_status"] = selected
                page = applicable_in_view(
                    repo,
                    scope,
                    subject.id,
                    query,
                    kind=KnowledgeKind.DECISION,
                    project=True,
                    accepted_only=selected == "accepted",
                )
                records = [value.record for value in page.items]
            visible = sorted(
                (
                    record
                    for record in records
                    if view.visible(
                        ResourceRef(ResourceKind.KNOWLEDGE_RECORD, record.id)
                    )
                    and (
                        selected == "history"
                        or decision_details(record).status == selected
                    )
                ),
                key=lambda record: (record.created_at, record.id),
            )
            documents = [
                _decision_export(
                    repo, view, record, history=selected == "history", limit=size
                )
                for record in visible[:size]
            ]
            title = f"Decision log — {source.get('title') or source.get('name')}"
            return markdown_export(
                title,
                subject,
                {
                    "selection": selected,
                    "documents": [
                        structured_document(document) for document in documents
                    ],
                },
                (
                    (
                        inline(document.title),
                        re.sub(
                            r"^#{1,5} ",
                            lambda match: "#" * (len(match[0]) + 1) + " ",
                            document.markdown.split("\n\n", 1)[-1],
                            flags=re.MULTILINE,
                        ),
                    )
                    for document in documents
                ),
                truncated=page.has_more
                or len(visible) > size
                or any(document.truncated for document in documents),
            )

    def export_project_decisions(
        self,
        workspace_id: UUID,
        project_id: UUID,
        *,
        selection: DecisionSelection = "accepted",
        limit: int = 50,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self.export_decision_log(
            workspace_id,
            project_id=project_id,
            selection=selection,
            limit=limit,
            context=context,
        )

    def export_workspace_decisions(
        self,
        workspace_id: UUID,
        *,
        selection: DecisionSelection = "accepted",
        limit: int = 50,
        context: CallerContext | None = None,
    ) -> DocumentationExport:
        return self.export_decision_log(
            workspace_id, selection=selection, limit=limit, context=context
        )
