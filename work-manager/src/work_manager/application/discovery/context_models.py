from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, NotRequired

from pydantic import Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.discovery.validation import STRICT, VisibilityInput
from work_manager.application.history.validation import (
    HistoricalAnchorInput,
    HistoryTarget,
)
from work_manager.application.validation import Timestamp
from work_manager.core.discovery import QueryReadCut
from work_manager.core.shared import JsonObject, ResourceRef

MAX_CONTEXT_BYTES = 65_536
MAX_CONTEXT_RESOURCES = 100
MAX_CONTEXT_RELATIONSHIPS = 150
MAX_CONTEXT_DEPTH = 12
MAX_CONTEXT_SECTION = 100


class Section(StrEnum):
    DEFINITION = "definition"
    ORIGINAL_CAPTURE = "original_capture"
    LIFECYCLE = "lifecycle"
    ORGANIZATION = "organization"
    ANCESTORS = "ancestors"
    CHILDREN = "children"
    DESCENDANTS = "descendants"
    COLLECTIONS = "collections"
    DEPENDENCIES = "dependencies"
    DEPENDENTS = "dependents"
    BLOCKERS = "blockers"
    PLANNING = "planning"
    ASSIGNMENTS = "assignments"
    KNOWLEDGE = "knowledge"
    DECISIONS = "decisions"
    FINDINGS = "findings"
    ASSUMPTIONS = "assumptions"
    RISKS = "risks"
    DOCUMENTS = "documents"
    REFERENCES = "references"
    CRITERIA = "criteria"
    RESULTS = "results"
    EVIDENCE = "evidence"
    ASSESSMENTS = "assessments"
    OUTCOMES = "outcomes"
    ACCEPTANCE = "acceptance"
    RECENT_ACTIVITY = "recent_activity"
    DEFINITION_CHANGES = "definition_changes"
    HISTORY = "history"
    HISTORICAL = "historical"
    LABELS = "labels"


SectionInput = Literal[
    "definition",
    "original_capture",
    "lifecycle",
    "organization",
    "ancestors",
    "children",
    "descendants",
    "collections",
    "dependencies",
    "dependents",
    "blockers",
    "planning",
    "assignments",
    "knowledge",
    "decisions",
    "findings",
    "assumptions",
    "risks",
    "documents",
    "references",
    "criteria",
    "results",
    "evidence",
    "assessments",
    "outcomes",
    "acceptance",
    "recent_activity",
    "definition_changes",
    "history",
    "historical",
    "labels",
]
ProfileInput = Literal[
    "minimal", "planning", "implementation", "review", "handover", "historical"
]
Depth = Annotated[int, Field(ge=0, le=MAX_CONTEXT_DEPTH)]
SectionLimit = Annotated[int, Field(ge=0, le=MAX_CONTEXT_SECTION)]


@with_config(STRICT)
class ContextExpansionInput(TypedDict, total=False):
    ancestor_depth: Depth
    descendant_depth: Depth
    dependency_depth: Depth
    knowledge_limit: SectionLimit
    history_limit: SectionLimit


@with_config(STRICT)
class ContextBudgetInput(TypedDict, total=False):
    maximum_resources: Annotated[int, Field(ge=1, le=MAX_CONTEXT_RESOURCES)]
    maximum_relationships: Annotated[int, Field(ge=0, le=MAX_CONTEXT_RELATIONSHIPS)]
    maximum_depth: Depth
    maximum_serialized_bytes: Annotated[int, Field(ge=1, le=MAX_CONTEXT_BYTES)]
    section_limits: dict[SectionInput, SectionLimit]


@with_config(STRICT)
class ContextOptions(TypedDict, total=False):
    profile: ProfileInput
    include: Annotated[list[SectionInput], Field(max_length=40)]
    exclude: Annotated[list[SectionInput], Field(max_length=40)]
    expansion: ContextExpansionInput
    budget: ContextBudgetInput
    visibility: VisibilityInput
    historical_anchor: HistoricalAnchorInput
    include_later: bool
    section_offsets: dict[SectionInput, Annotated[int, Field(ge=0, le=5000)]]
    critical_offset: Annotated[int, Field(ge=0, le=5000)]
    as_of: Timestamp


@with_config(STRICT)
class ContextRequest(ContextOptions):
    subject: HistoryTarget
    project: NotRequired[bool]


OPTIONS = TypeAdapter(ContextOptions)
REQUEST = TypeAdapter(ContextRequest)
PROFILE = TypeAdapter(ProfileInput)


class ContextSectionState(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    OMITTED = "omitted"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class ContextProfile:
    name: ProfileInput
    version: int
    sections: tuple[Section, ...]
    ancestor_depth: int
    descendant_depth: int
    dependency_depth: int
    knowledge_limit: int
    history_limit: int


_MINIMAL = (Section.DEFINITION, Section.LIFECYCLE, Section.PLANNING)
PROFILES: dict[ProfileInput, ContextProfile] = {
    "minimal": ContextProfile("minimal", 1, _MINIMAL, 0, 0, 0, 0, 0),
    "planning": ContextProfile(
        "planning",
        1,
        (
            *_MINIMAL,
            Section.ORGANIZATION,
            Section.ANCESTORS,
            Section.DESCENDANTS,
            Section.DEPENDENCIES,
            Section.BLOCKERS,
            Section.ASSIGNMENTS,
            Section.ASSUMPTIONS,
            Section.RISKS,
        ),
        3,
        2,
        2,
        20,
        0,
    ),
    "implementation": ContextProfile(
        "implementation",
        1,
        (
            Section.DEFINITION,
            Section.CRITERIA,
            Section.DEPENDENCIES,
            Section.BLOCKERS,
            Section.DECISIONS,
            Section.FINDINGS,
            Section.ASSIGNMENTS,
            Section.REFERENCES,
            Section.DEFINITION_CHANGES,
        ),
        3,
        1,
        2,
        20,
        10,
    ),
    "review": ContextProfile(
        "review",
        1,
        (
            Section.DEFINITION,
            Section.CRITERIA,
            Section.RESULTS,
            Section.EVIDENCE,
            Section.ASSESSMENTS,
            Section.OUTCOMES,
            Section.ACCEPTANCE,
        ),
        0,
        0,
        0,
        0,
        0,
    ),
    "handover": ContextProfile(
        "handover",
        1,
        (
            *_MINIMAL,
            Section.DESCENDANTS,
            Section.DEPENDENCIES,
            Section.BLOCKERS,
            Section.DECISIONS,
            Section.FINDINGS,
            Section.RISKS,
            Section.REFERENCES,
            Section.OUTCOMES,
            Section.ACCEPTANCE,
            Section.RECENT_ACTIVITY,
        ),
        2,
        2,
        2,
        20,
        15,
    ),
    "historical": ContextProfile(
        "historical", 1, (Section.HISTORICAL,), 0, 0, 0, 20, 20
    ),
}


@dataclass(frozen=True, slots=True)
class ContextDiagnostic:
    code: str
    detail: str
    critical: bool = False
    target: ResourceRef | None = None


@dataclass(frozen=True, slots=True)
class ContextSection:
    state: ContextSectionState
    data: tuple[JsonObject, ...]
    limit: int
    continuation: int | None


@dataclass(frozen=True, slots=True)
class ContextManifest:
    included_sections: tuple[Section, ...]
    omitted_sections: tuple[Section, ...]
    resource_count: int
    relationship_count: int
    serialized_bytes: int
    truncated: bool
    truncation_reasons: tuple[str, ...]
    history_coverage_complete: bool | None
    critical_complete: bool
    critical_continuation: int | None


@dataclass(frozen=True, slots=True)
class ContextPackage:
    subject: ResourceRef
    resource_version: int | None
    definition_revision: int | None
    content_revision: int | None
    profile: ProfileInput
    profile_version: int
    read_cut: QueryReadCut
    sections: dict[Section, ContextSection]
    diagnostics: tuple[ContextDiagnostic, ...]
    manifest: ContextManifest
