from collections import defaultdict
from dataclasses import dataclass
from typing import Annotated, Literal, NotRequired
from uuid import UUID, uuid5

from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.common import require_writable_workspace, resolve_caller
from work_manager.application.discovery.validation import parse_query
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.intake.creation import caller_context
from work_manager.application.portability.codec import (
    MAX_PACKAGE_RECORDS,
    PackageInput,
    PackageInspection,
    inspect_package,
    parse_package,
    resource_groups,
)
from work_manager.application.portability.invariants import (
    chronology_errors,
    history_errors,
    immutable_errors,
)
from work_manager.application.portability.productivity import productivity_errors
from work_manager.application.portability.references import (
    CatalogEntry,
    Key,
    catalog_index,
    compatible_record,
    key_for,
    references_for,
)
from work_manager.application.ports import Storage, WorkRepository
from work_manager.application.validation import CallerContext, Identifier, validate
from work_manager.core.dependency_graph import find_cycle
from work_manager.core.history_links import typed_ref
from work_manager.core.shared import (
    new_id,
)

ImportMode = Literal["preserve_identity", "remap_identity"]
ConflictPolicy = Literal["reject", "reuse_identical", "remap_eligible_definition"]


@with_config(ConfigDict(extra="forbid", strict=True))
class ConfigurationMapping(TypedDict):
    family: Literal["actors", "work_types", "statuses", "collections", "labels"]
    source_id: Identifier
    target_id: Identifier


@with_config(ConfigDict(extra="forbid", strict=True))
class ImportConfiguration(TypedDict):
    mode: ImportMode
    target_workspace_id: Identifier | None
    conflict_policy: NotRequired[ConflictPolicy]
    configuration_mappings: NotRequired[
        Annotated[list[ConfigurationMapping], Field(max_length=1000)]
    ]


_OPTIONS = TypeAdapter(ImportConfiguration)
_CONFIGURATION_FAMILIES = frozenset({"actors", "work_types", "statuses"})
_REMAPPABLE = frozenset(
    {
        "work_items",
        "collections",
        "memberships",
        "relationships",
        "acceptance_criteria",
        "labels",
        "label_links",
        "knowledge_records",
        "productivity_records",
    }
)


def validate_import_configuration(
    configuration: ImportConfiguration,
) -> ImportConfiguration:
    try:
        config = validate(_OPTIONS, configuration)
        return {"conflict_policy": "reject", "configuration_mappings": [], **config}
    except WorkManagerError as error:
        raise WorkManagerError(
            ErrorCode.INVALID_IMPORT_CONFIGURATION, "Import configuration is invalid"
        ) from error


@dataclass(frozen=True, slots=True)
class ImportDiagnostic:
    code: ErrorCode
    message: str
    family: str | None = None
    source_identity: str | None = None


@dataclass(frozen=True, slots=True)
class ImportValidationResult:
    manifest: schema.ExportManifest | None
    format_supported: bool
    integrity_valid: bool
    errors: tuple[ImportDiagnostic, ...]
    warnings: tuple[ImportDiagnostic, ...] = ()

    @property
    def valid(self) -> bool:
        return not self.errors


@dataclass(frozen=True, slots=True)
class ResourceIdentityMapping:
    family: str
    source_identity: str
    target_identity: str
    reused: bool


@dataclass(frozen=True, slots=True)
class ImportConflict:
    family: str
    source_identity: str
    reason: str
    resolution_policy: ConflictPolicy


@dataclass(frozen=True, slots=True)
class ImportPlan:
    id: UUID
    package: schema.PortabilityPackage
    configuration: ImportConfiguration
    target_workspace_id: UUID
    target_generation: int | None
    validation: ImportValidationResult
    identity_mapping: tuple[ResourceIdentityMapping, ...]
    conflicts: tuple[ImportConflict, ...]

    @property
    def executable(self) -> bool:
        return self.validation.valid and not self.conflicts


@dataclass(frozen=True, slots=True)
class ImportResult:
    operation_id: UUID
    package_id: UUID
    workspace_id: UUID
    source_workspace_id: UUID
    imported_by: UUID
    package_digest: str
    committed: bool
    created_counts: dict[str, int]
    reused_counts: dict[str, int]
    remapped_counts: dict[str, int]
    identity_mapping: tuple[ResourceIdentityMapping, ...]


def _issue(entry: CatalogEntry, reason: str) -> ImportDiagnostic:
    return ImportDiagnostic(ErrorCode.INVALID_PACKAGE_REFERENCE, reason, *entry.key)


def _references(
    entry: CatalogEntry, catalog: dict[Key, CatalogEntry], definition: bool
) -> list[ImportDiagnostic]:
    for prop in ("source", "target", "parent"):
        raw = entry.record.get(prop)
        if raw is not None and typed_ref(raw) is None:
            return [_issue(entry, f"Invalid typed {prop} reference")]
    return [
        _issue(entry, f"Missing reference required by {ref.property}")
        for ref in references_for(entry, include_history=not definition)
        if ref.key not in catalog and ref.classification != "optional"
    ]


def _graphs(catalog: dict[Key, CatalogEntry]) -> list[ImportDiagnostic]:
    graphs: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for (family, identifier), entry in catalog.items():
        row = entry.record
        if family in {"work_items", "collections"}:
            prop = "parent_id" if family == "work_items" else "parent_collection_id"
            if isinstance(parent := row.get(prop), str):
                graphs[family][identifier].append(parent)
        if family == "relationships" and row.get("deleted_at") is None:
            kind = row.get("kind")
            source, target = typed_ref(row.get("source")), typed_ref(row.get("target"))
            if (
                kind in {"depends_on", "supersedes", "decision_supersedes"}
                and source
                and target
            ):
                graphs[str(kind)][f"{source.kind}:{source.id}"].append(
                    f"{target.kind}:{target.id}"
                )
    return [
        ImportDiagnostic(
            ErrorCode.IMPORT_VALIDATION_FAILED, "Directed graph contains a cycle", graph
        )
        for graph, adjacency in sorted(graphs.items())
        if find_cycle(adjacency)
    ]


def _uniqueness(catalog: dict[Key, CatalogEntry]) -> list[ImportDiagnostic]:
    seen: set[tuple[str, ...]] = set()
    errors: list[ImportDiagnostic] = []
    for (family, _), entry in catalog.items():
        row = entry.record
        keys: list[tuple[str, ...]] = []
        if family == "assignments" and row.get("ended_at") is None:
            item, role, actor = (
                str(row[name]) for name in ("work_item_id", "role", "actor_id")
            )
            keys.append((family, item, role, actor))
            if role == "owner":
                keys.append((family, item, "owner"))
        if family in {"work_types", "statuses", "actors", "labels"}:
            keys.append((family, str(row["key"])))
        if family == "relationships" and row.get("deleted_at") is None:
            source, target, kind = (
                typed_ref(row.get("source")),
                typed_ref(row.get("target")),
                str(row.get("kind")),
            )
            if source is not None and target is not None:
                keys.append((family, kind, str(source), str(target)))
                if kind == "supersedes":
                    keys.append((family, kind, str(target)))
                if kind == "duplicates":
                    keys.append((family, kind, str(source)))
        if family == "productivity_records":
            if row.get("key") is not None:
                keys.append((family, str(row["kind"]), str(row["key"])))
            if row.get("kind") == "recurrence_occurrence":
                keys.append(
                    (
                        family,
                        "recurrence_occurrence",
                        str(typed_ref(row.get("parent"))),
                        str(row["scheduled_for"]),
                    )
                )
        for key in keys:
            if key in seen:
                errors.append(
                    _issue(entry, "Duplicate canonical identity or uniqueness key")
                )
            seen.add(key)
    return errors


def validate_package_graph(
    package: schema.PortabilityPackage,
) -> ImportValidationResult:
    groups = tuple(resource_groups(package["resources"]))
    catalog = catalog_index(groups)
    errors: list[ImportDiagnostic] = []
    for family, resources in groups:
        if resources and family in {
            "comments",
            "work_templates",
            "recurrence_definitions",
            "recurrence_occurrences",
            "saved_views",
        }:
            errors.append(
                ImportDiagnostic(
                    ErrorCode.IMPORT_MODE_UNSUPPORTED,
                    "Resource family has no version-one portability adapter",
                    family,
                )
            )
    if len(catalog) != sum(len(resources) for _, resources in groups):
        errors.append(
            ImportDiagnostic(
                ErrorCode.IMPORT_VALIDATION_FAILED,
                "A compound resource identity is duplicated",
            )
        )
    definition = package["manifest"]["profile"] == "definition"
    for ref in package["manifest"]["scope"]["roots"]:
        target = typed_ref({"kind": ref["kind"], "id": ref["id"]})
        if target is None or key_for(target) not in catalog:
            errors.append(
                ImportDiagnostic(
                    ErrorCode.INVALID_PACKAGE_REFERENCE, "A selected resource is absent"
                )
            )
    for entry in catalog.values():
        errors.extend(_references(entry, catalog, definition))
        errors.extend(_issue(entry, error) for error in chronology_errors(entry))
        if (
            entry.record.get("kind") == "saved_view"
            and entry.key[0] == "productivity_records"
        ):
            payload = entry.record.get("payload")
            try:
                parse_query(
                    payload.get("filter") if isinstance(payload, dict) else None
                )
            except WorkManagerError:
                errors.append(_issue(entry, "Saved view query is incompatible"))
        if (
            entry.key[0] == "revisions"
            and entry.record.get("snapshot_schema_version") != 1
        ):
            errors.append(_issue(entry, "Historical snapshot version is unsupported"))
    errors.extend(_graphs(catalog))
    errors.extend(_uniqueness(catalog))
    errors.extend(_issue(value, error) for value, error in immutable_errors(catalog))
    complete = package["manifest"]["history_coverage"]["complete"]
    errors.extend(_issue(value, error) for value, error in productivity_errors(catalog))
    errors.extend(
        _issue(value, error) for value, error in history_errors(catalog, complete)
    )
    warnings = tuple(
        ImportDiagnostic(
            ErrorCode.INVALID_PACKAGE_REFERENCE,
            f"An optional package reference is unresolved at {value['property']}",
        )
        for value in package["manifest"]["unresolved_references"]
    )
    return ImportValidationResult(
        package["manifest"], True, True, tuple(errors), warnings
    )


def build_import_plan(
    repo: WorkRepository,
    package: schema.PortabilityPackage,
    config: ImportConfiguration,
    context: CallerContext,
    identifier: UUID,
) -> ImportPlan:
    report = validate_package_graph(package)
    source = UUID(package["manifest"]["scope"]["workspace_id"])
    mode, policy = config["mode"], config.get("conflict_policy", "reject")
    target = config["target_workspace_id"] or (
        source if mode == "preserve_identity" else uuid5(identifier, "workspace")
    )
    profile = package["manifest"]["profile"]
    groups = tuple(resource_groups(package["resources"]))
    catalog = catalog_index(groups)
    existing = repo.get_workspace(target)
    conflicts: list[ImportConflict] = []
    if mode == "remap_identity" and profile != "definition":
        conflicts.append(
            ImportConflict(
                "workspaces",
                str(source),
                "Identity remapping requires a definition package",
                policy,
            )
        )
    if mode == "preserve_identity" and profile == "full" and source != target:
        conflicts.append(
            ImportConflict(
                "workspaces",
                str(source),
                "Historical transfer requires the source workspace identity",
                policy,
            )
        )
    if config["target_workspace_id"] is not None and existing is None:
        conflicts.append(
            ImportConflict(
                "workspaces",
                str(source),
                "Selected target workspace is unavailable",
                policy,
            )
        )
    if config["target_workspace_id"] is None and existing is not None:
        conflicts.append(
            ImportConflict(
                "workspaces",
                str(source),
                "Workspace identity is already in use",
                policy,
            )
        )
    if (
        caller_scope := context.get("workspace_id")
    ) is not None and caller_scope != target:
        raise WorkManagerError(
            ErrorCode.WORKSPACE_MISMATCH, "Caller context refers to another workspace"
        )
    generation = None
    target_records: dict[Key, CatalogEntry] = {}
    if existing is not None:
        resolve_caller(repo, target, context)
        require_writable_workspace(existing)
        generation = repo.discovery_cut(target)[0]
        target_families = frozenset(name for name, _ in groups)
        target_records = catalog_index(
            repo.portability_catalog(
                target, target_families, MAX_PACKAGE_RECORDS
            ).items()
        )
    explicit: dict[Key, str] = {}
    for value in config.get("configuration_mappings", []):
        key: Key = (value["family"], str(value["source_id"]))
        destination: Key = (value["family"], str(value["target_id"]))
        origin = catalog.get(key)
        compatible = target_records.get(destination)
        if (
            key in explicit
            or origin is None
            or compatible is None
            or profile == "full"
            and key != destination
            or not _compatible_configuration(origin, compatible, value["family"])
        ):
            conflicts.append(
                ImportConflict(
                    *key,
                    "Configuration mapping is invalid for this target workspace",
                    policy,
                )
            )
        else:
            explicit[key] = destination[1]
    mappings: list[ResourceIdentityMapping] = []
    identities: dict[str, list[UUID]] = defaultdict(list)
    if mode == "preserve_identity":
        for key, entry in catalog.items():
            if (
                key not in explicit
                and entry.key[0] != "workspaces"
                and isinstance(resource_id := entry.record.get("id"), str)
            ):
                identities[key[0]].append(UUID(resource_id))
    occupied = repo.portability_collisions(
        target, {family: tuple(values) for family, values in identities.items()}
    )
    natural_keys = {
        _natural_key(entry): key
        for key, entry in target_records.items()
        if _natural_key(entry) is not None
    }
    for key, entry in sorted(catalog.items()):
        family, source_identity = key
        target_identity = explicit.get(key, source_identity)
        reused = key in explicit
        if family in {"workspaces", "workspace_defaults", "lifecycle_configurations"}:
            target_identity = str(target)
            reused |= existing is not None
        elif not reused and mode == "remap_identity":
            target_identity = str(uuid5(identifier, f"{family}:{source_identity}"))
            if existing is not None and family in _CONFIGURATION_FAMILIES:
                identical = target_records.get(key)
                if (
                    policy == "reuse_identical"
                    and identical is not None
                    and identical.record == entry.record
                ):
                    reused, target_identity = True, source_identity
                else:
                    conflicts.append(
                        ImportConflict(
                            *key,
                            "Supporting configuration requires an explicit mapping",
                            policy,
                        )
                    )
        elif (
            not reused
            and (previous := target_records.get((family, target_identity))) is not None
        ):
            proposed = (
                compatible_record(entry, explicit, target)
                if profile == "current_state"
                else entry.record
            )
            if previous.record == proposed and policy == "reuse_identical":
                reused = True
            elif (
                profile == "definition"
                and policy == "remap_eligible_definition"
                and family in _REMAPPABLE
            ):
                target_identity = str(uuid5(identifier, f"{family}:{source_identity}"))
            else:
                conflicts.append(
                    ImportConflict(
                        *key, "Target already contains this resource identity", policy
                    )
                )
        elif not reused and key in occupied:
            if (
                profile == "definition"
                and policy == "remap_eligible_definition"
                and family in _REMAPPABLE
            ):
                target_identity = str(uuid5(identifier, f"{family}:{source_identity}"))
            else:
                conflicts.append(
                    ImportConflict(
                        *key,
                        "Resource identity is already in use in this installation",
                        policy,
                    )
                )
        natural = natural_keys.get(_natural_key(entry))
        if not reused and natural is not None and natural != (family, target_identity):
            conflicts.append(
                ImportConflict(
                    *key,
                    "Supporting configuration key conflicts with an existing record",
                    policy,
                )
            )
        mappings.append(
            ResourceIdentityMapping(family, source_identity, target_identity, reused)
        )
    if existing is not None and not conflicts and report.valid:
        resolved = {
            (value.family, value.source_identity): value.target_identity
            for value in mappings
        }
        combined = dict(target_records)
        for value in mappings:
            if value.reused:
                continue
            source_key = (value.family, value.source_identity)
            destination_key = (value.family, value.target_identity)
            entry = catalog[source_key]
            combined[destination_key] = CatalogEntry(
                destination_key,
                compatible_record(entry, resolved, target),
                entry.target,
            )
        if _graphs(combined) or _uniqueness(combined):
            conflicts.append(
                ImportConflict(
                    "workspaces",
                    str(source),
                    "Target resources violate a graph or uniqueness constraint",
                    policy,
                )
            )
    return ImportPlan(
        identifier,
        package,
        config,
        target,
        generation,
        report,
        tuple(mappings),
        tuple(conflicts),
    )


def _natural_key(entry: CatalogEntry) -> tuple[str, str, str] | None:
    key = entry.record.get("key")
    if entry.key[0] not in _CONFIGURATION_FAMILIES | {
        "labels",
        "productivity_records",
    } or not isinstance(key, str):
        return None
    return entry.key[0], str(entry.record.get("kind", "")), key


def _compatible_configuration(
    source: CatalogEntry, target: CatalogEntry, family: str
) -> bool:
    keys = {
        "work_types": ("key", "active"),
        "statuses": ("category", "active"),
        "actors": ("kind", "active"),
    }.get(family, ())
    return all(source.record.get(key) == target.record.get(key) for key in keys)


@dataclass(slots=True)
class PortabilityValidationOperations:
    _storage: Storage

    def inspect_import_package(self, source: PackageInput) -> PackageInspection:
        return inspect_package(source)

    def validate_import_package(self, source: PackageInput) -> ImportValidationResult:
        try:
            package = parse_package(source)
        except WorkManagerError as error:
            return ImportValidationResult(
                None,
                error.code is not ErrorCode.UNSUPPORTED_PORTABILITY_VERSION,
                False,
                (ImportDiagnostic(error.code, error.message),),
            )
        return validate_package_graph(package)

    def prepare_import_plan(
        self,
        source: PackageInput,
        configuration: ImportConfiguration,
        *,
        context: CallerContext | None = None,
    ) -> ImportPlan:
        package = parse_package(source)
        config = validate_import_configuration(configuration)
        with self._storage.transaction() as repo:
            return build_import_plan(
                repo, package, config, caller_context(context), new_id()
            )

    def preview_import(
        self,
        source: PackageInput,
        configuration: ImportConfiguration,
        *,
        context: CallerContext | None = None,
    ) -> ImportPlan:
        return self.prepare_import_plan(source, configuration, context=context)
