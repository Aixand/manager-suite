from datetime import datetime
from uuid import UUID

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.ports import OutcomeStore
from work_manager.core.outcomes import (
    BaselineCriterion,
    WorkDefinition,
    WorkDefinitionBaseline,
)
from work_manager.core.work import WorkItem


def capture_baseline(
    repo: OutcomeStore,
    item: WorkItem,
    actor: UUID,
    at: datetime,
) -> WorkDefinitionBaseline:
    existing = repo.get_baseline(item.workspace_id, item.id, item.definition_revision)
    if existing is not None:
        return existing
    criteria = sorted(
        repo.active_criteria(item.workspace_id, item.id), key=lambda value: value.id
    )
    baseline = WorkDefinitionBaseline(
        item.workspace_id,
        item.id,
        item.definition_revision,
        WorkDefinition.from_item(item),
        tuple(
            BaselineCriterion(
                criterion.id,
                criterion.criterion_revision,
                criterion.title,
                criterion.description,
                criterion.required,
            )
            for criterion in criteria
        ),
        at,
        actor,
    )
    repo.add_baseline(baseline)
    return baseline


def require_baseline(
    repo: OutcomeStore,
    item: WorkItem,
    revision: int,
) -> WorkDefinitionBaseline:
    baseline = repo.get_baseline(item.workspace_id, item.id, revision)
    if baseline is None:
        raise WorkManagerError(
            ErrorCode.BASELINE_NOT_FOUND,
            "The requested definition baseline is unavailable",
            {"work_item_id": str(item.id), "definition_revision": revision},
        )
    return baseline


def baseline_criterion(
    baseline: WorkDefinitionBaseline, identifier: UUID
) -> BaselineCriterion:
    for criterion in baseline.criteria:
        if criterion.criterion_id == identifier:
            return criterion
    raise WorkManagerError(
        ErrorCode.CRITERION_NOT_IN_BASELINE,
        "Criterion was not part of this definition baseline",
        {
            "criterion_id": str(identifier),
            "definition_revision": baseline.definition_revision,
        },
    )


def check_definition(item: WorkItem, expected_revision: int) -> None:
    if item.definition_revision != expected_revision:
        raise WorkManagerError(
            ErrorCode.DEFINITION_REVISION_MISMATCH,
            "The work definition changed",
            {"expected": expected_revision, "actual": item.definition_revision},
        )
