"""Cross-feature reads sharing the caller's transaction and visibility boundary."""

from work_manager.application.context import ServiceContext
from work_manager.application.ports import WorkRepository
from work_manager.application.productivity import BoundStorage


class PinnedReader(ServiceContext):
    """Only the reads used when assembling context and reports."""

    from work_manager.application.history.api import (
        get_historical_resource_context,
        get_work_trace,
    )
    from work_manager.application.organization.api import get_organization_context
    from work_manager.application.outcomes.api import (
        get_work_definition_baseline,
        get_work_outcome_context,
    )
    from work_manager.application.planning.api import get_planning_context
    from work_manager.application.relationships.api import (
        get_coordination_context,
        list_blockers,
        list_dependents,
        list_prerequisites,
    )


def pinned_reader(repo: WorkRepository) -> PinnedReader:
    return PinnedReader(BoundStorage(repo))
