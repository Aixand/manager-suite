from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal, NotRequired
from uuid import UUID

from pydantic import Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager.application.discovery.validation import STRICT
from work_manager.application.outcomes.validation import CreateCriterion
from work_manager.application.planning.validation import PlanningPatch
from work_manager.application.queries import Page
from work_manager.application.validation import (
    ExternalReferenceInput,
    Identifier,
    Metadata,
    Name,
    Pagination,
    Text,
    Version,
)
from work_manager.core.accountability import Assignment
from work_manager.core.history import Revision
from work_manager.core.organization import Membership
from work_manager.core.relationships import Relationship
from work_manager.core.shared import ResourceRef

MAX_TEMPLATE_NODES = 100
MAX_TEMPLATE_EDGES = 300
MAX_TEMPLATE_DEPTH = 16
MAX_TEMPLATE_PARAMETERS = 40
MAX_TEMPLATE_BYTES = 262_144
MAX_TEMPLATE_CRITERIA = 300

LocalKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
ParameterKind = Literal["string", "integer", "boolean", "priority", "datetime"]
ParameterInput = str | int | bool | datetime
TemplateRelationshipKind = Literal["depends_on", "relates_to", "contributes_to"]


@with_config(STRICT)
class TemplateParameter(TypedDict):
    key: LocalKey
    type: ParameterKind
    required: NotRequired[bool]
    default: NotRequired[ParameterInput]


@with_config(STRICT)
class TemplateCriterion(CreateCriterion, total=False):
    required_parameter: LocalKey


@with_config(STRICT)
class PlanningBindings(TypedDict, total=False):
    priority: LocalKey
    estimated_minutes: LocalKey
    due_at: LocalKey
    planned_start_at: LocalKey
    planned_end_at: LocalKey


@with_config(STRICT)
class TemplateNodeDefinition(TypedDict):
    title: Name
    description: NotRequired[Text]
    type_id: NotRequired[Identifier]
    intent: NotRequired[Text | None]
    expected_outcome: NotRequired[Text | None]
    literal_text: NotRequired[bool]
    planning: NotRequired[PlanningPatch]
    bindings: NotRequired[PlanningBindings]
    criteria: NotRequired[Annotated[list[TemplateCriterion], Field(max_length=50)]]
    metadata: NotRequired[Metadata]
    references: NotRequired[
        Annotated[list[ExternalReferenceInput], Field(max_length=50)]
    ]


@with_config(STRICT)
class TemplateNode(TemplateNodeDefinition):
    key: LocalKey
    parent_key: NotRequired[LocalKey | None]


@with_config(STRICT)
class TemplateRelationship(TypedDict):
    source_key: LocalKey
    target_key: LocalKey
    kind: TemplateRelationshipKind
    description: NotRequired[Text]


@with_config(STRICT)
class TemplateSpecification(TypedDict, total=False):
    definition: TemplateNodeDefinition
    nodes: Annotated[
        list[TemplateNode], Field(min_length=1, max_length=MAX_TEMPLATE_NODES)
    ]
    parameters: Annotated[
        list[TemplateParameter], Field(max_length=MAX_TEMPLATE_PARAMETERS)
    ]
    relationships: Annotated[
        list[TemplateRelationship], Field(max_length=MAX_TEMPLATE_EDGES)
    ]


@with_config(STRICT)
class CreateWorkTemplate(TemplateSpecification):
    name: Name
    key: NotRequired[Name]
    description: NotRequired[Text]
    metadata: NotRequired[Metadata]


@with_config(STRICT)
class WorkTemplatePatch(TemplateSpecification, total=False):
    name: Name
    description: Text
    metadata: Metadata


@with_config(STRICT)
class WorkTemplateQuery(Pagination, total=False):
    include_inactive: bool


@with_config(STRICT)
class WorkPlacement(TypedDict, total=False):
    target_parent_id: Identifier | None
    target_collection_ids: Annotated[list[Identifier], Field(max_length=30)]


@with_config(STRICT)
class TemplateInstantiationInput(WorkPlacement, total=False):
    template_content_revision: Version
    parameters: Annotated[
        dict[LocalKey, ParameterInput], Field(max_length=MAX_TEMPLATE_PARAMETERS)
    ]


@dataclass(frozen=True, slots=True)
class TemplateDefinition:
    nodes: tuple[TemplateNode, ...]
    parameters: tuple[TemplateParameter, ...]
    relationships: tuple[TemplateRelationship, ...]

    @property
    def root_key(self) -> str:
        return self.nodes[0]["key"]


@dataclass(frozen=True, slots=True)
class WorkTemplate:
    id: UUID
    workspace_id: UUID
    key: str
    name: str
    description: str
    definition: TemplateDefinition
    active: bool
    version: int
    content_revision: int
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    metadata: Metadata
    source_work_item_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class TemplateInstantiation:
    id: UUID
    root_id: UUID
    work_item_ids: tuple[UUID, ...]
    node_mapping: dict[str, UUID]
    criterion_mapping: dict[str, tuple[UUID, ...]]
    relationship_ids: tuple[UUID, ...]
    template_id: UUID | None
    template_content_revision: int | None
    source_mapping: dict[UUID, UUID]
    resource_mapping: dict[UUID, UUID]
    omitted_relationships: tuple[str, ...]
    created_at: datetime
    created_by: UUID


@dataclass(frozen=True, slots=True)
class TemplatePlan:
    root_key: str
    nodes: tuple[TemplateNode, ...]
    relationships: tuple[TemplateRelationship, ...]
    template_id: UUID | None = None
    template_content_revision: int | None = None
    source: ResourceRef | None = None
    omitted_relationships: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CloneReferences:
    internal_edges: tuple[Relationship, ...] = ()
    external_dependencies: tuple[Relationship, ...] = ()
    memberships: tuple[Membership, ...] = ()
    assignments: tuple[Assignment, ...] = ()
    criterion_sources: dict[str, tuple[UUID, ...]] | None = None
    metadata_keys: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TemplateContext:
    template: WorkTemplate
    node_count: int
    relationship_count: int
    required_parameters: tuple[TemplateParameter, ...]
    recent_instantiations: Page[TemplateInstantiation]
    revisions: Page[Revision]
    diagnostics: tuple[str, ...] = ()

    @property
    def truncated(self) -> bool:
        return self.recent_instantiations.has_more or self.revisions.has_more


CREATE_TEMPLATE = TypeAdapter(CreateWorkTemplate)
PATCH_TEMPLATE = TypeAdapter(WorkTemplatePatch)
LIST_TEMPLATES = TypeAdapter(WorkTemplateQuery)
INSTANTIATE_TEMPLATE = TypeAdapter(TemplateInstantiationInput)
SPECIFICATION = TypeAdapter(TemplateSpecification)
