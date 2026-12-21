from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime

from work_manager.application.portability.references import (
    CatalogEntry,
    Key,
    references_for,
)
from work_manager.core.history_links import typed_ref
from work_manager.core.shared import ResourceRef

_TIMESTAMPS = frozenset(
    {
        "created_at",
        "updated_at",
        "recorded_at",
        "reported_at",
        "observed_at",
        "scheduled_for",
        "captured_at",
        "associated_at",
        "assessed_at",
        "decided_at",
        "archived_at",
        "deleted_at",
        "ended_at",
        "detached_at",
        "removed_at",
        "accepted_at",
        "rejected_at",
        "started_at",
        "completed_at",
        "cancelled_at",
        "status_changed_at",
        "resolved_at",
        "state_changed_at",
        "planned_start_at",
        "planned_end_at",
        "due_at",
        "deferred_at",
        "review_at",
        "start_at",
        "end_at",
    }
)


def chronology_errors(entry: CatalogEntry) -> Iterator[str]:
    documents = [entry.record]
    for key in ("planning", "deferral", "progress", "details"):
        if isinstance(value := entry.record.get(key), dict):
            documents.append(value)
    for document in documents:
        for key in sorted(_TIMESTAMPS & document.keys()):
            value = document[key]
            if value is None:
                continue
            try:
                if (
                    not isinstance(value, str)
                    or datetime.fromisoformat(value).utcoffset() is None
                ):
                    raise ValueError("Timezone required")
            except (ValueError, OverflowError):
                yield f"Invalid timezone-aware timestamp at {key}"


def immutable_errors(
    catalog: dict[Key, CatalogEntry],
) -> Iterator[tuple[CatalogEntry, str]]:
    for (family, _), entry in catalog.items():
        row = entry.record
        if family not in {
            "criterion_assessments",
            "outcome_assessments",
            "evidence_associations",
            "outcome_acceptances",
        }:
            continue
        parent = catalog.get(
            (
                "work_definition_baselines",
                f"{row['work_item_id']}:{row['definition_revision']}",
            )
        )
        if parent is None:
            continue
        for reference in references_for(entry):
            destination = catalog.get(reference.key)
            if (
                destination is None
                or reference.key[0]
                not in {
                    "evidence_associations",
                    "outcome_assessments",
                    "criterion_assessments",
                    "work_results",
                }
                or reference.property == "previous_assessment_id"
            ):
                continue
            if (
                destination.record.get("work_item_id"),
                destination.record.get("definition_revision"),
            ) != (row["work_item_id"], row["definition_revision"]):
                yield entry, f"{reference.property} crosses work definition baselines"
        evidence, associations = (
            row.get("evidence_ids"),
            row.get("evidence_association_ids"),
        )
        if isinstance(evidence, list) and isinstance(associations, list):
            if len(evidence) != len(associations) or any(
                (link := catalog.get(("evidence_associations", str(reference))))
                is not None
                and link.record.get("evidence_id") != identifier
                for identifier, reference in zip(evidence, associations, strict=False)
            ):
                yield (
                    entry,
                    "Assessment evidence disagrees with its immutable associations",
                )
        if family == "criterion_assessments" and isinstance(
            criteria := parent.record.get("criteria"), list
        ):
            if not any(
                isinstance(criterion, dict)
                and criterion.get("criterion_id") == row.get("criterion_id")
                and criterion.get("criterion_revision") == row.get("criterion_revision")
                for criterion in criteria
            ):
                yield entry, "Assessed criterion revision is absent from the baseline"


def history_errors(
    catalog: dict[Key, CatalogEntry], complete: bool
) -> Iterator[tuple[CatalogEntry, str]]:
    revisions: dict[tuple[ResourceRef, str], list[CatalogEntry]] = defaultdict(list)
    operations: dict[str, list[CatalogEntry]] = defaultdict(list)
    for (family, _), entry in catalog.items():
        row = entry.record
        if (
            family == "revisions"
            and (target := typed_ref(row.get("target"))) is not None
        ):
            revisions[target, str(row["revision_kind"])].append(entry)
            if row["revision_kind"] == "resource_state":
                value = row.get("snapshot")
                if (
                    not isinstance(value, dict)
                    or value.get("id") != str(target.id)
                    or value.get("workspace_id", row["workspace_id"])
                    != row["workspace_id"]
                    or value.get("version") != row.get("resource_version")
                    or row.get("revision_number") != row.get("resource_version")
                ):
                    yield (
                        entry,
                        "Resource-state snapshot disagrees with the recorded revision",
                    )
        if family == "activity_events" and isinstance(
            operation := row.get("operation_id"), str
        ):
            operations[operation].append(entry)
    for rows in revisions.values():
        numbers = [int(str(entry.record["revision_number"])) for entry in rows]
        if len(set(numbers)) != len(numbers):
            yield rows[0], "A historical revision number is duplicated"
    for rows in operations.values():
        raw = [entry.record.get("operation_index") for entry in rows]
        indices = {value for value in raw if type(value) is int and value > 0}
        if (
            len(indices) != len(rows)
            or complete
            and indices != set(range(1, len(rows) + 1))
        ):
            yield rows[0], "Activity operation indices are inconsistent"
