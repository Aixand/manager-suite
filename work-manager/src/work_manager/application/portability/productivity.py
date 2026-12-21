from collections.abc import Iterator

from pydantic import TypeAdapter

from work_manager.application.bulk.operations import StoredBulkOperation
from work_manager.application.common import canonical
from work_manager.application.discovery.saved_views import ViewPresentation
from work_manager.application.discovery.validation import parse_query
from work_manager.application.errors import WorkManagerError
from work_manager.application.portability.references import CatalogEntry, Key
from work_manager.application.recurrences.models import EPOCHS, recurrence_rule
from work_manager.application.recurrences.operations import OccurrenceReceipt
from work_manager.application.templates.models import SPECIFICATION
from work_manager.application.templates.operations import StoredInstantiation
from work_manager.application.templates.rules import definition_from_spec
from work_manager.core.history_links import typed_ref
from work_manager.core.shared import ResourceKind

_INSTANTIATION = TypeAdapter(StoredInstantiation)
_OCCURRENCE = TypeAdapter(OccurrenceReceipt)
_BULK = TypeAdapter(StoredBulkOperation)
_PRESENTATION = TypeAdapter(ViewPresentation)


def productivity_errors(
    catalog: dict[Key, CatalogEntry],
) -> Iterator[tuple[CatalogEntry, str]]:
    pins: set[tuple[str, int]] = set()
    for entry in catalog.values():
        if (
            entry.key[0] == "revisions"
            and entry.record.get("revision_kind") == "domain_baseline"
        ):
            target = typed_ref(entry.record.get("target"))
            revision = entry.record.get("revision_number")
            if (
                target is not None
                and target.kind is ResourceKind.WORK_TEMPLATE
                and type(revision) is int
            ):
                pins.add((str(target.id), revision))
    for entry in catalog.values():
        if entry.key[0] != "productivity_records":
            continue
        row = entry.record
        payload = row.get("payload")
        if not isinstance(payload, dict):
            yield entry, "Productivity resource payload is invalid"
            continue
        try:
            match row.get("kind"):
                case "work_template":
                    definition_from_spec(
                        SPECIFICATION.validate_python(payload.get("specification"))
                    )
                    if row.get("key") is None or row.get("content_revision") is None:
                        raise ValueError("Template identity is incomplete")
                case "saved_view":
                    parse_query(payload.get("filter"))
                    if (presentation := payload.get("presentation")) is not None:
                        _PRESENTATION.validate_python(presentation)
                case "work_instantiation":
                    _INSTANTIATION.validate_python(payload)
                case "bulk_operation":
                    _BULK.validate_json(canonical(payload))
                case "recurrence_occurrence":
                    receipt = _OCCURRENCE.validate_python(payload)
                    if (
                        str(receipt["template_id"]),
                        receipt["template_content_revision"],
                    ) not in pins:
                        raise ValueError("Occurrence template revision is missing")
                case "recurrence":
                    epochs = EPOCHS.validate_python(payload.get("epochs"))
                    effective = [epoch["effective_at"] for epoch in epochs]
                    if not epochs or effective != sorted(set(effective)):
                        raise ValueError("Recurrence schedule boundaries are invalid")
                    for epoch in epochs:
                        recurrence_rule(epoch["schedule"])
                        if (
                            str(epoch["template_id"]),
                            epoch["template_content_revision"],
                        ) not in pins:
                            raise ValueError("Recurrence template revision is missing")
                case _:
                    raise ValueError("Unsupported productivity resource family")
        except (ValueError, WorkManagerError):
            yield (
                entry,
                "Productivity definition, receipt, or immutable reference is invalid",
            )
