import json
from dataclasses import dataclass, replace

from work_manager.application.discovery.context_models import (
    MAX_CONTEXT_BYTES,
    MAX_CONTEXT_RELATIONSHIPS,
    MAX_CONTEXT_RESOURCES,
    ContextBudgetInput,
    ContextDiagnostic,
    ContextManifest,
    ContextPackage,
    ContextSection,
    ContextSectionState,
    Section,
)
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.outcome_documents import structured_document
from work_manager.core.shared import JsonObject, ResourceKind, ResourceRef


@dataclass(frozen=True, slots=True)
class ContextEntry:
    payload: JsonObject
    target: ResourceRef | None = None
    retain_version: bool = False


@dataclass(frozen=True, slots=True)
class SectionPlan:
    entries: tuple[ContextEntry, ...]
    limit: int
    offset: int
    more: bool = False
    unavailable: bool = False
    unavailable_reason: str | None = None
    boundary_reason: str | None = None


def serialize_context_package(package: ContextPackage) -> bytes:
    return json.dumps(
        structured_document(package),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sized(package: ContextPackage) -> ContextPackage:
    # The serialized byte count is itself part of the serialized representation.
    measured = len(serialize_context_package(package))
    while measured != package.manifest.serialized_bytes:
        package = replace(
            package, manifest=replace(package.manifest, serialized_bytes=measured)
        )
        measured = len(serialize_context_package(package))
    return package


def _body(
    plan: SectionPlan,
    rows: tuple[JsonObject, ...],
    used: int | None = None,
) -> ContextSection:
    if plan.unavailable:
        return ContextSection(ContextSectionState.UNAVAILABLE, (), plan.limit, None)
    covered = len(rows) if used is None else used
    has_more = covered < len(plan.entries) or plan.more
    state = (
        ContextSectionState.PARTIAL
        if has_more or plan.offset or plan.boundary_reason
        else ContextSectionState.COMPLETE
    )
    return ContextSection(
        state, rows, plan.limit, plan.offset + covered if has_more else None
    )


def fit_context(
    root: ContextPackage,
    plans: dict[Section, SectionPlan],
    limits: ContextBudgetInput,
    critical: tuple[ContextDiagnostic, ...],
    *,
    critical_more: bool,
    critical_unavailable: bool,
    critical_offset: int,
) -> ContextPackage:
    bytes_limit = limits.get("maximum_serialized_bytes", MAX_CONTEXT_BYTES)
    resource_limit = limits.get("maximum_resources", MAX_CONTEXT_RESOURCES)
    relationship_limit = limits.get("maximum_relationships", MAX_CONTEXT_RELATIONSHIPS)
    seen: dict[ResourceRef, Section | None] = {root.subject: None}
    counts = 0
    sections = {
        name: _body(plans[name], ())
        if name in plans
        else ContextSection(ContextSectionState.OMITTED, (), 0, None)
        for name in Section
    }
    unavailable = tuple(
        ContextDiagnostic(plan.unavailable_reason or "section_unavailable", name.value)
        for name, plan in plans.items()
        if plan.unavailable
    )
    omitted = tuple(name for name in Section if name not in plans)
    initial_reasons = {
        "section_limit" for plan in plans.values() if plan.more or plan.offset
    }
    initial_reasons.update(
        plan.boundary_reason for plan in plans.values() if plan.boundary_reason
    )
    if critical_more or critical_offset or critical or critical_unavailable:
        initial_reasons.add("critical_diagnostics_partial")
    manifest = ContextManifest(
        tuple(plans),
        omitted,
        1,
        0,
        0,
        any(value.state is ContextSectionState.PARTIAL for value in sections.values())
        or bool(critical or critical_more or critical_offset or critical_unavailable),
        tuple(sorted(initial_reasons)),
        root.manifest.history_coverage_complete,
        not (critical or critical_more or critical_offset or critical_unavailable),
        critical_offset if critical or critical_more else None,
    )
    current = sized(
        replace(
            root,
            sections=sections,
            diagnostics=(*root.diagnostics, *unavailable),
            manifest=manifest,
        )
    )
    if current.manifest.serialized_bytes > bytes_limit:
        raise WorkManagerError(
            ErrorCode.CONTEXT_BUDGET_EXCEEDED,
            "Mandatory context envelope exceeds the byte budget",
            {"minimum_bytes": current.manifest.serialized_bytes},
        )
    reasons = set(initial_reasons)

    for index, diagnostic in enumerate(critical, start=1):
        continued = index < len(critical) or critical_more
        expected_complete = (
            not continued and critical_offset == 0 and not critical_unavailable
        )
        next_reasons = (
            reasons - {"critical_diagnostics_partial"} if expected_complete else reasons
        )
        manifest = replace(
            current.manifest,
            critical_complete=expected_complete,
            critical_continuation=critical_offset + index if continued else None,
            truncation_reasons=tuple(sorted(next_reasons)),
        )
        tentative = sized(
            replace(
                current,
                diagnostics=(*current.diagnostics, diagnostic),
                manifest=manifest,
            )
        )
        if tentative.manifest.serialized_bytes > bytes_limit:
            reasons.add("serialized_byte_limit")
            break
        current, reasons = tentative, set(next_reasons)

    for name, plan in plans.items():
        for index, entry in enumerate(plan.entries, start=1):
            target = entry.target
            known = target is not None and target in seen
            added = target is not None and not known
            association = (
                added
                and target is not None
                and target.kind
                in {
                    ResourceKind.RELATIONSHIP,
                    ResourceKind.LABEL_LINK,
                    ResourceKind.MEMBERSHIP,
                }
            )
            if added and len(seen) >= resource_limit:
                reasons.add("resource_limit")
                break
            if association and counts >= relationship_limit:
                reasons.add("relationship_limit")
                break
            payload: JsonObject = entry.payload
            if known and target is not None and not entry.retain_version:
                prior = seen[target]
                payload = {
                    "target": {"kind": target.kind.value, "id": str(target.id)},
                    "included_in": prior.value if prior is not None else "subject",
                }
            rows = (*current.sections[name].data, payload)
            sections = {**current.sections, name: _body(plan, rows, index)}
            manifest = replace(
                current.manifest,
                resource_count=len(seen) + int(added),
                relationship_count=counts + int(association),
            )
            tentative = sized(replace(current, sections=sections, manifest=manifest))
            # Reserve room for diagnostics about limits discovered after this entry.
            if tentative.manifest.serialized_bytes + 128 > bytes_limit:
                reasons.add("serialized_byte_limit")
                break
            if added and target is not None:
                seen[target] = name
            counts += int(association)
            current = tentative
    if not current.manifest.critical_complete:
        reasons.add("critical_diagnostics_partial")
    unfinished = any(
        value.state is ContextSectionState.PARTIAL
        for value in current.sections.values()
    )
    if not unfinished:
        reasons.discard("section_limit")
    result = sized(
        replace(
            current,
            manifest=replace(
                current.manifest,
                truncated=unfinished or not current.manifest.critical_complete,
                truncation_reasons=tuple(sorted(reasons)),
            ),
        )
    )
    if result.manifest.serialized_bytes > bytes_limit:
        raise WorkManagerError(
            ErrorCode.CONTEXT_BUDGET_EXCEEDED,
            "Context diagnostics exceed the byte budget",
        )
    return result
