from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from work_manager.application.queries import Page
from work_manager.core.accountability import (
    AccountabilityIssue,
    AccountableWork,
    AncestorResponsibility,
    Assignment,
    ExternalIdentity,
)
from work_manager.core.shared import ActivityEvent, Actor
from work_manager.core.work import WorkItem
from work_manager.core.workload import ActorWorkload, WorkloadTotals


class WorkloadScope(StrEnum):
    WORKSPACE = "workspace"
    PROJECT = "project"
    COLLECTION = "collection"


@dataclass(frozen=True, slots=True)
class WorkloadSummary:
    scope: WorkloadScope
    scope_id: UUID
    as_of: datetime
    due_soon_until: datetime
    totals: WorkloadTotals
    actors: Page[ActorWorkload]


@dataclass(frozen=True, slots=True)
class ActorWorkMatch:
    work_item: WorkItem
    matching_assignments: Page[Assignment]


class _PageWindow(Protocol):
    @property
    def has_more(self) -> bool: ...

    @property
    def offset(self) -> int: ...


def _truncated(*pages: _PageWindow) -> bool:
    return any(page.has_more or page.offset for page in pages)


@dataclass(frozen=True, slots=True)
class ActorRetirementImpact:
    actor: Actor
    outstanding_owned_work: Page[WorkItem]
    outstanding_assigned_work: Page[WorkItem]
    other_active_responsibilities: Page[Assignment]
    required_default_references: tuple[str, ...]
    affected_projects: Page[UUID]
    affected_collections: Page[UUID]

    @property
    def truncated(self) -> bool:
        return _truncated(
            self.outstanding_owned_work,
            self.outstanding_assigned_work,
            self.other_active_responsibilities,
            self.affected_projects,
            self.affected_collections,
        )


@dataclass(frozen=True, slots=True)
class ActorContext:
    actor: Actor
    external_identities: Page[ExternalIdentity]
    active_assignments: Page[Assignment]
    workload: ActorWorkload
    recent_activity: Page[ActivityEvent]
    accountability_issues: Page[AccountabilityIssue]

    @property
    def truncated(self) -> bool:
        return _truncated(
            self.external_identities,
            self.active_assignments,
            self.recent_activity,
            self.accountability_issues,
        )


@dataclass(frozen=True, slots=True)
class WorkAccountabilityContext:
    accountability: AccountableWork
    assignments: Page[Assignment]
    ancestor_responsibilities: Page[AncestorResponsibility]
    accountability_issues: Page[AccountabilityIssue]
    ancestor_depth_truncated: bool

    @property
    def work_item(self) -> WorkItem:
        return self.accountability.work_item

    @property
    def truncated(self) -> bool:
        return (
            self.accountability.truncated
            or self.ancestor_depth_truncated
            or _truncated(
                self.assignments,
                self.ancestor_responsibilities,
                self.accountability_issues,
            )
        )


@dataclass(frozen=True, slots=True)
class AssignmentContext:
    assignment: Assignment
    work_item: WorkItem
    actor: Actor
    created_by: Actor
    ended_by: Actor | None
    delegated_from: Assignment | None
    recent_activity: Page[ActivityEvent]

    @property
    def truncated(self) -> bool:
        return _truncated(self.recent_activity)
