from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager.application.validation import (
    ExternalReferenceInput,
    Identifier,
    Metadata,
    Name,
    Pagination,
    Text,
    Version,
    VisibilityInput,
)

STRICT = ConfigDict(extra="forbid", strict=True)
RelationshipKindInput = Literal[
    "relates_to",
    "depends_on",
    "duplicates",
    "supersedes",
    "contributes_to",
    "documents",
    "informs",
    "produced_by",
    "applies_to",
]
RelationshipDirectionInput = Literal["incoming", "outgoing", "both"]


@with_config(STRICT)
class WorkItemRef(TypedDict):
    kind: Literal["work_item"]
    id: Identifier


@with_config(STRICT)
class KnowledgeRecordRef(TypedDict):
    kind: Literal["knowledge_record"]
    id: Identifier


RelationshipEndpointKind = Literal["work_item", "knowledge_record"]
RelationshipEndpoint = Annotated[
    WorkItemRef | KnowledgeRecordRef, Field(discriminator="kind")
]


@with_config(STRICT)
class RelationshipFields(TypedDict, total=False):
    description: Text
    reason: Text | None
    metadata: Metadata


@with_config(STRICT)
class CreateRelationship(RelationshipFields):
    kind: RelationshipKindInput
    source: RelationshipEndpoint
    target: RelationshipEndpoint
    workspace_id: NotRequired[Identifier]


@with_config(STRICT)
class RelationshipPatch(RelationshipFields):
    pass


@with_config(STRICT)
class RelationshipQueryInput(Pagination, total=False):
    kind: RelationshipKindInput
    source_id: Identifier
    target_id: Identifier
    source_kind: RelationshipEndpointKind
    target_kind: RelationshipEndpointKind
    knowledge_record_id: Identifier
    work_item_id: Identifier
    direction: RelationshipDirectionInput
    removal_state: VisibilityInput
    sort: Literal["created_at", "updated_at"]
    sort_direction: Literal["asc", "desc"]


@with_config(STRICT)
class AddDependency(RelationshipFields):
    dependent_id: Identifier
    prerequisite_id: Identifier


@with_config(STRICT)
class RemoveRelationship(TypedDict):
    relationship_id: Identifier
    expected_version: Version
    reason: NotRequired[Text]


@with_config(STRICT)
class CreateWorkBlocker(TypedDict):
    title: Name
    description: NotRequired[Text]
    references: NotRequired[list[ExternalReferenceInput]]


@with_config(STRICT)
class WorkBlockerPatch(TypedDict, total=False):
    title: Name
    description: Text
    references: list[ExternalReferenceInput]


@with_config(STRICT)
class WorkBlockerQueryInput(Pagination, total=False):
    work_item_id: Identifier
    resolution_state: VisibilityInput


ActionableProfile = Literal["default", "external_consumer"]


@with_config(STRICT)
class CoordinationQueryInput(Pagination, total=False):
    include_archived: bool
    include_deleted: bool


@with_config(STRICT)
class DependencyGraphQueryInput(TypedDict, total=False):
    direction: RelationshipDirectionInput
    max_depth: Annotated[int, Field(ge=0, le=200)]
    max_nodes: Annotated[int, Field(ge=1, le=1000)]
    max_edges: Annotated[int, Field(ge=0, le=5000)]


@with_config(STRICT)
class DependencyPathQueryInput(DependencyGraphQueryInput, total=False):
    max_paths: Annotated[int, Field(ge=1, le=100)]


@with_config(STRICT)
class ReopenPrerequisitePreview(TypedDict):
    kind: Literal["reopen_prerequisite"]
    work_item_id: Identifier
    destination_category: NotRequired[Literal["pending", "active"]]


@with_config(STRICT)
class CancelPrerequisitePreview(TypedDict):
    kind: Literal["cancel_prerequisite"]
    work_item_id: Identifier


@with_config(STRICT)
class DeletePrerequisitePreview(TypedDict):
    kind: Literal["delete_prerequisite"]
    work_item_id: Identifier


@with_config(STRICT)
class SupersedePrerequisitePreview(TypedDict):
    kind: Literal["supersede_prerequisite"]
    work_item_id: Identifier


@with_config(STRICT)
class AddDependencyPreview(TypedDict):
    kind: Literal["add_dependency"]
    dependent_id: Identifier
    prerequisite_id: Identifier


@with_config(STRICT)
class RemoveDependencyPreview(TypedDict):
    kind: Literal["remove_dependency"]
    relationship_id: Identifier


DependencyChange = Annotated[
    ReopenPrerequisitePreview
    | CancelPrerequisitePreview
    | DeletePrerequisitePreview
    | SupersedePrerequisitePreview
    | AddDependencyPreview
    | RemoveDependencyPreview,
    Field(discriminator="kind"),
]
