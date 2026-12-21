from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from work_manager.application.documentation.resources import DecisionSelection
from work_manager.application.validation import Identifier, Pagination, Version
from work_manager.application.visibility import VisibilityInput
from work_manager.interfaces.requests import HandoverRequest

ProjectReport = Literal["handover", "overview", "status", "change-log"]
ClassifiedReport = Literal["known-issues", "technical-debt"]
OutcomeReport = Literal[
    "verification",
    "traceability",
    "evidence-register",
    "acceptance",
    "outcome",
    "work-trace",
]
ResourceReport = Literal["work", "knowledge", "work-result"]


class ClassifiedProjectReport(HandoverRequest):
    label_id: Identifier


class ResourceReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    identifier: Identifier
    visibility: VisibilityInput = "available"


class WorkDefinitionReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    work_item_id: Identifier
    definition_revision: Version | None = None
    visibility: VisibilityInput = "available"


class ReleaseReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    collection_id: Identifier
    visibility: VisibilityInput = "available"
    limit: int | None = Field(default=None, ge=1, le=100)


class ADRReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    decision_id: Identifier
    include_history: bool = False
    visibility: VisibilityInput = "available"
    limit: int | None = Field(default=None, ge=1, le=100)


class ADRMarkdownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    decision_id: Identifier
    include_archived: bool = True
    related_work_page: Pagination | None = None


class DecisionLog(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    project_id: Identifier | None = None
    selection: DecisionSelection = "accepted"
    limit: int | None = Field(default=None, ge=1, le=100)
