from uuid import UUID

from pydantic import TypeAdapter

from work_manager import schema
from work_manager.application.assignments.validation import (
    ActorPatch,
    AssignmentPatch,
    CreateActor,
    CreateAssignment,
)
from work_manager.application.planning.validation import (
    CalendarCommand,
    CreateMilestone,
    PlanningPatch,
)
from work_manager.application.validation import WorkItemQueryInput
from work_manager.interfaces.accountability import (
    ActorWorkDetailsQuery,
    ReassignAssignment,
    SetOwner,
    WorkIssuesQuery,
    WorkloadQuery,
)
from work_manager.interfaces.client_transport import (
    Transport,
    request_document,
    resource_path,
    workspace_path,
)
from work_manager.interfaces.planning import (
    AddEffortInput,
    PlanningContextInput,
    PlanningSummaryInput,
    ReportProgressInput,
)
from work_manager.interfaces.requests import OffsetPage, PatchInput

_ACTOR = TypeAdapter(schema.Actor)
_ACTORS = TypeAdapter(OffsetPage[schema.Actor])
_ASSIGNMENT = TypeAdapter(schema.Assignment)
_ASSIGNMENTS = TypeAdapter(schema.AssignmentPage)
_OWNER = TypeAdapter(schema.Assignment | None)
_WORKLOAD = TypeAdapter(schema.WorkloadSummary)
_ACTOR_WORKLOAD = TypeAdapter(schema.ActorWorkload)
_WORKLOAD_QUERY = TypeAdapter(WorkloadQuery)
_ACTOR_WORK_DETAILS = TypeAdapter(OffsetPage[schema.ActorWorkMatch])
_ACTOR_WORK_DETAILS_QUERY = TypeAdapter(ActorWorkDetailsQuery)
_ISSUES = TypeAdapter(schema.AccountabilityIssuePage)
_ISSUES_QUERY = TypeAdapter(WorkIssuesQuery)
_WORK_PAGE = TypeAdapter(schema.WorkItemPage)
_WORK_QUERY = TypeAdapter(WorkItemQueryInput)
_REASSIGNMENT = TypeAdapter(schema.ReassignmentResult)
_CREATE_ACTOR = TypeAdapter(CreateActor)
_CREATE_ASSIGNMENT = TypeAdapter(CreateAssignment)
_SET_OWNER = TypeAdapter(SetOwner)
_WORK = TypeAdapter(schema.WorkItem)
_CREATE_MILESTONE = TypeAdapter(CreateMilestone)
_PLANNING_CONTEXT = TypeAdapter(schema.PlanningContext)
_PLAN_CONTEXT_INPUT = TypeAdapter(PlanningContextInput)
_SUMMARY = TypeAdapter(schema.PlanningSummary)
_SUMMARY_INPUT = TypeAdapter(PlanningSummaryInput)
_CALENDAR = TypeAdapter(schema.CalendarPage)
_CALENDAR_INPUT = TypeAdapter(CalendarCommand)


class Accountability:
    """Actor identity and work responsibility operations."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def create_actor(
        self,
        workspace_id: UUID,
        command: CreateActor,
        *,
        idempotency_key: str | None = None,
    ) -> schema.Actor:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/actors",
            _ACTOR,
            document=request_document(_CREATE_ACTOR, command),
            idempotency_key=idempotency_key,
        )

    def get_actor(self, workspace_id: UUID, actor_id: UUID) -> schema.Actor:
        return self._transport.send(
            "GET", resource_path(workspace_id, "actors", actor_id), _ACTOR
        )

    def actor_work(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: WorkItemQueryInput | None = None,
    ) -> schema.WorkItemPage:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "actors", actor_id) + "/work/query",
            _WORK_PAGE,
            document=request_document(_WORK_QUERY, query or {}),
        )

    def actor_work_details(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        query: ActorWorkDetailsQuery | None = None,
    ) -> OffsetPage[schema.ActorWorkMatch]:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "actors", actor_id) + "/work/details",
            _ACTOR_WORK_DETAILS,
            document=request_document(_ACTOR_WORK_DETAILS_QUERY, query or {}),
        )

    def actor_workload(
        self, workspace_id: UUID, actor_id: UUID, query: WorkloadQuery | None = None
    ) -> schema.ActorWorkload:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "actors", actor_id) + "/workload",
            _ACTOR_WORKLOAD,
            document=request_document(_WORKLOAD_QUERY, query or {}),
        )

    def workspace_workload(
        self, workspace_id: UUID, query: WorkloadQuery | None = None
    ) -> schema.WorkloadSummary:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/accountability/workload",
            _WORKLOAD,
            document=request_document(_WORKLOAD_QUERY, query or {}),
        )

    def project_workload(
        self, workspace_id: UUID, work_item_id: UUID, query: WorkloadQuery | None = None
    ) -> schema.WorkloadSummary:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/accountability/workload",
            _WORKLOAD,
            document=request_document(_WORKLOAD_QUERY, query or {}),
        )

    def collection_workload(
        self,
        workspace_id: UUID,
        collection_id: UUID,
        query: WorkloadQuery | None = None,
    ) -> schema.WorkloadSummary:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "collections", collection_id)
            + "/accountability/workload",
            _WORKLOAD,
            document=request_document(_WORKLOAD_QUERY, query or {}),
        )

    def issues(
        self, workspace_id: UUID, query: WorkIssuesQuery | None = None
    ) -> schema.AccountabilityIssuePage:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/accountability/issues/query",
            _ISSUES,
            document=request_document(_ISSUES_QUERY, query or {}),
        )

    def unassigned_work(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> schema.WorkItemPage:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/accountability/unassigned/query",
            _WORK_PAGE,
            document=request_document(_WORK_QUERY, query or {}),
        )

    def unowned_work(
        self, workspace_id: UUID, query: WorkItemQueryInput | None = None
    ) -> schema.WorkItemPage:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/accountability/unowned/query",
            _WORK_PAGE,
            document=request_document(_WORK_QUERY, query or {}),
        )

    def list_actors(
        self,
        workspace_id: UUID,
        *,
        include_inactive: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> OffsetPage[schema.Actor]:
        params: dict[str, bool | int | str] = {
            "offset": offset,
            "include_inactive": include_inactive,
        }
        if limit is not None:
            params["limit"] = limit
        return self._transport.send(
            "GET", workspace_path(workspace_id) + "/actors", _ACTORS, params=params
        )

    def update_actor(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        patch: ActorPatch,
        expected_version: int,
    ) -> schema.Actor:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "actors", actor_id),
            _ACTOR,
            document=PatchInput[ActorPatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
        )

    def create_assignment(
        self,
        workspace_id: UUID,
        command: CreateAssignment,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.Assignment:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/assignments",
            _ASSIGNMENT,
            document=request_document(_CREATE_ASSIGNMENT, command),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def get_assignment(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        *,
        historical: bool = False,
    ) -> schema.Assignment:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "assignments", assignment_id),
            _ASSIGNMENT,
            params={"historical": historical},
        )

    def list_assignments(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> schema.AssignmentPage:
        params = {"offset": offset}
        if limit is not None:
            params["limit"] = limit
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id) + "/assignments",
            _ASSIGNMENTS,
            params=params,
        )

    def update_assignment(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        patch: AssignmentPatch,
        expected_version: int,
    ) -> schema.Assignment:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "assignments", assignment_id),
            _ASSIGNMENT,
            document=PatchInput[AssignmentPatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
        )

    def end_assignment(
        self, workspace_id: UUID, assignment_id: UUID, expected_version: int
    ) -> schema.Assignment:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "assignments", assignment_id) + "/actions/end",
            _ASSIGNMENT,
            expected_version=expected_version,
        )

    def reassign(
        self,
        workspace_id: UUID,
        assignment_id: UUID,
        command: ReassignAssignment,
    ) -> schema.ReassignmentResult:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "assignments", assignment_id)
            + "/actions/reassign",
            _REASSIGNMENT,
            document=command.model_dump(mode="json", exclude_unset=True),
        )

    def get_owner(
        self, workspace_id: UUID, work_item_id: UUID
    ) -> schema.Assignment | None:
        return self._transport.send(
            "GET",
            resource_path(workspace_id, "work-items", work_item_id) + "/owner",
            _OWNER,
        )

    def set_owner(
        self, workspace_id: UUID, work_item_id: UUID, command: SetOwner
    ) -> schema.Assignment:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/owner/actions/set",
            _ASSIGNMENT,
            document=request_document(_SET_OWNER, command),
        )


class Planning:
    """Versioned planning, effort, and progress commands."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def update(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        patch: PlanningPatch,
        expected_version: int,
        *,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "PATCH",
            resource_path(workspace_id, "work-items", work_item_id) + "/planning",
            _WORK,
            document=PatchInput[PlanningPatch](patch=patch).model_dump(
                mode="json", exclude_unset=True
            ),
            expected_version=expected_version,
            correlation_id=correlation_id,
        )

    def add_actual_effort(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: AddEffortInput,
        *,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/effort/actions/add",
            _WORK,
            document=command.model_dump(mode="json", exclude_unset=True),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def report_progress(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: ReportProgressInput,
        *,
        correlation_id: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/progress/actions/report",
            _WORK,
            document=command.model_dump(mode="json", exclude_unset=True),
            correlation_id=correlation_id,
        )

    def create_milestone(
        self,
        workspace_id: UUID,
        command: CreateMilestone,
        *,
        idempotency_key: str | None = None,
    ) -> schema.WorkItem:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/milestones",
            _WORK,
            document=request_document(_CREATE_MILESTONE, command),
            idempotency_key=idempotency_key,
        )

    def context(
        self,
        workspace_id: UUID,
        work_item_id: UUID,
        command: PlanningContextInput | None = None,
    ) -> schema.PlanningContext:
        return self._transport.send(
            "POST",
            resource_path(workspace_id, "work-items", work_item_id)
            + "/planning/context",
            _PLANNING_CONTEXT,
            document=request_document(
                _PLAN_CONTEXT_INPUT, {} if command is None else command
            ),
        )

    def summary(
        self, workspace_id: UUID, command: PlanningSummaryInput | None = None
    ) -> schema.PlanningSummary:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/planning/summary",
            _SUMMARY,
            document=request_document(
                _SUMMARY_INPUT, {} if command is None else command
            ),
        )

    def calendar(
        self, workspace_id: UUID, command: CalendarCommand | None = None
    ) -> schema.CalendarPage:
        return self._transport.send(
            "POST",
            workspace_path(workspace_id) + "/planning/calendar",
            _CALENDAR,
            document=request_document(
                _CALENDAR_INPUT, {} if command is None else command
            ),
        )
