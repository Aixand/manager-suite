from dataclasses import fields
from datetime import date, datetime
from enum import Enum
from uuid import UUID

from work_manager.core.documents import reference_documents, timestamp
from work_manager.core.outcomes import (
    AcceptanceCriterion,
    Assessment,
    Evidence,
    EvidenceAssociation,
    OutcomeAcceptance,
    VerificationSummary,
    WorkDefinitionBaseline,
    WorkResult,
)
from work_manager.core.shared import JsonObject, JsonValue
from work_manager.core.work import ExternalReference


def _encode(value: object) -> JsonValue:
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, ExternalReference):
        return reference_documents((value,))[0]
    if isinstance(value, datetime):
        return timestamp(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    # Typed verification and resource values contain only JSON-compatible leaves.
    from dataclasses import is_dataclass
    from typing import cast

    if isinstance(value, (tuple, list)):
        return [
            _encode(element)
            for element in cast(tuple[object, ...] | list[object], value)
        ]
    if isinstance(value, dict):
        return {
            str(key): _encode(element)
            for key, element in cast(dict[str | UUID, object], value).items()
        }
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _encode(getattr(value, field.name)) for field in fields(value)
        }
    raise TypeError(f"Unsupported outcome document value {type(value).__name__}")


def outcome_document(
    value: AcceptanceCriterion
    | Assessment
    | Evidence
    | EvidenceAssociation
    | OutcomeAcceptance
    | VerificationSummary
    | WorkDefinitionBaseline
    | WorkResult,
) -> JsonObject:
    return {field.name: _encode(getattr(value, field.name)) for field in fields(value)}


def outcome_input_document(value: object) -> JsonObject:
    document = structured_document(value)
    document.pop("workspace_id", None)
    return document


def structured_document(value: object) -> JsonObject:
    document = _encode(value)
    if not isinstance(document, dict):
        raise TypeError("Expected a structured document")
    return document
