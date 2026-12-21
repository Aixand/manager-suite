from dataclasses import dataclass
from typing import Annotated, NotRequired, TypeVar
from uuid import UUID

from pydantic import Field, TypeAdapter, ValidationError, with_config
from typing_extensions import TypedDict

from work_manager.application.assignments.actors import require_participant
from work_manager.application.common import (
    check_version,
    creation_fingerprint,
    creation_key,
    previous_creation,
    require_work_item,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.context import DEFAULT_MAX_BATCH_SIZE
from work_manager.application.discovery.fields import MAX_CANDIDATES
from work_manager.application.discovery.validation import ID, STRICT
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.intake.mutations import IntakeMutationOperations
from work_manager.application.intake.validation import DispositionInput, MaturityInput
from work_manager.application.planning.validation import PlanningPatch
from work_manager.application.ports import (
    CreationResult,
    HierarchyStore,
    Storage,
    WorkRepository,
)
from work_manager.application.productivity import BoundStorage, find_productivity
from work_manager.application.queries import (
    AssignmentQuery,
    HierarchyPage,
    RelationshipQuery,
)
from work_manager.application.templates.models import (
    MAX_TEMPLATE_DEPTH,
    MAX_TEMPLATE_EDGES,
    MAX_TEMPLATE_NODES,
    CloneReferences,
    CreateWorkTemplate,
    TemplateDefinition,
    TemplateInstantiation,
    TemplateNode,
    TemplatePlan,
    TemplateRelationship,
    TemplateRelationshipKind,
    TemplateSpecification,
    WorkPlacement,
    WorkTemplate,
)
from work_manager.application.templates.operations import (
    add_template,
    create_from_plan,
    load_template,
    stored_instantiation,
    stored_template,
    validate_placement,
)
from work_manager.application.templates.rules import (
    definition_from_spec,
    portable_metadata,
    validate_template_types,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Metadata,
    Name,
    Text,
    Version,
)
from work_manager.core.accountability import Assignment
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.documents import reference_documents
from work_manager.core.organization import Membership
from work_manager.core.outcome_documents import structured_document
from work_manager.core.relationships import Relationship, RelationshipKind
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.core.work import WorkItem


@with_config(STRICT)
class DuplicationInput(WorkPlacement, total=False):
    title: Name
    source_version: Version
    include_acceptance_criteria: bool
    include_planning_dates: bool
    metadata_keys: Annotated[list[str], Field(max_length=40)]
    maturity: MaturityInput
    disposition: DispositionInput


@with_config(STRICT)
class CloneInput(DuplicationInput, total=False):
    include_descendants: bool
    selected_descendant_ids: Annotated[
        list[Identifier], Field(max_length=MAX_TEMPLATE_NODES - 1)
    ]
    include_internal_dependencies: bool
    include_internal_associations: bool
    include_external_dependencies: bool
    include_collection_memberships: bool
    include_assignments: bool
    maximum_nodes: Annotated[int, Field(ge=1, le=MAX_TEMPLATE_NODES)]
    maximum_relationships: Annotated[int, Field(ge=0, le=MAX_TEMPLATE_EDGES)]


@with_config(STRICT)
class TemplateExtractionInput(TypedDict, total=False):
    include_descendants: bool
    selected_descendant_ids: Annotated[
        list[Identifier], Field(max_length=MAX_TEMPLATE_NODES - 1)
    ]
    include_acceptance_criteria: bool
    include_internal_dependencies: bool
    include_internal_associations: bool
    include_priority: bool
    include_estimate: bool
    include_planning_dates: bool
    source_version: Version
    metadata_keys: Annotated[list[str], Field(max_length=40)]
    maximum_nodes: Annotated[int, Field(ge=1, le=MAX_TEMPLATE_NODES)]
    maximum_relationships: Annotated[int, Field(ge=0, le=MAX_TEMPLATE_EDGES)]


@with_config(STRICT)
class CreateTemplateFromWork(TemplateExtractionInput):
    name: Name
    key: NotRequired[Name]
    description: NotRequired[Text]
    metadata: NotRequired[Metadata]


@dataclass(frozen=True, slots=True)
class ClonePreview:
    plan: TemplatePlan
    source_mapping: dict[str, UUID]
    references: CloneReferences


_DUPLICATE = TypeAdapter(DuplicationInput)
_CLONE = TypeAdapter(CloneInput)
_EXTRACT = TypeAdapter(TemplateExtractionInput)
_CREATE_EXTRACTED = TypeAdapter(CreateTemplateFromWork)
_NODE = TypeAdapter(TemplateNode)
_COPY_KINDS: dict[RelationshipKind, TemplateRelationshipKind] = {
    RelationshipKind.DEPENDS_ON: "depends_on",
    RelationshipKind.RELATES_TO: "relates_to",
    RelationshipKind.CONTRIBUTES_TO: "contributes_to",
}
_INSTANTIATION = ResourceKind.WORK_INSTANTIATION


T = TypeVar("T")


def _parse(adapter: TypeAdapter[T], raw: object) -> T:
    try:
        return adapter.validate_python(raw)
    except ValidationError as exc:
        path = exc.errors(include_input=False)[0]["loc"]
        raise WorkManagerError(
            ErrorCode.INVALID_CLONE_CONFIGURATION,
            "Invalid copy configuration",
            {"path": [str(key) for key in path]},
        ) from exc


def _source_items(
    repo: HierarchyStore,
    scope: UUID,
    source: UUID,
    view: DiscoveryView,
    *,
    descendants: bool,
    selected: list[UUID],
    limit: int,
) -> list[WorkItem]:
    view.require(ResourceRef(ResourceKind.WORK_ITEM, source))
    root = require_work_item(repo, scope, source)
    if not descendants and not selected:
        return [root]
    maximum = MAX_CANDIDATES if selected else limit
    tree = repo.work_navigation(
        scope, source, HierarchyPage(limit=maximum, max_depth=MAX_TEMPLATE_DEPTH + 1)
    )
    if tree.has_more:
        raise WorkManagerError(
            ErrorCode.CLONE_LIMIT_EXCEEDED, "Source hierarchy exceeds the copy limit"
        )
    visible = {
        item.id: item
        for item in tree.items
        if view.visible(ResourceRef(ResourceKind.WORK_ITEM, item.id))
    }
    if set(selected) - visible.keys():
        raise WorkManagerError(
            ErrorCode.UNRESOLVED_RESOURCE_REFERENCE,
            "A selected descendant is unavailable",
        )
    items = [
        root,
        *(item for item in visible.values() if not selected or item.id in selected),
    ]
    if len(items) > limit:
        raise WorkManagerError(
            ErrorCode.CLONE_LIMIT_EXCEEDED, "Too many work items were selected"
        )
    return items


def _planning(
    item: WorkItem, *, priority: bool, effort: bool, dates: bool
) -> PlanningPatch:
    source = item.planning
    patch: PlanningPatch = {}
    if source is None:
        return patch
    if priority:
        patch["priority"] = source.priority.value
    if effort and source.estimated_minutes is not None:
        patch["estimated_minutes"] = source.estimated_minutes
    if dates:
        patch["planned_start_at"] = source.planned_start_at
        patch["planned_end_at"] = source.planned_end_at
        patch["due_at"] = source.due_at
    return patch


def _preview(
    repo: WorkRepository,
    scope: UUID,
    source: UUID,
    options: CloneInput | TemplateExtractionInput,
    *,
    extraction: bool,
) -> ClonePreview:
    view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
    items = _source_items(
        repo,
        scope,
        source,
        view,
        descendants=options.get("include_descendants", not extraction),
        selected=options.get("selected_descendant_ids", []),
        limit=options.get("maximum_nodes", MAX_TEMPLATE_NODES),
    )
    first = items[0]
    if "source_version" in options:
        check_version(options["source_version"], first.version)
    local_keys = {
        item.id: f"work-{index}" if index else "root"
        for index, item in enumerate(items)
    }
    metadata_keys = frozenset(options.get("metadata_keys", []))
    clone: CloneInput = _CLONE.validate_python(options) if not extraction else {}
    extraction_options: TemplateExtractionInput = (
        _EXTRACT.validate_python(options) if extraction else {}
    )
    nodes: list[TemplateNode] = []
    criterion_sources: dict[str, tuple[UUID, ...]] = {}
    for item in items:
        parent = item.parent_id if item.id != first.id else None
        while parent is not None and parent not in local_keys:
            parent = require_work_item(repo, scope, parent).parent_id
        criteria = (
            sorted(
                repo.active_criteria(scope, item.id),
                key=lambda entry: (entry.position, entry.id),
            )
            if options.get("include_acceptance_criteria", True)
            else []
        )
        criterion_sources[local_keys[item.id]] = tuple(value.id for value in criteria)
        planning = _planning(
            item,
            priority=extraction_options.get("include_priority", not extraction),
            effort=extraction_options.get("include_estimate", not extraction),
            dates=options.get("include_planning_dates", False),
        )
        node: dict[str, object] = {
            "key": local_keys[item.id],
            "parent_key": local_keys[parent] if parent is not None else None,
            "title": clone.get("title", first.title.value)
            if item.id == first.id
            else item.title.value,
            "type_id": item.type_id,
            "description": item.description,
            "intent": item.intent,
            "expected_outcome": item.expected_outcome,
            "literal_text": True,
            "metadata": portable_metadata(item.metadata, metadata_keys),
            "references": reference_documents(item.references),
            "criteria": [
                {
                    "title": value.title,
                    "description": value.description,
                    "required": value.required,
                    "metadata": portable_metadata(value.metadata, metadata_keys),
                }
                for value in criteria
            ],
        }
        if planning:
            node["planning"] = planning
        nodes.append(_parse(_NODE, node))
    relationships: list[TemplateRelationship] = []
    internal: list[Relationship] = []
    external: list[Relationship] = []
    assignments: list[Assignment] = []
    memberships: list[Membership] = []
    omitted: set[str] = set()
    seen: set[UUID] = set()
    for item in items:
        links = repo.list_relationships(
            scope, RelationshipQuery(work_item_id=item.id, limit=MAX_CANDIDATES)
        )
        if links.has_more:
            raise WorkManagerError(
                ErrorCode.CLONE_LIMIT_EXCEEDED,
                "Source relationships exceed the exact evaluation limit",
            )
        for link in links.items:
            if link.id in seen or not view.visible(
                ResourceRef(ResourceKind.RELATIONSHIP, link.id)
            ):
                continue
            seen.add(link.id)
            kind = _COPY_KINDS.get(link.kind)
            if kind is None:
                omitted.add("unsupported_relationships")
                continue
            source_key, target_key = (
                local_keys.get(link.source.id),
                local_keys.get(link.target.id),
            )
            if source_key is not None and target_key is not None:
                enabled = (
                    options.get("include_internal_dependencies", not extraction)
                    if kind == "depends_on"
                    else options.get("include_internal_associations", False)
                )
                if enabled:
                    internal.append(link)
                    relationships.append(
                        {
                            "source_key": source_key,
                            "target_key": target_key,
                            "kind": kind,
                            "description": link.description,
                        }
                    )
                else:
                    omitted.add("internal_relationships_excluded")
            elif (
                kind == "depends_on"
                and source_key is not None
                and clone.get("include_external_dependencies")
            ):
                view.require(link.target)
                external.append(link)
            else:
                omitted.add("external_relationships_excluded")
        if clone.get("include_assignments"):
            assigned = repo.list_assignments(
                scope, AssignmentQuery(work_item_id=item.id, limit=100)
            )
            if assigned.has_more:
                raise WorkManagerError(
                    ErrorCode.CLONE_LIMIT_EXCEEDED, "Too many assignments to copy"
                )
            for assignment in assigned.items:
                require_participant(repo, scope, assignment.actor_id, active=True)
                assignments.append(assignment)
        if clone.get("include_collection_memberships"):
            associated = repo.list_members(
                scope, HierarchyPage(limit=100), work_item_id=item.id
            )
            if associated.has_more:
                raise WorkManagerError(
                    ErrorCode.CLONE_LIMIT_EXCEEDED, "Too many memberships to copy"
                )
            memberships.extend(
                entry.membership
                for entry in associated.items
                if view.visible(
                    ResourceRef(ResourceKind.MEMBERSHIP, entry.membership.id)
                )
            )
    if len(internal) + len(external) > options.get(
        "maximum_relationships", MAX_TEMPLATE_EDGES
    ):
        raise WorkManagerError(
            ErrorCode.CLONE_LIMIT_EXCEEDED, "Too many relationships to remap"
        )
    specs: TemplateSpecification = {"nodes": nodes, "relationships": relationships}
    definition = definition_from_spec(specs)
    validate_template_types(repo, scope, definition)
    plan = TemplatePlan(
        definition.root_key,
        definition.nodes,
        definition.relationships,
        source=ResourceRef(ResourceKind.WORK_ITEM, source),
        omitted_relationships=tuple(sorted(omitted)),
    )
    if not extraction:
        validate_placement(repo, scope, clone)
    return ClonePreview(
        plan,
        {key: identifier for identifier, key in local_keys.items()},
        CloneReferences(
            tuple(internal),
            tuple(external),
            tuple(memberships),
            tuple(assignments),
            criterion_sources,
            metadata_keys,
        ),
    )


def _duplicate_options(request: DuplicationInput) -> CloneInput:
    return {
        **request,
        "include_descendants": False,
        "include_internal_dependencies": False,
    }


@dataclass(slots=True)
class CloneOperations:
    _storage: Storage

    def preview_work_duplication(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: DuplicationInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> ClonePreview:
        return self.preview_work_subtree_clone(
            workspace_id,
            work_item_id,
            _duplicate_options(_parse(_DUPLICATE, request or {})),
            context=context,
        )

    def preview_work_subtree_clone(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: CloneInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> ClonePreview:
        scope, item, ctx = (
            ID.validate_python(workspace_id),
            ID.validate_python(work_item_id),
            caller_context(context),
        )
        options = _parse(_CLONE, request or {})
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            return _preview(repo, scope, item, options, extraction=False)

    def duplicate_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: DuplicationInput | None = None,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> TemplateInstantiation:
        return self._copy_work(
            workspace_id,
            work_item_id,
            _duplicate_options(_parse(_DUPLICATE, request or {})),
            "work_item.duplicate",
            idempotency_key,
            context,
        )

    def clone_work_subtree(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: CloneInput | None = None,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> TemplateInstantiation:
        return self._copy_work(
            workspace_id,
            work_item_id,
            _parse(_CLONE, request or {}),
            "work_item.clone",
            idempotency_key,
            context,
        )

    def _copy_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        options: CloneInput,
        operation: str,
        idempotency_key: str | None,
        context: CallerContext | None,
    ) -> TemplateInstantiation:
        scope, item, ctx = (
            ID.validate_python(workspace_id),
            ID.validate_python(work_item_id),
            caller_context(context),
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            identity = creation_key(operation, str(scope), str(actor), idempotency_key)
            stamp = creation_fingerprint(
                {"source": str(item), "options": structured_document(options)}
            )
            previous = previous_creation(repo, identity, stamp)
            if previous is not None:
                return stored_instantiation(
                    find_productivity(
                        repo,
                        scope,
                        _INSTANTIATION,
                        previous,
                        ErrorCode.RESOURCE_NOT_FOUND,
                    )
                )
            preview = _preview(repo, scope, item, options, extraction=False)
            result = create_from_plan(
                repo,
                scope,
                actor,
                preview.plan,
                options,
                ctx,
                sources=preview.source_mapping,
                copies=preview.references,
            )
            if "maturity" in options or "disposition" in options:
                intake = IntakeMutationOperations(
                    BoundStorage(repo, writable=True), DEFAULT_MAX_BATCH_SIZE
                )
                root = require_work_item(repo, scope, result.root_id)
                if "maturity" in options:
                    root = intake.set_work_maturity(
                        scope, root.id, options["maturity"], root.version, ctx
                    )
                if "disposition" in options:
                    intake.set_work_disposition(
                        scope, root.id, options["disposition"], root.version, ctx
                    )
            if identity is not None:
                repo.add_creation(identity, CreationResult(stamp, result.id))
            return result

    def preview_template_from_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: TemplateExtractionInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> ClonePreview:
        scope, item, ctx = (
            ID.validate_python(workspace_id),
            ID.validate_python(work_item_id),
            caller_context(context),
        )
        options = _parse(_EXTRACT, request or {})
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            return _preview(repo, scope, item, options, extraction=True)

    def create_template_from_work(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        request: CreateTemplateFromWork,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> WorkTemplate:
        scope, item, ctx = (
            ID.validate_python(workspace_id),
            ID.validate_python(work_item_id),
            caller_context(context),
        )
        data = _parse(_CREATE_EXTRACTED, request)
        extract = _EXTRACT.validate_python(
            {
                key: value
                for key, value in data.items()
                if key not in {"name", "key", "description", "metadata"}
            }
        )
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            identity = creation_key(
                "work_template.extract", str(scope), str(actor), idempotency_key
            )
            stamp = creation_fingerprint(
                {"source": str(item), "options": structured_document(data)}
            )
            existing = previous_creation(repo, identity, stamp)
            if existing is not None:
                return stored_template(
                    load_template(repo, scope, existing, include_inactive=True)
                )
            preview = _preview(repo, scope, item, extract, extraction=True)
            plan = preview.plan
            content = TemplateDefinition(plan.nodes, (), plan.relationships)
            command: CreateWorkTemplate = {
                "name": data["name"],
                "description": data.get("description", ""),
                "metadata": data.get("metadata", {}),
            }
            if "key" in data:
                command["key"] = data["key"]
            result = add_template(
                repo, scope, actor, command, content, ctx, None, source=item
            )
            if identity is not None:
                repo.add_creation(identity, CreationResult(stamp, result.id))
            return result
