from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from work_manager.core.shared import (
    ActivityEvent,
    JsonObject,
    JsonValue,
    ResourceKind,
    ResourceRef,
    RevisionTransition,
)

SNAPSHOT_SCHEMA_VERSION = 1


class RevisionKind(StrEnum):
    RESOURCE_STATE = "resource_state"
    WORK_DEFINITION = "work_definition"
    KNOWLEDGE_CONTENT = "knowledge_content"
    DOMAIN_BASELINE = "domain_baseline"


class ChangeOperation(StrEnum):
    ADD = "add"
    REMOVE = "remove"
    REPLACE = "replace"


class ChangeClass(StrEnum):
    CONTENT = "content"
    DEFINITION = "definition"
    PRESENTATION = "presentation"
    ADMINISTRATIVE = "administrative"
    SYSTEM = "system"


@dataclass(frozen=True, slots=True, kw_only=True)
class FieldChange:
    path: str
    operation: ChangeOperation
    classification: ChangeClass
    previous_value: JsonValue = None
    new_value: JsonValue = None


@dataclass(frozen=True, slots=True)
class Revision:
    id: UUID
    workspace_id: UUID
    target: ResourceRef
    revision_kind: RevisionKind
    revision_number: int
    resource_version: int | None
    definition_revision: int | None
    content_revision: int | None
    snapshot_schema_version: int
    snapshot: JsonObject
    recorded_at: datetime
    recorded_by: UUID | None
    reason: str | None = None
    correlation_id: str | None = None
    operation_id: UUID | None = None
    restored_from_revision_id: UUID | None = None
    backfilled: bool = False
    changes: tuple[FieldChange, ...] = ()


@dataclass(frozen=True, slots=True)
class Snapshot:
    workspace_id: UUID
    target: ResourceRef
    version: int
    document: JsonObject
    definition_revision: int | None = None
    content_revision: int | None = None


@dataclass(frozen=True, slots=True)
class HistoryCoverage:
    target: ResourceRef
    created_at: datetime | None
    earliest_available_version: int | None
    latest_available_version: int | None
    earliest_recorded_at: datetime | None
    latest_recorded_at: datetime | None
    complete: bool


@dataclass(frozen=True, slots=True)
class HistoricalResourceState:
    revision: Revision
    coverage: HistoryCoverage


@dataclass(frozen=True, slots=True)
class RevisionComparison:
    target: ResourceRef
    from_revision: Revision
    to_revision: Revision
    changes: tuple[FieldChange, ...]
    material_definition_changed: bool
    material_content_changed: bool

    @property
    def changed_field_count(self) -> int:
        return len(self.changes)


class HistoryIssueCode(StrEnum):
    MISSING_INITIAL_HISTORY = "missing_initial_history"
    MISSING_CURRENT_SNAPSHOT = "missing_current_snapshot"
    INVALID_REVISION_SEQUENCE = "invalid_revision_sequence"
    INVALID_SNAPSHOT = "invalid_snapshot"
    UNSUPPORTED_SNAPSHOT_SCHEMA = "unsupported_snapshot_schema"
    MISSING_SNAPSHOT_SOURCE = "missing_snapshot_source"
    TARGET_MISMATCH = "target_mismatch"
    CURRENT_STATE_MISMATCH = "current_state_mismatch"
    INVALID_OPERATION = "invalid_operation"
    INVALID_RESTORATION_SOURCE = "invalid_restoration_source"
    MISSING_EVALUATION_BASELINE = "missing_evaluation_baseline"


@dataclass(frozen=True, slots=True)
class HistoryIssue:
    code: HistoryIssueCode
    target: ResourceRef | None = None
    revision_id: UUID | None = None
    diagnostic: bool = False


@dataclass(frozen=True, slots=True)
class HistoryIntegrity:
    checked_revisions: int
    checked_activities: int
    issue_count: int
    incomplete_resource_count: int
    issues: tuple[HistoryIssue, ...]
    truncated: bool

    @property
    def valid(self) -> bool:
        return self.issue_count == 0


@dataclass(frozen=True, slots=True)
class HistorySummary:
    resource_count: int
    revision_count: int
    resource_state_count: int
    activity_event_count: int
    definition_change_count: int
    knowledge_change_count: int
    restoration_count: int
    correction_count: int
    earliest_available_timestamp: datetime | None
    latest_available_timestamp: datetime | None
    incomplete_history_resource_count: int
    truncated: bool


_SYSTEM = frozenset(
    {
        "version",
        "definition_revision",
        "content_revision",
        "criterion_revision",
        "created_at",
        "updated_at",
        "created_by",
        "id",
        "workspace_id",
    }
)
_ADMINISTRATIVE = frozenset(
    {"metadata", "archived_at", "deleted_at", "active", "external_identities"}
)


def _pointer(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _within(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def path_matches(path: str, include: tuple[str, ...], exclude: tuple[str, ...]) -> bool:
    return (not include or any(_within(path, value) for value in include)) and not any(
        _within(path, value) for value in exclude
    )


def _same_json(left: JsonValue, right: JsonValue) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same_json(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _same_json(value, right[key]) for key, value in left.items()
        )
    return left == right


def diff_documents(
    before: JsonObject,
    after: JsonObject,
    *,
    definition_fields: frozenset[str] = frozenset(),
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    include_system: bool = False,
) -> tuple[FieldChange, ...]:
    changes: list[FieldChange] = []

    def walk(left: JsonObject, right: JsonObject, base: str = "") -> None:
        for key in sorted(left.keys() | right.keys()):
            path = base + "/" + _pointer(key)
            root = base.split("/")[1] if base else key
            classification = (
                ChangeClass.SYSTEM
                if root in _SYSTEM
                else ChangeClass.DEFINITION
                if root in definition_fields
                else ChangeClass.ADMINISTRATIVE
                if root in _ADMINISTRATIVE
                else ChangeClass.PRESENTATION
                if root == "position"
                else ChangeClass.CONTENT
            )
            if classification is ChangeClass.SYSTEM and not include_system:
                continue
            if any(_within(path, item) for item in exclude):
                continue
            previous, new = left.get(key), right.get(key)
            if isinstance(previous, dict) and isinstance(new, dict):
                walk(previous, new, path)
                continue
            if key not in left and isinstance(new, dict) and new:
                walk({}, new, path)
                continue
            if key not in right and isinstance(previous, dict) and previous:
                walk(previous, {}, path)
                continue
            if not path_matches(path, include, exclude):
                continue
            if key not in left:
                operation = ChangeOperation.ADD
            elif key not in right:
                operation = ChangeOperation.REMOVE
            elif _same_json(previous, new):
                continue
            else:
                operation = ChangeOperation.REPLACE
            changes.append(
                FieldChange(
                    path=path,
                    operation=operation,
                    classification=classification,
                    previous_value=previous,
                    new_value=new,
                )
            )

    walk(before, after)
    return tuple(changes)


def field_change_document(value: FieldChange) -> JsonObject:
    result: JsonObject = {
        "path": value.path,
        "operation": value.operation.value,
        "classification": value.classification.value,
    }
    if value.operation is not ChangeOperation.ADD:
        result["previous_value"] = value.previous_value
    if value.operation is not ChangeOperation.REMOVE:
        result["new_value"] = value.new_value
    return result


def read_field_changes(value: JsonValue) -> tuple[FieldChange, ...]:
    if not isinstance(value, list):
        raise ValueError("A change set must be a list")
    changes: list[FieldChange] = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ValueError("A field change must contain a path")
        operation = ChangeOperation(str(item["operation"]))
        if ("previous_value" in item) != (operation is not ChangeOperation.ADD) or (
            "new_value" in item
        ) != (operation is not ChangeOperation.REMOVE):
            raise ValueError("A field change has invalid before and after values")
        changes.append(
            FieldChange(
                path=str(item["path"]),
                operation=operation,
                classification=ChangeClass(str(item["classification"])),
                previous_value=item.get("previous_value"),
                new_value=item.get("new_value"),
            )
        )
    return tuple(changes)


def transition_document(value: RevisionTransition) -> JsonObject:
    return {
        "target": {"kind": value.target.kind.value, "id": str(value.target.id)},
        "before": value.before,
        "after": value.after,
        "definition_before": value.definition_before,
        "definition_after": value.definition_after,
        "content_before": value.content_before,
        "content_after": value.content_after,
    }


def activity_history_document(event: ActivityEvent) -> JsonObject:
    return {
        "field_changes": [
            field_change_document(value) for value in event.field_changes
        ],
        "revisions": [transition_document(value) for value in event.revisions],
    }


def read_transitions(value: JsonValue) -> tuple[RevisionTransition, ...]:
    if not isinstance(value, list):
        raise ValueError("Revision transitions must be a list")
    transitions: list[RevisionTransition] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("A revision transition must be an object")
        target, after = item.get("target"), item.get("after")
        if not isinstance(target, dict) or not isinstance(after, int):
            raise ValueError("A revision transition requires a target and version")
        numbers = {
            field: entry if isinstance(entry, int) else None
            for field, entry in item.items()
        }
        transitions.append(
            RevisionTransition(
                target=ResourceRef(
                    ResourceKind(str(target["kind"])), UUID(str(target["id"]))
                ),
                before=numbers.get("before"),
                after=after,
                definition_before=numbers.get("definition_before"),
                definition_after=numbers.get("definition_after"),
                content_before=numbers.get("content_before"),
                content_after=numbers.get("content_after"),
            )
        )
    return tuple(transitions)
