from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass
from importlib.metadata import version
from typing import Annotated, Literal, cast
from uuid import UUID

from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.discovery.queries import (
    Spec,
    bound_session,
    matching,
    parse_query,
    query_document,
)
from work_manager.application.discovery.visibility import DiscoveryView
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.portability.codec import (
    MAX_PACKAGE_BYTES,
    MAX_PACKAGE_RECORDS,
    content_digest,
    parse_package,
)
from work_manager.application.portability.references import (
    FAMILIES,
    CatalogEntry,
    Key,
    catalog_index,
    key_for,
    references_for,
    visible_optional_references,
)
from work_manager.application.ports import Storage
from work_manager.application.validation import CallerContext, validate
from work_manager.application.visibility import ID, VisibilityInput
from work_manager.core.discovery import DiscoveryVisibility
from work_manager.core.documents import timestamp
from work_manager.core.history_links import typed_ref
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import (
    JsonObject,
    JsonValue,
    ResourceKind,
    ResourceRef,
    new_id,
)

_CONFIGURATION = frozenset(
    {
        "workspaces",
        "work_types",
        "statuses",
        "status_transitions",
        "workspace_defaults",
        "lifecycle_configurations",
        "actors",
    }
)
_DEFINITIONS = _CONFIGURATION | frozenset(
    {
        "work_items",
        "collections",
        "memberships",
        "relationships",
        "labels",
        "label_links",
        "acceptance_criteria",
        "productivity_records",
    }
)
_HISTORY = frozenset({"history_operations", "activity_events", "revisions"})
_ALL = (
    _DEFINITIONS
    | frozenset(FAMILIES.values())
    | _HISTORY
    | {"actor_external_identities"}
    | frozenset(
        {"decision_revisions", "work_definition_baselines", "evidence_associations"}
    )
)
_OUTCOMES = frozenset(
    {
        "work_results",
        "evidence",
        "evidence_associations",
        "criterion_assessments",
        "outcome_assessments",
        "outcome_acceptances",
    }
)
IncludeDomain = Literal[
    "knowledge", "assignments", "dependencies", "outcomes", "history"
]


@with_config(ConfigDict(extra="forbid", strict=True))
class ExportConfiguration(TypedDict, total=False):
    profile: schema.ExportProfile
    closure: schema.ExportClosurePolicy
    visibility: VisibilityInput
    include_descendants: bool
    include: Annotated[list[IncludeDomain], Field(max_length=5)]
    max_resources: Annotated[int, Field(ge=1, le=MAX_PACKAGE_RECORDS)]
    max_bytes: Annotated[int, Field(ge=1, le=MAX_PACKAGE_BYTES)]
    max_edges: Annotated[int, Field(ge=1, le=250_000)]
    max_depth: Annotated[int, Field(ge=0, le=128)]


_OPTIONS = TypeAdapter(ExportConfiguration)
_REF = TypeAdapter(schema.ResourceRef)


def _loop_error(limit: str) -> WorkManagerError:
    return WorkManagerError(
        ErrorCode.EXPORT_LIMIT_EXCEEDED, f"Export {limit} limit was exceeded"
    )


def _grouped(entries: Iterable[CatalogEntry]) -> dict[str, list[CatalogEntry]]:
    result: dict[str, list[CatalogEntry]] = defaultdict(list)
    for entry in entries:
        result[entry.key[0]].append(entry)
    return result


def _collect_scope(
    roots: set[Key],
    grouped: dict[str, list[CatalogEntry]],
    kind: schema.ExportScopeKind,
    options: ExportConfiguration,
) -> set[Key]:
    work_ids = {identifier for family, identifier in roots if family == "work_items"}
    collections = {
        identifier for family, identifier in roots if family == "collections"
    }
    include = set(options.get("include", []))
    if collections and kind == "collection":
        for entry in grouped.get("memberships", []):
            if entry.record.get("collection_id") in collections:
                roots.add(entry.key)
                work_ids.add(str(entry.record["work_item_id"]))
    if options.get("include_descendants", kind in {"project", "work_subtree"}):
        children: dict[str, list[str]] = defaultdict(list)
        for entry in grouped.get("work_items", []):
            if isinstance(parent := entry.record.get("parent_id"), str):
                children[parent].append(entry.key[1])
        queue = deque((identifier, 0) for identifier in sorted(work_ids))
        while queue:
            parent, depth = queue.popleft()
            for child in children.get(parent, []):
                if child not in work_ids:
                    if depth >= options.get("max_depth", 32):
                        raise _loop_error("depth")
                    work_ids.add(child)
                    queue.append((child, depth + 1))
    roots.update(("work_items", identifier) for identifier in work_ids)
    owned = {"acceptance_criteria", "work_definition_baselines", "label_links"}
    if "assignments" in include:
        owned.add("assignments")
    if "outcomes" in include:
        owned.update(_OUTCOMES)
    for family in sorted(owned):
        for entry in grouped.get(family, []):
            if entry.record.get("work_item_id") in work_ids:
                roots.add(entry.key)
            elif (
                family == "label_links"
                and (target := typed_ref(entry.record.get("target"))) is not None
                and key_for(target) in roots
            ):
                roots.add(entry.key)
    if "knowledge" in include:
        for entry in grouped.get("knowledge_records", []):
            raw = entry.record.get("scope")
            if isinstance(raw, dict) and (
                raw.get("kind") == "work_item"
                and raw.get("resource_id") in work_ids
                or raw.get("kind") == "collection"
                and raw.get("resource_id") in collections
            ):
                roots.add(entry.key)
    for entry in grouped.get("relationships", []):
        if (source := typed_ref(entry.record.get("source"))) is None or (
            target := typed_ref(entry.record.get("target"))
        ) is None:
            continue
        if (
            key_for(source) in roots
            and key_for(target) in roots
            or (
                "dependencies" in include
                and entry.record.get("kind") == "depends_on"
                and key_for(source) in roots
            )
        ):
            roots.add(entry.key)
    return roots


def _definition_record(entry: CatalogEntry, defaults: JsonObject) -> JsonObject:
    record = entry.record
    if (
        entry.key[0] == "knowledge_records"
        and record.get("kind") == "decision"
        and isinstance(details := record.get("details"), dict)
    ):
        return {
            **record,
            "details": {
                **details,
                "status": "proposed",
                "accepted_content_revision": None,
                "accepted_by": None,
                "accepted_at": None,
                "rejected_by": None,
                "rejected_at": None,
                "rejection_reason": None,
            },
        }
    if entry.key[0] != "work_items":
        return record
    definition = {
        key: value
        for key, value in record.items()
        if key
        not in {
            "deferral",
            "progress",
            "started_at",
            "completed_at",
            "cancelled_at",
            "status_changed_at",
        }
    }
    definition.update(
        status_id=defaults["status_id"],
        disposition="backlog",
        archived_at=None,
        deleted_at=None,
    )
    if isinstance(planning := definition.get("planning"), dict):
        definition["planning"] = {**planning, "actual_minutes": None}
    return definition


def _diagnostic(
    entry: CatalogEntry, target: CatalogEntry | None, prop: str
) -> schema.ExportReferenceDiagnostic | None:
    if entry.target is None:
        return None
    result: schema.ExportReferenceDiagnostic = {
        "source": _REF.validate_python(structured_document(entry.target)),
        "reference": None
        if target is None or target.target is None
        else _REF.validate_python(structured_document(target.target)),
        "property": prop,
        "classification": "optional",
    }
    return result


def _close(
    catalog: dict[Key, CatalogEntry],
    roots: set[Key],
    profile: schema.ExportProfile,
    options: ExportConfiguration,
) -> tuple[set[Key], list[schema.ExportReferenceDiagnostic]]:
    policy = options.get("closure", "required_only")
    pending = deque((key, 0) for key in sorted(roots))
    selected = set(roots)
    unresolved: list[schema.ExportReferenceDiagnostic] = []
    edge_count = 0
    while pending:
        key, depth = pending.popleft()
        if len(selected) > options.get("max_resources", MAX_PACKAGE_RECORDS):
            raise _loop_error("resource")
        entry = catalog[key]
        for reference in references_for(entry, include_history=profile != "definition"):
            edge_count += 1
            if edge_count > options.get("max_edges", 250_000):
                raise _loop_error("reference")
            if reference.key in selected:
                continue
            target = catalog.get(reference.key)
            optional = reference.classification == "optional"
            if target is None and (not optional or policy == "strict_complete"):
                raise WorkManagerError(
                    ErrorCode.EXPORT_CLOSURE_INCOMPLETE,
                    "A required export reference is unavailable",
                )
            if target is None or optional and policy == "required_only":
                if (
                    diagnostic := _diagnostic(entry, target, reference.property)
                ) is not None:
                    unresolved.append(diagnostic)
                continue
            if depth >= options.get("max_depth", 32):
                raise _loop_error("depth")
            selected.add(reference.key)
            pending.append((reference.key, depth + 1))
    return selected, unresolved


@dataclass(slots=True)
class PortabilityExportOperations:
    _storage: Storage

    def _export_package(
        self,
        workspace_id: UUID,
        kind: schema.ExportScopeKind,
        targets: tuple[ResourceRef, ...],
        options: ExportConfiguration | None,
        ctx: CallerContext | None,
        query: Spec | None = None,
    ) -> schema.PortabilityPackage:
        scope = validate(ID, workspace_id)
        config = validate(_OPTIONS, options or {})
        profile = config.get(
            "profile",
            "full"
            if kind == "workspace" or "history" in config.get("include", [])
            else "current_state",
        )
        spec = parse_query(query) if query is not None else None
        mode = DiscoveryVisibility(
            config.get(
                "visibility",
                "historical"
                if profile != "definition" and kind == "workspace"
                else "available",
            )
        )
        if spec is not None:
            if "visibility" in config and mode is not spec.visibility:
                raise WorkManagerError(
                    ErrorCode.INVALID_EXPORT_CONFIGURATION,
                    "Export and discovery visibility differ",
                )
            mode = spec.visibility
        families = (
            (
                _DEFINITIONS | {"knowledge_records"}
                if "knowledge" in config.get("include", [])
                else _DEFINITIONS
            )
            if profile == "definition"
            else _ALL - {"activity_events"}
            if profile == "current_state"
            else _ALL
        )
        with self._storage.transaction() as repo:
            bound = bound_session(
                repo,
                scope,
                caller_context(ctx),
                {
                    "kind": kind,
                    "profile": profile,
                    "visibility": mode.value,
                    "roots": [structured_document(ref) for ref in targets],
                    "query": query_document(spec) if spec is not None else None,
                },
                None,
                None,
            )
            view = DiscoveryView(repo, scope, mode)
            workspace_ref = ResourceRef(ResourceKind.WORKSPACE, scope)
            view.require(workspace_ref)
            if spec is not None:
                targets = tuple(
                    value.record.target
                    for value in matching(repo, view, spec, bound.evaluated_at)
                )
            inventory = repo.portability_catalog(scope, families, MAX_PACKAGE_RECORDS)
            catalog = {
                key: entry
                for key, entry in catalog_index(inventory.items()).items()
                if (entry.target is None or view.visible(entry.target))
                and not (
                    profile == "definition"
                    and key[0] == "productivity_records"
                    and entry.record["kind"] not in {"work_template", "saved_view"}
                )
            }
            if profile == "definition":
                catalog = {
                    key: entry
                    for key, entry in catalog.items()
                    if key[0] != "knowledge_records"
                    or entry.record.get("kind") in {"note", "document", "decision"}
                }
            roots = {key_for(target) for target in targets}
            if not roots.issubset(catalog) or (
                kind
                in {"selection", "collection", "project", "work_item", "work_subtree"}
                and not roots
            ):
                raise WorkManagerError(
                    ErrorCode.EXPORT_SCOPE_UNAVAILABLE,
                    "A selected export resource is unavailable",
                )
            grouped = _grouped(catalog.values())
            if kind == "workspace":
                roots = set(catalog)
                if profile == "current_state":
                    roots = {key for key in roots if key[0] not in _HISTORY}
            else:
                roots = _collect_scope(roots, grouped, kind, config)
                roots.update(
                    key
                    for key in catalog
                    if key[0]
                    in {"workspaces", "workspace_defaults", "lifecycle_configurations"}
                )
            if profile != "definition":
                history_allowed = profile == "full"
                for entry in grouped.get("revisions", []):
                    target = typed_ref(entry.record.get("target"))
                    if target is None or key_for(target) not in roots:
                        continue
                    revision = entry.record.get("revision_kind")
                    if history_allowed or revision in {
                        "domain_baseline",
                        "work_definition",
                    }:
                        roots.add(entry.key)
                if history_allowed and kind != "workspace":
                    for entry in grouped.get("activity_events", []):
                        if (
                            target := typed_ref(entry.record.get("target"))
                        ) is not None and key_for(target) in roots:
                            roots.add(entry.key)
            selected, diagnostics = _close(catalog, roots, profile, config)
            if profile != "definition":
                aliases = {
                    entry.key
                    for entry in grouped.get("revisions", [])
                    if (
                        profile == "full"
                        or entry.record.get("revision_kind")
                        in {"domain_baseline", "work_definition"}
                    )
                    and (target := typed_ref(entry.record.get("target"))) is not None
                    and key_for(target) in selected
                }
                if aliases - selected:
                    selected, diagnostics = _close(
                        catalog, selected | aliases, profile, config
                    )
            defaults = inventory["workspace_defaults"][0]
            groups: dict[str, list[JsonValue]] = {
                name: [] for name in ("workspaces", "actors", "work_items")
            }
            for key, entry in catalog.items():
                if key in selected:
                    safe = CatalogEntry(
                        key, visible_optional_references(entry, catalog), entry.target
                    )
                    groups.setdefault(key[0], []).append(
                        _definition_record(safe, defaults)
                        if profile == "definition"
                        else safe.record
                    )
            full_operations = Counter(
                row.get("operation_id")
                for row in inventory.get("activity_events", [])
                if isinstance(row.get("operation_id"), str)
            )
            included_operations = Counter(
                row.get("operation_id")
                for row in groups.get("activity_events", [])
                if isinstance(row, dict) and isinstance(row.get("operation_id"), str)
            )
            for row in groups.get("history_operations", []):
                if (
                    isinstance(row, dict)
                    and isinstance(operation := row.get("id"), str)
                    and included_operations[operation] < full_operations[operation]
                ):
                    row["partial"] = True
            resources = cast(
                schema.PortabilityResources, {"schema_version": "0.1.0", **groups}
            )
            exported_at, package_id = timestamp(bound.evaluated_at), str(new_id())
            coverage = (
                profile == "full"
                and kind == "workspace"
                and mode is DiscoveryVisibility.HISTORICAL
            )
            dates = sorted(
                recorded_at
                for key in ("history_operations", "revisions")
                for row in groups.get(key, [])
                if isinstance(row, dict)
                and isinstance(recorded_at := row.get("recorded_at"), str)
            )
            omissions: list[schema.ExportOmission] = [
                {
                    "family": name,
                    "reason": "profile" if name not in families else "selection",
                }
                for name in sorted(_ALL - groups.keys())
            ]
            if "relationships" in groups and len(groups["relationships"]) < len(
                grouped.get("relationships", [])
            ):
                omissions.append({"family": "relationships", "reason": "selection"})
            omissions.extend(
                {"family": name, "reason": "operational_state"}
                for name in (
                    "event_delivery",
                    "installation_configuration",
                )
            )
            manifest: schema.ExportManifest = {
                "package_id": package_id,
                "format_version": "1.0.0",
                "exported_at": exported_at,
                "scope": {
                    "kind": kind,
                    "workspace_id": str(scope),
                    "roots": [
                        _REF.validate_python(structured_document(value))
                        for value in sorted(
                            set(targets), key=lambda ref: (ref.kind, ref.id)
                        )
                    ],
                    "query_fingerprint": bound.query_hash if spec is not None else None,
                },
                "profile": profile,
                "closure_policy": config.get("closure", "required_only"),
                "resource_counts": {
                    name: len(values) for name, values in sorted(groups.items())
                },
                "included_families": sorted(groups),
                "omissions": omissions,
                "unresolved_references": diagnostics,
                "history_coverage": {
                    "complete": coverage
                    and not any(
                        isinstance(row, dict) and row.get("backfilled") is True
                        for row in groups.get("revisions", [])
                    )
                    and not any(
                        isinstance(row, dict) and row.get("partial") is True
                        for row in groups.get("history_operations", [])
                    ),
                    "full_history_included": coverage,
                    "required_immutable_records_included": profile != "definition",
                    "earliest_recorded_at": dates[0] if dates else None,
                    "latest_recorded_at": dates[-1] if dates else None,
                },
                "read_cut": {
                    "token": bound.read_cut.token,
                    "evaluated_at": exported_at,
                },
                "integrity": {
                    "algorithm": "sha256",
                    "canonicalization": "work-manager-json-v1",
                    "digest": "",
                },
            }
            package: schema.PortabilityPackage = {
                "format": "work-manager-portability",
                "format_version": "1.0.0",
                "producer_version": version("aixand-work-manager"),
                "domain_schema_version": "0.1.0",
                "package_id": package_id,
                "exported_at": exported_at,
                "manifest": manifest,
                "resources": resources,
            }
            manifest["integrity"]["digest"] = content_digest(package)
            return parse_package(
                package, maximum_bytes=config.get("max_bytes", MAX_PACKAGE_BYTES)
            )

    def export_workspace(
        self,
        workspace_id: UUID,
        options: ExportConfiguration | None = None,
        *,
        context: CallerContext | None = None,
    ) -> schema.PortabilityPackage:
        return self._export_package(workspace_id, "workspace", (), options, context)

    def preview_workspace_export(
        self,
        workspace_id: UUID,
        options: ExportConfiguration | None = None,
        *,
        context: CallerContext | None = None,
    ) -> schema.ExportManifest:
        return self.export_workspace(workspace_id, options, context=context)["manifest"]

    def export_work_item(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        options: ExportConfiguration | None = None,
        *,
        context: CallerContext | None = None,
    ) -> schema.PortabilityPackage:
        return self._export_package(
            workspace_id,
            "work_item",
            (ResourceRef(ResourceKind.WORK_ITEM, validate(ID, work_item_id)),),
            options,
            context,
        )

    def export_work_subtree(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        options: ExportConfiguration | None = None,
        *,
        context: CallerContext | None = None,
    ) -> schema.PortabilityPackage:
        return self._export_package(
            workspace_id,
            "work_subtree",
            (ResourceRef(ResourceKind.WORK_ITEM, validate(ID, work_item_id)),),
            options,
            context,
        )

    def export_project(
        self,
        workspace_id: UUID,
        project_id: UUID,
        options: ExportConfiguration | None = None,
        *,
        context: CallerContext | None = None,
    ) -> schema.PortabilityPackage:
        return self._export_package(
            workspace_id,
            "project",
            (ResourceRef(ResourceKind.WORK_ITEM, validate(ID, project_id)),),
            options,
            context,
        )

    def export_collection(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        options: ExportConfiguration | None = None,
        *,
        context: CallerContext | None = None,
    ) -> schema.PortabilityPackage:
        return self._export_package(
            workspace_id,
            "collection",
            (ResourceRef(ResourceKind.COLLECTION, validate(ID, collection_id)),),
            options,
            context,
        )

    def export_selected_resources(
        self,
        workspace_id: UUID,
        targets: tuple[ResourceRef, ...] = (),
        options: ExportConfiguration | None = None,
        *,
        query: Spec | None = None,
        context: CallerContext | None = None,
    ) -> schema.PortabilityPackage:
        if query is not None and targets:
            raise WorkManagerError(
                ErrorCode.INVALID_EXPORT_CONFIGURATION,
                "Specify explicit resources or a discovery query",
            )
        kind: schema.ExportScopeKind = "query" if query is not None else "selection"
        return self._export_package(
            workspace_id, kind, targets, options, context, query
        )

    def preview_selective_export(
        self,
        workspace_id: UUID,
        targets: tuple[ResourceRef, ...] = (),
        options: ExportConfiguration | None = None,
        *,
        query: Spec | None = None,
        context: CallerContext | None = None,
    ) -> schema.ExportManifest:
        return self.export_selected_resources(
            workspace_id, targets, options, query=query, context=context
        )["manifest"]
