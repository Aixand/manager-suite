from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, TypeAdapter, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.access import Capability
from work_manager.application.knowledge.decisions import SupersessionResult
from work_manager.application.knowledge.outputs import export_knowledge_record
from work_manager.application.knowledge.validation import (
    ApplicabilityQueryInput,
    AssessmentInput,
    KnowledgeQueryInput,
    KnowledgeScopeInput,
    RiskStatusInput,
)
from work_manager.application.outputs import export_relationship
from work_manager.application.service import WorkManager
from work_manager.application.validation import (
    CallerContext,
    Identifier,
    Text,
    Timestamp,
    Version,
)
from work_manager.interfaces.discovery import HISTORY, READ
from work_manager.interfaces.requests import VersionInput

DecisionAction = Literal["accept", "reject", "reopen"]
_TRUSTED_DECISION_ACTIONS = {
    "accept": WorkManager.accept_decision,
    "reject": WorkManager.reject_decision,
    "reopen": WorkManager.reopen_decision_proposal,
}
_SUPERSESSION = TypeAdapter(schema.DecisionSupersessionResult)


class ChangeKnowledgeScope(VersionInput):
    scope: KnowledgeScopeInput


class DecisionTransition(VersionInput):
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class DecisionSupersession(DecisionTransition):
    replacement_decision_id: Identifier
    expected_replacement_version: Version


def knowledge_access(query: KnowledgeQueryInput) -> frozenset[Capability]:
    if (
        query.get("archive_state", "active") != "active"
        or query.get("deletion_state", "active") != "active"
    ):
        return HISTORY
    return READ


def applicability_access(query: ApplicabilityQueryInput) -> frozenset[Capability]:
    if (
        query.get("include_historical")
        or query.get("include_archived_work")
        or query.get("include_deleted_work")
    ):
        return HISTORY
    return knowledge_access(query)


def transition_decision(
    manager: WorkManager,
    context: CallerContext,
    workspace: UUID,
    decision: UUID,
    action: DecisionAction,
    version: int,
    reason: str | None,
) -> schema.KnowledgeRecord:
    command = _TRUSTED_DECISION_ACTIONS[action]
    return export_knowledge_record(
        command(
            manager,
            workspace,
            decision,
            version,
            context,
            reason=reason,
        )
    )


def export_decision_supersession(
    result: SupersessionResult,
) -> schema.DecisionSupersessionResult:
    return _SUPERSESSION.validate_python(
        {
            "previous_decision": export_knowledge_record(result.previous_decision),
            "replacement_decision": export_knowledge_record(
                result.replacement_decision
            ),
            "relationship": export_relationship(result.relationship),
        }
    )


@with_config(ConfigDict(extra="forbid", strict=True))
class DecisionRevisionPage(TypedDict):
    items: list[schema.DecisionRevision]
    total: int
    limit: int
    offset: int
    has_more: bool


class AssessAssumption(VersionInput):
    assessment: AssessmentInput
    reason: Annotated[Text, Field(max_length=4000)] | None = None


class ChangeRiskStatus(VersionInput):
    status: RiskStatusInput
    reason: Annotated[Text, Field(max_length=4000)] | None = None


@with_config(ConfigDict(extra="forbid", strict=True))
class AssumptionsForReview(TypedDict, total=False):
    query: KnowledgeQueryInput
    as_of: Timestamp
