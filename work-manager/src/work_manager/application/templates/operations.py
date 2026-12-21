from dataclasses import dataclass, replace
from typing import NotRequired
from uuid import UUID

from pydantic import TypeAdapter, ValidationError, with_config
from typing_extensions import TypedDict

from work_manager.application.assignments.operations import (
    create_assignment_record,
)
from work_manager.application.assignments.validation import CreateAssignment
from work_manager.application.common import (
    canonical,
    creation_fingerprint,
    creation_key,
    previous_creation,
    require_workspace,
    require_writable_workspace,
    resolve_caller,
)
from work_manager.application.discovery.validation import (
    ID,
    STRICT,
    normalized_label_key,
)
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.history.queries import HistoryQuery
from work_manager.application.intake.creation import caller_context
from work_manager.application.organization.operations import add_member
from work_manager.application.organization.rules import validate_parent
from work_manager.application.planning.mutations import proposed_planning
from work_manager.application.ports import (
    CreationResult,
    HistoryStore,
    ProductivityContextStore,
    Storage,
    WorkRepository,
)
from work_manager.application.productivity import (
    amend_productivity,
    find_productivity,
    map_page,
    new_productivity,
    record_productivity,
)
from work_manager.application.queries import Page, PageQuery
from work_manager.application.relationships.operations import (
    create_relationship_in_transaction,
)
from work_manager.application.templates.models import (
    CREATE_TEMPLATE,
    INSTANTIATE_TEMPLATE,
    LIST_TEMPLATES,
    MAX_TEMPLATE_BYTES,
    PATCH_TEMPLATE,
    SPECIFICATION,
    CloneReferences,
    CreateWorkTemplate,
    ParameterInput,
    TemplateContext,
    TemplateDefinition,
    TemplateInstantiation,
    TemplateInstantiationInput,
    TemplatePlan,
    TemplateSpecification,
    WorkPlacement,
    WorkTemplate,
    WorkTemplatePatch,
    WorkTemplateQuery,
)
from work_manager.application.templates.rules import (
    bound_parameters,
    bounded_payload,
    definition_from_spec,
    portable_metadata,
    render_definition,
    validate_template_types,
)
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Pagination,
    Version,
    to_references,
    validate,
)
from work_manager.application.work.mutations import WorkDraft, create_item
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.history import Revision, RevisionKind
from work_manager.core.outcome_documents import structured_document
from work_manager.core.productivity import ProductivityRecord
from work_manager.core.shared import (
    ActivityType,
    JsonObject,
    ResourceKind,
    ResourceRef,
    utc_now,
)
from work_manager.core.work import Origin, Provenance

_TEMPLATE = ResourceKind.WORK_TEMPLATE
_INSTANTIATION = ResourceKind.WORK_INSTANTIATION
_VERSION = TypeAdapter(Version)
_PAGINATION = TypeAdapter(Pagination)
_SPEC_KEYS = frozenset({"nodes", "definition", "parameters", "relationships"})


@with_config(STRICT)
class StoredInstantiation(TypedDict):
    root_id: Identifier
    work_item_ids: list[Identifier]
    node_mapping: dict[str, Identifier]
    criterion_mapping: dict[str, list[Identifier]]
    relationship_ids: list[Identifier]
    template_id: Identifier | None
    template_content_revision: int | None
    source_mapping: dict[Identifier, Identifier]
    resource_mapping: NotRequired[dict[Identifier, Identifier]]
    omitted_relationships: list[str]
    parameters: NotRequired[dict[str, ParameterInput]]


_RESULT = TypeAdapter(StoredInstantiation)


def _definition(payload: JsonObject) -> TemplateDefinition:
    return definition_from_spec(
        SPECIFICATION.validate_python(payload.get("specification"))
    )


def load_template(
    repo: ProductivityContextStore,
    scope: UUID,
    identifier: UUID,
    *,
    include_inactive: bool = False,
) -> ProductivityRecord:
    value = find_productivity(
        repo, scope, _TEMPLATE, identifier, ErrorCode.TEMPLATE_NOT_FOUND
    )
    if not include_inactive and value.state != "active":
        raise WorkManagerError(ErrorCode.TEMPLATE_INACTIVE, "The template is inactive")
    return value


def template_content(
    repo: HistoryStore, record: ProductivityRecord, revision: int
) -> TemplateDefinition:
    if revision == record.content_revision:
        return _definition(record.payload)
    prior = repo.history_revision_number(
        record.workspace_id, record.target, RevisionKind.DOMAIN_BASELINE, revision
    )
    if prior is None:
        raise WorkManagerError(
            ErrorCode.TEMPLATE_REVISION_NOT_FOUND,
            "The template revision is unavailable",
        )
    return _definition(prior.snapshot)


def stored_template(value: ProductivityRecord) -> WorkTemplate:
    data = value.payload
    if value.key is None or value.content_revision is None:
        raise WorkManagerError(
            ErrorCode.HISTORY_INTEGRITY_ERROR, "Template identity is incomplete"
        )
    metadata = data.get("metadata")
    source = data.get("source_work_item_id")
    return WorkTemplate(
        value.target.id,
        value.workspace_id,
        value.key,
        value.name,
        str(data.get("description", "")),
        _definition(data),
        value.state == "active",
        value.version,
        value.content_revision,
        value.created_by,
        value.created_at,
        value.updated_at,
        metadata if isinstance(metadata, dict) else {},
        UUID(source) if isinstance(source, str) else None,
    )


def stored_instantiation(record: ProductivityRecord) -> TemplateInstantiation:
    data = _RESULT.validate_python(record.payload)
    return TemplateInstantiation(
        record.target.id,
        data["root_id"],
        tuple(data["work_item_ids"]),
        data["node_mapping"],
        {node: tuple(ids) for node, ids in data["criterion_mapping"].items()},
        tuple(data["relationship_ids"]),
        data["template_id"],
        data["template_content_revision"],
        data["source_mapping"],
        data.get("resource_mapping", {}),
        tuple(data["omitted_relationships"]),
        record.created_at,
        record.created_by,
    )


def validate_placement(
    repo: WorkRepository, scope: UUID, placement: WorkPlacement
) -> None:
    validate_parent(
        repo, ResourceKind.WORK_ITEM, scope, placement.get("target_parent_id")
    )
    view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
    for collection in dict.fromkeys(placement.get("target_collection_ids", [])):
        view.require(ResourceRef(ResourceKind.COLLECTION, collection))


def plan_template(
    repo: WorkRepository,
    scope: UUID,
    template: ProductivityRecord,
    request: TemplateInstantiationInput,
) -> tuple[TemplatePlan, dict[str, ParameterInput]]:
    revision = request.get("template_content_revision", template.content_revision)
    if revision is None:
        raise WorkManagerError(
            ErrorCode.TEMPLATE_REVISION_NOT_FOUND,
            "The template revision is unavailable",
        )
    definition = template_content(repo, template, revision)
    parameters = bound_parameters(definition, request.get("parameters", {}))
    rendered = render_definition(repo, scope, definition, parameters)
    validate_placement(repo, scope, request)
    return TemplatePlan(
        rendered.root_key,
        rendered.nodes,
        rendered.relationships,
        template.target.id,
        revision,
    ), parameters


def template_payload(
    definition: TemplateDefinition,
    description: str,
    metadata: JsonObject,
    source: UUID | None = None,
) -> JsonObject:
    return bounded_payload(
        {
            "description": description,
            "metadata": metadata,
            "specification": structured_document(definition),
            "source_work_item_id": str(source) if source else None,
        },
        MAX_TEMPLATE_BYTES,
        ErrorCode.TEMPLATE_LIMIT_EXCEEDED,
    )


def add_template(
    repo: WorkRepository,
    scope: UUID,
    actor: UUID,
    options: CreateWorkTemplate,
    definition: TemplateDefinition,
    ctx: CallerContext,
    idempotency_key: str | None,
    *,
    source: UUID | None = None,
) -> WorkTemplate:
    key = normalized_label_key(options.get("key", options["name"]))
    payload = template_payload(
        definition, options.get("description", ""), options.get("metadata", {}), source
    )
    identity = creation_key(
        "work_template.create", str(scope), str(actor), idempotency_key
    )
    stamp = creation_fingerprint(
        {"name": options["name"], "key": key, "payload": payload}
    )
    prior = previous_creation(repo, identity, stamp)
    if prior is not None:
        return stored_template(load_template(repo, scope, prior, include_inactive=True))
    if repo.productivity_by_key(scope, _TEMPLATE, key) is not None:
        raise WorkManagerError(
            ErrorCode.TEMPLATE_KEY_CONFLICT, "The template key is already in use"
        )
    validate_template_types(repo, scope, definition)
    value = new_productivity(
        scope,
        _TEMPLATE,
        options["name"],
        "active",
        actor,
        payload,
        key=key,
        versioned_content=True,
    )
    event = ActivityType.TEMPLATE_EXTRACTED if source else ActivityType.TEMPLATE_CREATED
    record_productivity(repo, value, actor, ctx, event)
    if identity is not None:
        repo.add_creation(identity, CreationResult(stamp, value.target.id))
    return stored_template(value)


def create_from_plan(
    repo: WorkRepository,
    scope: UUID,
    actor: UUID,
    plan: TemplatePlan,
    placement: WorkPlacement,
    ctx: CallerContext,
    *,
    parameters: dict[str, ParameterInput] | None = None,
    sources: dict[str, UUID] | None = None,
    provenance: Provenance | None = None,
    copies: CloneReferences | None = None,
) -> TemplateInstantiation:
    validate_placement(repo, scope, placement)
    origin = provenance or Provenance(origin=Origin.DERIVED)
    source_ids = sources or {}
    created: dict[str, UUID] = {}
    criteria: dict[str, tuple[UUID, ...]] = {}
    edges: list[UUID] = []
    for node in plan.nodes:
        key, local_parent = node["key"], node.get("parent_key")
        work_type = node.get("type_id")
        if work_type is None:
            raise WorkManagerError(
                ErrorCode.UNRESOLVED_RESOURCE_REFERENCE, "The work type is unresolved"
            )
        parent = (
            created[local_parent]
            if local_parent is not None
            else placement.get("target_parent_id")
        )
        item = create_item(
            repo,
            scope,
            actor,
            WorkDraft(
                title=node["title"],
                type_id=work_type,
                parent_id=parent,
                description=node.get("description", ""),
                intent=node.get("intent"),
                expected_outcome=node.get("expected_outcome"),
                criteria=tuple(node.get("criteria", [])),
                metadata=node.get("metadata", {}),
                references=to_references(node.get("references", [])),
                planning=proposed_planning(None, node["planning"])
                if "planning" in node
                else None,
                provenance=replace(
                    origin,
                    source_work_item_id=source_ids.get(key),
                    source_template_id=plan.template_id,
                    template_content_revision=plan.template_content_revision,
                    template_node_key=key if plan.template_id else None,
                ),
            ),
            ActivityType.WORK_ITEM_CREATED
            if plan.template_id
            else ActivityType.WORK_DEFINITION_COPIED,
            ctx,
            utc_now(),
        )
        created[key] = item.id
        criteria[key] = tuple(
            value.id
            for value in sorted(
                repo.active_criteria(scope, item.id),
                key=lambda value: (value.position, value.id),
            )
        )
    source_mapping = {source: created[key] for key, source in source_ids.items()}
    resource_mapping = dict(source_mapping)
    copied_links = {
        (value.source.id, value.target.id, value.kind.value): value.id
        for value in (copies.internal_edges if copies is not None else ())
    }
    for link in plan.relationships:
        created_link = create_relationship_in_transaction(
            repo,
            scope,
            actor,
            {
                "kind": link["kind"],
                "source": {"kind": "work_item", "id": created[link["source_key"]]},
                "target": {"kind": "work_item", "id": created[link["target_key"]]},
                "description": link.get("description", ""),
            },
            ctx,
        )
        edges.append(created_link.id)
        if copies is not None:
            originals = (
                source_ids[link["source_key"]],
                source_ids[link["target_key"]],
                link["kind"],
            )
            if original := copied_links.get(originals):
                resource_mapping[original] = created_link.id
    root = created[plan.root_key]
    if copies is not None:
        for link in copies.external_dependencies:
            created_link = create_relationship_in_transaction(
                repo,
                scope,
                actor,
                {
                    "kind": "depends_on",
                    "source": {
                        "kind": "work_item",
                        "id": source_mapping[link.source.id],
                    },
                    "target": {"kind": "work_item", "id": link.target.id},
                    "description": link.description,
                },
                ctx,
            )
            resource_mapping[link.id] = created_link.id
            edges.append(created_link.id)
        for membership in copies.memberships:
            linked = add_member(
                repo,
                scope,
                membership.collection_id,
                source_mapping[membership.work_item_id],
                actor,
                ctx,
                portable_metadata(membership.metadata, copies.metadata_keys),
                None,
            )
            resource_mapping[membership.id] = linked.id
        for assignment in copies.assignments:
            command: CreateAssignment = {
                "work_item_id": source_mapping[assignment.work_item_id],
                "actor_id": assignment.actor_id,
                "role": assignment.role.value,
                "metadata": portable_metadata(
                    assignment.metadata, copies.metadata_keys
                ),
            }
            copied = create_assignment_record(repo, scope, command, actor, ctx)
            resource_mapping[assignment.id] = copied.id
        for key, originals in (copies.criterion_sources or {}).items():
            resource_mapping.update(zip(originals, criteria[key], strict=True))
    existing_memberships = {
        (row.work_item_id, row.collection_id)
        for row in (copies.memberships if copies is not None else ())
    }
    for collection in dict.fromkeys(placement.get("target_collection_ids", [])):
        if (source_ids.get(plan.root_key), collection) not in existing_memberships:
            add_member(repo, scope, collection, root, actor, ctx, {}, None)
    payload: JsonObject = structured_document(
        {
            "root_id": root,
            "work_item_ids": list(created.values()),
            "node_mapping": created,
            "criterion_mapping": criteria,
            "relationship_ids": edges,
            "template_id": plan.template_id,
            "template_content_revision": plan.template_content_revision,
            "source_mapping": {
                str(source): target for source, target in source_mapping.items()
            },
            "resource_mapping": {
                str(source): target for source, target in resource_mapping.items()
            },
            "omitted_relationships": plan.omitted_relationships,
            "parameters": parameters or {},
        }
    )
    record = new_productivity(
        scope,
        _INSTANTIATION,
        plan.nodes[0]["title"],
        "materialized",
        actor,
        payload,
        parent=ResourceRef(_TEMPLATE, plan.template_id)
        if plan.template_id is not None
        else None,
        parent_revision=plan.template_content_revision,
    )
    event = (
        ActivityType.TEMPLATE_INSTANTIATED
        if plan.template_id
        else ActivityType.WORK_DEFINITION_COPIED
    )
    return stored_instantiation(record_productivity(repo, record, actor, ctx, event))


def specification(
    options: CreateWorkTemplate | WorkTemplatePatch,
) -> TemplateSpecification:
    return SPECIFICATION.validate_python(
        {key: value for key, value in options.items() if key in _SPEC_KEYS}
    )


def template_validation_error(exc: ValidationError) -> WorkManagerError:
    error = exc.errors(include_input=False)[0]
    code = (
        ErrorCode.TEMPLATE_LIMIT_EXCEEDED
        if error["type"] == "too_long"
        else ErrorCode.INVALID_TEMPLATE_DEFINITION
    )
    return WorkManagerError(
        code, "Invalid template input", {"path": [str(part) for part in error["loc"]]}
    )


@dataclass(slots=True)
class TemplateOperations:
    _storage: Storage

    def create_work_template(
        self,
        workspace_id: UUID,
        command: CreateWorkTemplate,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> WorkTemplate:
        scope, ctx = validate(ID, workspace_id), caller_context(context)
        try:
            options = CREATE_TEMPLATE.validate_python(command)
        except ValidationError as exc:
            raise template_validation_error(exc) from exc
        definition = definition_from_spec(specification(options))
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            return add_template(
                repo, scope, actor, options, definition, ctx, idempotency_key
            )

    def get_work_template(
        self,
        workspace_id: UUID,
        template_id: UUID,
        *,
        include_inactive: bool = False,
    ) -> WorkTemplate:
        scope, identifier = validate(ID, workspace_id), validate(ID, template_id)
        with self._storage.transaction() as repo:
            return stored_template(
                load_template(
                    repo, scope, identifier, include_inactive=include_inactive
                )
            )

    def list_work_templates(
        self, workspace_id: UUID, query: WorkTemplateQuery | None = None
    ) -> Page[WorkTemplate]:
        scope, data = validate(ID, workspace_id), validate(LIST_TEMPLATES, query or {})
        with self._storage.transaction() as repo:
            require_workspace(repo, scope)
            page = repo.productivity_list(
                scope,
                _TEMPLATE,
                PageQuery(limit=data.get("limit", 50), offset=data.get("offset", 0)),
                state=None if data.get("include_inactive") else "active",
            )
            return map_page(page, [stored_template(value) for value in page.items])

    def update_work_template(
        self,
        workspace_id: UUID,
        template_id: UUID,
        patch: WorkTemplatePatch,
        expected_version: int,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> WorkTemplate:
        scope, identifier, version = (
            validate(ID, workspace_id),
            validate(ID, template_id),
            validate(_VERSION, expected_version),
        )
        try:
            options = PATCH_TEMPLATE.validate_python(patch)
        except ValidationError as exc:
            raise template_validation_error(exc) from exc
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            value = load_template(repo, scope, identifier, include_inactive=True)
            previous = stored_template(value)
            identity = creation_key(
                "work_template.update", str(scope), str(actor), idempotency_key
            )
            stamp = creation_fingerprint(
                {
                    "template_id": str(identifier),
                    "expected_version": version,
                    "patch": structured_document(options),
                }
            )
            if previous_creation(repo, identity, stamp) is not None:
                return previous
            original = previous.definition
            fields = specification(options)
            merged: TemplateSpecification = {
                "parameters": fields.get("parameters", list(original.parameters)),
                "relationships": fields.get(
                    "relationships", list(original.relationships)
                ),
            }
            if "definition" in fields:
                merged["definition"] = fields["definition"]
            if "nodes" in fields or "definition" not in fields:
                merged["nodes"] = fields.get("nodes", list(original.nodes))
            definition = definition_from_spec(merged)
            material = canonical(structured_document(definition)) != canonical(
                structured_document(original)
            )
            if material:
                validate_template_types(repo, scope, definition)
            proposed = replace(
                value,
                name=options.get("name", previous.name),
                payload=template_payload(
                    definition,
                    options.get("description", previous.description),
                    options.get("metadata", previous.metadata),
                    previous.source_work_item_id,
                ),
            )
            updated = amend_productivity(
                repo,
                value,
                proposed,
                version,
                actor,
                ctx,
                ActivityType.TEMPLATE_UPDATED,
                material=material,
            )
            if identity is not None:
                repo.add_creation(identity, CreationResult(stamp, identifier))
            return stored_template(updated)

    def deactivate_work_template(
        self,
        workspace_id: UUID,
        template_id: UUID,
        expected_version: int,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> WorkTemplate:
        return self._template_state(
            workspace_id, template_id, expected_version, False, idempotency_key, context
        )

    def reactivate_work_template(
        self,
        workspace_id: UUID,
        template_id: UUID,
        expected_version: int,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> WorkTemplate:
        return self._template_state(
            workspace_id, template_id, expected_version, True, idempotency_key, context
        )

    def _template_state(
        self,
        workspace_id: UUID,
        template_id: UUID,
        expected: int,
        active: bool,
        idempotency_key: str | None,
        context: CallerContext | None,
    ) -> WorkTemplate:
        scope, identifier, version = (
            validate(ID, workspace_id),
            validate(ID, template_id),
            validate(_VERSION, expected),
        )
        ctx = caller_context(context)
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            prior = load_template(repo, scope, identifier, include_inactive=True)
            value = replace(prior, state="active" if active else "inactive")
            event = (
                ActivityType.TEMPLATE_REACTIVATED
                if active
                else ActivityType.TEMPLATE_DEACTIVATED
            )
            identity = creation_key(
                event.value, str(scope), str(actor), idempotency_key
            )
            stamp = creation_fingerprint(
                {"template_id": str(identifier), "expected_version": version}
            )
            if previous_creation(repo, identity, stamp) is not None:
                return stored_template(prior)
            updated = amend_productivity(repo, prior, value, version, actor, ctx, event)
            if identity is not None:
                repo.add_creation(identity, CreationResult(stamp, identifier))
            return stored_template(updated)

    def list_template_revisions(
        self,
        workspace_id: UUID,
        template_id: UUID,
        query: Pagination | None = None,
    ) -> Page[Revision]:
        scope, identifier = validate(ID, workspace_id), validate(ID, template_id)
        data = validate(_PAGINATION, query or {})
        with self._storage.transaction() as repo:
            value = load_template(repo, scope, identifier, include_inactive=True)
            return repo.history_revisions(
                scope,
                value.target,
                HistoryQuery(
                    revision_kind=RevisionKind.DOMAIN_BASELINE,
                    limit=data.get("limit", 50),
                    offset=data.get("offset", 0),
                ),
            )

    def preview_template_instantiation(
        self,
        workspace_id: UUID,
        template_id: UUID,
        request: TemplateInstantiationInput | None = None,
        *,
        context: CallerContext | None = None,
    ) -> TemplatePlan:
        scope, identifier, ctx = (
            validate(ID, workspace_id),
            validate(ID, template_id),
            caller_context(context),
        )
        data = validate(INSTANTIATE_TEMPLATE, request or {})
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            return plan_template(
                repo, scope, load_template(repo, scope, identifier), data
            )[0]

    def instantiate_work_template(
        self,
        workspace_id: UUID,
        template_id: UUID,
        request: TemplateInstantiationInput | None = None,
        *,
        idempotency_key: str | None = None,
        context: CallerContext | None = None,
    ) -> TemplateInstantiation:
        scope, identifier, ctx = (
            validate(ID, workspace_id),
            validate(ID, template_id),
            caller_context(context),
        )
        data = validate(INSTANTIATE_TEMPLATE, request or {})
        with self._storage.transaction(write=True) as repo:
            require_writable_workspace(require_workspace(repo, scope))
            actor = resolve_caller(repo, scope, ctx)
            identity = creation_key(
                "work_template.instantiate", str(scope), str(actor), idempotency_key
            )
            stamp = creation_fingerprint(
                {"template_id": str(identifier), "request": structured_document(data)}
            )
            prior = previous_creation(repo, identity, stamp)
            if prior is not None:
                return stored_instantiation(
                    find_productivity(
                        repo, scope, _INSTANTIATION, prior, ErrorCode.RESOURCE_NOT_FOUND
                    )
                )
            plan, values = plan_template(
                repo, scope, load_template(repo, scope, identifier), data
            )
            result = create_from_plan(
                repo, scope, actor, plan, data, ctx, parameters=values
            )
            if identity is not None:
                repo.add_creation(identity, CreationResult(stamp, result.id))
            return result

    def list_template_instantiations(
        self,
        workspace_id: UUID,
        template_id: UUID,
        query: Pagination | None = None,
        *,
        context: CallerContext | None = None,
    ) -> Page[TemplateInstantiation]:
        scope, identifier, ctx = (
            validate(ID, workspace_id),
            validate(ID, template_id),
            caller_context(context),
        )
        data = validate(_PAGINATION, query or {})
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            return self._visible_instantiations(
                repo,
                scope,
                load_template(repo, scope, identifier, include_inactive=True),
                data.get("limit", 50),
                data.get("offset", 0),
            )

    @staticmethod
    def _visible_instantiations(
        repo: WorkRepository,
        scope: UUID,
        value: ProductivityRecord,
        limit: int,
        offset: int,
    ) -> Page[TemplateInstantiation]:
        view = DiscoveryView(repo, scope, DiscoveryVisibility.AVAILABLE)
        records = repo.productivity_list(
            scope, _INSTANTIATION, PageQuery(limit=5000), parent=value.target
        )
        if records.has_more:
            raise WorkManagerError(
                ErrorCode.QUERY_EVALUATION_LIMIT,
                "Instantiation lookup exceeds the exact evaluation limit",
            )
        entries: list[TemplateInstantiation] = []
        for raw in records.items:
            entry = stored_instantiation(raw)
            allowed = tuple(
                key
                for key, identifier in entry.node_mapping.items()
                if view.visible(ResourceRef(ResourceKind.WORK_ITEM, identifier))
            )
            if entry.root_id not in {entry.node_mapping[key] for key in allowed}:
                continue
            entries.append(
                replace(
                    entry,
                    node_mapping={key: entry.node_mapping[key] for key in allowed},
                    work_item_ids=tuple(entry.node_mapping[key] for key in allowed),
                    criterion_mapping={
                        key: entry.criterion_mapping[key] for key in allowed
                    },
                    relationship_ids=tuple(
                        edge
                        for edge in entry.relationship_ids
                        if view.visible(ResourceRef(ResourceKind.RELATIONSHIP, edge))
                    ),
                )
            )
        return Page(entries[offset : offset + limit], len(entries), limit, offset)

    def get_template_context(
        self,
        workspace_id: UUID,
        template_id: UUID,
        query: Pagination | None = None,
        *,
        context: CallerContext | None = None,
    ) -> TemplateContext:
        scope, identifier, ctx = (
            validate(ID, workspace_id),
            validate(ID, template_id),
            caller_context(context),
        )
        request = validate(_PAGINATION, query or {})
        limit, offset = request.get("limit", 20), request.get("offset", 0)
        with self._storage.transaction() as repo:
            resolve_caller(repo, scope, ctx)
            value = load_template(repo, scope, identifier, include_inactive=True)
            template = stored_template(value)
            definition = template.definition
            notes: tuple[str, ...] = ()
            try:
                validate_template_types(repo, scope, definition)
            except WorkManagerError as exc:
                notes = (exc.code.value,)
            recent = self._visible_instantiations(repo, scope, value, limit, offset)
            revisions = repo.history_revisions(
                scope,
                value.target,
                HistoryQuery(
                    revision_kind=RevisionKind.DOMAIN_BASELINE,
                    limit=limit,
                    offset=offset,
                ),
            )
            return TemplateContext(
                template,
                len(definition.nodes),
                len(definition.relationships),
                tuple(
                    value
                    for value in definition.parameters
                    if value.get("required") and "default" not in value
                ),
                recent,
                revisions,
                notes,
            )
