from typing import Literal, NotRequired

from pydantic import ConfigDict, with_config
from typing_extensions import TypedDict

from work_manager.application.validation import (
    ExternalReferenceInput,
    Identifier,
    Metadata,
    Name,
    Pagination,
    Text,
    Timestamp,
    Version,
    WorkItemQueryInput,
)

STRICT = ConfigDict(extra="forbid", strict=True)
EvidenceKindInput = Literal[
    "test_result",
    "inspection",
    "review",
    "measurement",
    "artifact",
    "demonstration",
    "observation",
    "external_report",
    "attestation",
    "other",
]
EvidenceClaimInput = Literal["supporting", "contradictory", "inconclusive"]
EvidenceStateInput = Literal["active", "withdrawn", "invalidated"]
CriterionResultInput = Literal[
    "satisfied", "unsatisfied", "inconclusive", "not_applicable"
]
OutcomeResultInput = Literal[
    "achieved", "partially_achieved", "not_achieved", "inconclusive"
]
VerificationStatusInput = Literal[
    "not_assessed", "partial", "verified", "failed", "inconclusive", "stale"
]
AcceptanceStateInput = Literal["not_decided", "accepted", "rejected", "stale"]


@with_config(STRICT)
class CreateCriterion(TypedDict):
    title: Name
    description: NotRequired[Text]
    required: NotRequired[bool]
    metadata: NotRequired[Metadata]


@with_config(STRICT)
class CriterionPatch(TypedDict, total=False):
    title: Name
    description: Text
    required: bool
    metadata: Metadata


@with_config(STRICT)
class CriterionQueryInput(Pagination, total=False):
    required: bool
    removal_state: Literal["active", "any", "only"]


@with_config(STRICT)
class WorkResultInput(TypedDict):
    work_item_id: Identifier
    definition_revision: Version
    summary: Name
    details: NotRequired[Text]
    limitations: NotRequired[list[Text]]
    references: NotRequired[list[ExternalReferenceInput]]
    workspace_id: NotRequired[Identifier]


@with_config(STRICT)
class RegisterEvidence(TypedDict):
    work_item_id: Identifier
    definition_revision: Version
    kind: EvidenceKindInput
    title: Name
    summary: NotRequired[Text]
    content: NotRequired[Text]
    claim: NotRequired[EvidenceClaimInput]
    observed_at: NotRequired[Timestamp]
    source_actor_id: NotRequired[Identifier]
    work_result_id: NotRequired[Identifier]
    references: NotRequired[list[ExternalReferenceInput]]
    criterion_ids: NotRequired[list[Identifier]]
    supporting_evidence_ids: NotRequired[list[Identifier]]
    supporting_result_ids: NotRequired[list[Identifier]]
    replaces_evidence_id: NotRequired[Identifier]
    metadata: NotRequired[Metadata]
    workspace_id: NotRequired[Identifier]


@with_config(STRICT)
class EvidenceReassociation(TypedDict):
    definition_revision: Version
    criterion_ids: NotRequired[list[Identifier]]
    work_result_id: NotRequired[Identifier]
    reason: NotRequired[Text]


@with_config(STRICT)
class EvidenceQueryInput(Pagination, total=False):
    work_item_id: Identifier
    definition_revision: Version
    criterion_id: Identifier
    kind: EvidenceKindInput
    status: EvidenceStateInput
    recorded_by: Identifier
    observed_from: Timestamp
    observed_to: Timestamp


@with_config(STRICT)
class AssessCriterion(TypedDict):
    work_item_id: Identifier
    definition_revision: Version
    criterion_id: Identifier
    criterion_revision: Version
    result: CriterionResultInput
    rationale: Text
    expected_assessment_id: Identifier | None
    evidence_ids: NotRequired[list[Identifier]]
    workspace_id: NotRequired[Identifier]


@with_config(STRICT)
class AssessOutcome(TypedDict):
    work_item_id: Identifier
    definition_revision: Version
    result: OutcomeResultInput
    rationale: Text
    expected_assessment_id: Identifier | None
    summary: NotRequired[Text]
    work_result_id: NotRequired[Identifier]
    criterion_assessment_ids: NotRequired[list[Identifier]]
    evidence_ids: NotRequired[list[Identifier]]
    workspace_id: NotRequired[Identifier]


@with_config(STRICT)
class CriterionAssessmentQuery(Pagination, total=False):
    work_item_id: Identifier
    definition_revision: Version
    criterion_id: Identifier
    result: CriterionResultInput


@with_config(STRICT)
class OutcomeAssessmentQuery(Pagination, total=False):
    work_item_id: Identifier
    definition_revision: Version
    result: OutcomeResultInput


@with_config(STRICT)
class OutcomeAcceptanceInput(TypedDict):
    definition_revision: Version
    expected_acceptance_id: Identifier | None
    outcome_assessment_id: NotRequired[Identifier]
    work_result_id: NotRequired[Identifier]
    reason: NotRequired[Text]


@with_config(STRICT)
class OutcomeWorkQueryInput(WorkItemQueryInput, total=False):
    definition_revision: Version
    evidence_kind: EvidenceKindInput
    evidence_state: EvidenceStateInput
    evidence_recorded_by: Identifier
    evidence_observed_from: Timestamp
    evidence_observed_to: Timestamp
    criterion_required: bool
    criterion_result: CriterionResultInput
    verification_status: VerificationStatusInput
    acceptance_state: AcceptanceStateInput
    stale: bool
    missing_criteria: bool
    missing_evidence: bool
    missing_outcome_assessment: bool
    has_acceptance_exception: bool
    dependency_inconsistent: bool


@with_config(STRICT)
class OutcomeContextQueryInput(Pagination, total=False):
    include_archived: bool
    include_deleted: bool
