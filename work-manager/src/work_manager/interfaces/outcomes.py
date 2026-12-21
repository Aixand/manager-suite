from typing import Annotated, Generic, Literal, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, with_config
from typing_extensions import TypedDict

from work_manager import schema
from work_manager.application.outcomes.outputs import export_outcome_acceptance
from work_manager.application.outcomes.validation import (
    CreateCriterion,
    CriterionPatch,
    EvidenceReassociation,
    OutcomeAcceptanceInput,
)
from work_manager.application.service import WorkManager
from work_manager.application.validation import CallerContext, Identifier, Text, Version
from work_manager.interfaces.requests import VersionInput

OutcomeAction = Literal["accept", "accept-with-exception", "reject"]
OutcomeWorkView = Literal[
    "verified",
    "unverified",
    "stale-verification",
    "stale-acceptance",
    "rejected",
    "requires-reassessment",
    "requires-verification",
    "requires-acceptance",
    "completed-unverified",
]
OutcomeSummaryScope = Literal["children", "descendants", "project"]
_OUTCOME_ACTIONS = {
    "accept": WorkManager.accept_work_outcome,
    "accept-with-exception": WorkManager.accept_work_outcome_with_exception,
    "reject": WorkManager.reject_work_outcome,
}


class CriterionCommand(VersionInput):
    expected_definition_revision: Version


class AddCriterion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_definition_revision: Version
    criterion: CreateCriterion


class CaptureBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_definition_revision: Version


class ChangeExpectedOutcome(VersionInput):
    expected_outcome: Text | None


class ChangeCriterion(CriterionCommand):
    patch: CriterionPatch


class ReorderCriterion(CriterionCommand):
    before_id: Identifier | None = None
    after_id: Identifier | None = None


class ReassociateEvidence(VersionInput):
    association: EvidenceReassociation


class WithdrawOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_acceptance_id: Identifier
    reason: Annotated[Text, Field(max_length=4000)] | None = None


def decide_outcome(
    manager: WorkManager,
    context: CallerContext,
    workspace: UUID,
    work: UUID,
    action: OutcomeAction,
    command: OutcomeAcceptanceInput,
) -> schema.OutcomeAcceptance:
    decide = _OUTCOME_ACTIONS[action]
    return export_outcome_acceptance(decide(manager, workspace, work, command, context))


_T = TypeVar("_T")


@with_config(ConfigDict(extra="forbid", strict=True))
class OutcomePage(TypedDict, Generic[_T]):
    items: list[_T]
    total: int
    limit: int
    offset: int
    has_more: bool
