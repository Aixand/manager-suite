"""Measure deterministic Work Manager workloads against disposable SQLite databases."""

import argparse
import hashlib
import json
import math
import os
import platform
import sqlite3
from collections import Counter
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from statistics import median
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter, sleep
from uuid import UUID

from sqlalchemy import Engine, event

from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
from work_manager.application import BulkWorkMutationRequest
from work_manager.application.discovery.validation import QuerySpecInput
from work_manager.core.shared import ResourceKind, ResourceRef
from work_manager.core.work import WorkItem

TIERS = {
    "small": (100, 50, 1000),
    "medium": (10000, 2000, 100000),
    "large": (100000, 20000, 1000000),
}
WORK: QuerySpecInput = {"grammar_version": 1, "family": "work_item"}
TABLES = (
    "work_items",
    "knowledge_records",
    "activity_events",
    "event_outbox",
    "collections",
    "intake_relationships",
    "assignments",
    "labels",
    "acceptance_criteria",
    "evidence",
    "outcome_evaluations",
    "history_revisions",
    "productivity_resources",
)


@dataclass(frozen=True)
class Dataset:
    workspace: UUID
    root: WorkItem
    target: WorkItem
    actor: UUID
    template: UUID


def add_verification(manager: WorkManager, scope: UUID, item: WorkItem) -> WorkItem:
    criterion = manager.create_acceptance_criterion(
        scope, item.id, {"title": "Inspection passed"}, item.version
    )
    current = manager.get_work_item(scope, item.id)
    evidence = manager.register_evidence(
        {
            "work_item_id": current.id,
            "definition_revision": current.definition_revision,
            "kind": "test_result",
            "title": "Inspection report",
            "summary": "Inspection passed",
            "criterion_ids": [criterion.id],
        }
    )
    manager.assess_acceptance_criterion(
        {
            "work_item_id": item.id,
            "definition_revision": current.definition_revision,
            "criterion_id": criterion.id,
            "criterion_revision": criterion.criterion_revision,
            "result": "satisfied",
            "rationale": "Reviewed",
            "evidence_ids": [evidence.id],
            "expected_assessment_id": None,
        }
    )
    return current


def seed(manager: WorkManager, db: sqlite3.Connection, tier: str) -> Dataset:
    work, knowledge, minimum_activity = TIERS[tier]
    scope = manager.initialize_storage().defaults.workspace_id
    project_type = manager.resolve_work_type_by_key(scope, "project")
    root = manager.create_work_item(
        {"title": "Maintenance project", "type_id": project_type.id}
    )
    target = manager.create_child_work_item(
        scope, root.id, {"title": "Maintenance inspection"}
    )
    template = manager.create_work_template(
        scope, {"name": "Maintenance", "definition": {"title": "Maintenance check"}}
    )
    at = datetime(2030, 1, 1, tzinfo=UTC)
    recurrence = manager.create_recurrence(
        scope,
        {
            "name": "Maintenance recurrence",
            "template_id": template.id,
            "schedule": {
                "frequency": "daily",
                "timezone": "UTC",
                "local_time": "00:00",
            },
            "starts_at": at,
        },
    )
    manager.materialize_recurrence_occurrence(scope, recurrence.id, at, as_of=at)
    actor = manager.create_actor({"key": "worker", "name": "Worker", "kind": "human"})
    collection = manager.create_collection({"name": "Maintenance grouping"})
    label = manager.create_label(scope, {"name": "Maintenance label"})
    manager.add_dependency(scope, target.id, root.id)
    target = add_verification(manager, scope, target)
    latest = manager.create_work_item({"title": "Maintenance anchor"})
    branch = latest.id
    update_ids = [latest.id]
    for index in range(work - 4):
        if index % 20 == 0:
            entry = manager.create_work_item({"title": f"Maintenance group {index}"})
            branch = entry.id
        else:
            entry = manager.create_child_work_item(
                scope, branch, {"title": f"Maintenance procedure {index:06}"}
            )
        if index % 5 == 0:
            manager.add_collection_member(scope, collection.id, entry.id)
            manager.attach_label(
                scope, label.id, ResourceRef(ResourceKind.WORK_ITEM, entry.id)
            )
            manager.create_assignment(
                {"actor_id": actor.id, "work_item_id": entry.id, "role": "assignee"}
            )
            if index % 20 != 0:
                manager.add_dependency(scope, entry.id, branch)
        if index % 50 == 0:
            add_verification(manager, scope, entry)
        update_ids.append(entry.id)
    for index in range(knowledge):
        manager.create_document(
            {
                "title": f"Maintenance instructions {index:06}",
                "scope": {
                    "kind": "work_item",
                    "resource_id": target.id if index % 5 == 0 else root.id,
                },
            }
        )

    for index in range(max(0, minimum_activity - count(db, "activity_events"))):
        identifier = update_ids[index % len(update_ids)]
        item = manager.get_work_item(scope, identifier)
        manager.update_work_item(
            scope,
            identifier,
            {"description": f"Maintenance observation {index}"},
            item.version,
        )
    return Dataset(scope, root, target, actor.id, template.id)


def count(db: sqlite3.Connection, table: str) -> int:
    row = db.execute(f"SELECT count(*) FROM {table}").fetchone()
    return int(row[0])


@contextmanager
def measure_operation(
    name: str, destination: dict[str, object]
) -> Generator[None, None, None]:
    started = perf_counter()
    try:
        yield
    except Exception as error:
        destination[name] = {"failure_type": type(error).__name__, "detail": str(error)}
        raise
    else:
        destination[name] = {"seconds": perf_counter() - started}


def sample(
    operation: Callable[[], object], repetitions: int, warmups: int
) -> dict[str, object]:
    for _ in range(warmups):
        operation()
    times: list[float] = []
    failures: list[dict[str, str]] = []
    for _ in range(repetitions):
        started = perf_counter()
        try:
            operation()
        except Exception as error:
            failures.append({"type": type(error).__name__, "detail": str(error)})
        else:
            times.append(perf_counter() - started)
    ordered = sorted(times)
    return {
        "warmups": warmups,
        "trials": repetitions,
        "failures": failures,
        "samples_seconds": times,
        "median_seconds": median(times) if times else None,
        "p95_seconds": ordered[math.ceil(len(times) * 0.95) - 1]
        if len(times) >= 20
        else None,
        "p99_seconds": ordered[math.ceil(len(times) * 0.99) - 1]
        if len(times) >= 100
        else None,
        "operations_per_second": len(times) / sum(times) if times else None,
    }


def sample_workload(
    manager: WorkManager, dataset: Dataset, path: Path, repetitions: int
) -> dict[str, dict[str, object]]:
    scope, root, target = dataset.workspace, dataset.root.id, dataset.target.id
    ref = ResourceRef(ResourceKind.WORK_ITEM, target)
    first = manager.get_resource_revision(scope, ref, 1)
    latest = manager.get_resource_revision(scope, ref, dataset.target.version)
    subscription = manager.create_event_subscription(
        scope, "Benchmark stream", start="earliest"
    )
    serial: Iterator[int] = iter(range(10 * (repetitions + 2)))
    update = manager.create_work_item({"title": "Timed changes"})
    transition = manager.create_work_item({"title": "Timed lifecycle changes"})
    bulk_ids = [manager.create_work_item({"title": "Timed batch"}).id for _ in range(5)]

    def change() -> object:
        nonlocal update
        update = manager.update_work_item(
            scope,
            update.id,
            {"description": f"Observation {next(serial)}"},
            update.version,
        )
        return update

    def lifecycle() -> object:
        nonlocal transition
        transition = manager.complete_work_item(
            scope, transition.id, transition.version
        )
        transition = manager.reopen_work_item(
            scope, transition.id, transition.version, reason="Repeat trial"
        )
        return transition

    def cycle() -> None:
        try:
            manager.add_dependency(scope, root, target)
        except WorkManagerError as error:
            if error.code is ErrorCode.DEPENDENCY_CYCLE:
                return
            raise
        raise RuntimeError("Cycle attempt unexpectedly committed")

    def bulk() -> object:
        sequence = next(serial)
        command: BulkWorkMutationRequest = {
            "selection": {
                "identifiers": [
                    {
                        "id": identifier,
                        "expected_version": manager.get_work_item(
                            scope, identifier
                        ).version,
                    }
                    for identifier in bulk_ids
                ]
            },
            "command_type": "set_work_priority",
            "payload": {"priority": "high" if sequence % 2 == 0 else "low"},
        }
        receipt = manager.bulk_mutate_work_items(scope, command)
        if not receipt.committed:
            raise RuntimeError("Benchmark bulk mutation failed")
        return receipt

    def acknowledge() -> object:
        batch = manager.poll_event_subscription(scope, subscription.id, limit=1)
        if batch.acknowledgement is None:
            raise RuntimeError("Benchmark exhausted the event stream")
        return manager.acknowledge_event_batch(
            scope, subscription.id, batch.acknowledgement
        )

    clones = [
        (
            "work_creation",
            lambda: manager.create_work_item({"title": "Timed creation"}),
        ),
        ("resource_retrieval", lambda: manager.get_work_item(scope, target)),
        ("resource_update", change),
        ("lifecycle_complete_and_reopen", lifecycle),
        ("hierarchy_traversal", lambda: manager.get_descendant_context(scope, root)),
        ("cycle_rejection", cycle),
        (
            "readiness_evaluation",
            lambda: manager.get_dependency_readiness(scope, target),
        ),
        (
            "assignment_query",
            lambda: manager.list_actor_assigned_work(scope, dataset.actor),
        ),
        (
            "knowledge_applicability",
            lambda: manager.list_applicable_knowledge(scope, target),
        ),
        (
            "verification_derivation",
            lambda: manager.get_verification_summary(scope, target),
        ),
        (
            "structured_query",
            lambda: manager.query_resources(scope, WORK, page_size=20),
        ),
        (
            "full_text_search",
            lambda: manager.search_work_items(scope, "maintenance", page_size=20),
        ),
        (
            "exact_aggregation",
            lambda: manager.aggregate_resources(
                scope, {"query": WORK, "group_by": ["priority"]}
            ),
        ),
        ("context_assembly", lambda: manager.get_work_context(scope, target)),
        (
            "historical_retrieval",
            lambda: manager.get_resource_at_version(scope, ref, 1),
        ),
        (
            "revision_comparison",
            lambda: manager.compare_resource_revisions(scope, first.id, latest.id),
        ),
        (
            "template_instantiation",
            lambda: manager.instantiate_work_template(scope, dataset.template),
        ),
        ("structural_cloning", lambda: manager.clone_work_subtree(scope, root)),
        ("bulk_mutation", bulk),
        (
            "event_polling",
            lambda: manager.poll_event_subscription(scope, subscription.id, limit=20),
        ),
        ("event_polling_and_acknowledgement", acknowledge),
    ]
    results: dict[str, dict[str, object]] = {}
    for name, function in clones:
        results[name] = sample(function, repetitions, 1)
        results[name]["sql_profile"] = profile_sql(function)

    def export() -> object:
        return manager.export_workspace(scope, {"profile": "full"})

    package = manager.export_workspace(scope, {"profile": "full"})
    blank = path / "blank.sqlite"
    with open_work_manager(blank) as destination:
        destination.initialize_storage()

    def transfer() -> object:
        with TemporaryDirectory(prefix="import-", dir=path) as directory:
            filename = Path(directory) / "target.sqlite"
            with (
                closing(sqlite3.connect(blank)) as source,
                closing(sqlite3.connect(filename)) as dest,
            ):
                source.backup(dest)
            with open_work_manager(filename) as destination:
                plan = destination.prepare_import_plan(
                    package,
                    {
                        "mode": "preserve_identity",
                        "target_workspace_id": None,
                        "conflict_policy": "reject",
                        "configuration_mappings": [],
                    },
                )
                receipt = destination.execute_import(plan, idempotency_key="benchmark")
                if destination.get_work_item(scope, target).id != target:
                    raise RuntimeError("Imported work identity changed")
                return receipt

    results["workspace_export_full"] = sample(export, 3, 1)
    results["workspace_export_full"]["sql_profile"] = profile_sql(export)
    results["package_import_full_with_identity_check"] = sample(transfer, 3, 1)
    results["package_import_full_with_identity_check"]["sql_profile"] = profile_sql(
        transfer
    )
    return results


def profile_sql(operation: Callable[[], object]) -> dict[str, object]:
    statements: Counter[str] = Counter()

    def collect(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        statements[statement] += 1

    event.listen(Engine, "before_cursor_execute", collect)
    try:
        operation()
    finally:
        event.remove(Engine, "before_cursor_execute", collect)
    return {
        "total": statements.total(),
        "distinct_statements": len(statements),
        "repeated_calls_by_statement": [
            {
                "sha256": hashlib.sha256(statement.encode("utf-8")).hexdigest(),
                "calls": calls,
            }
            for statement, calls in statements.most_common(8)
            if calls > 1
        ],
    }


def lock_contention(database: Path) -> dict[str, object]:
    attempting = Event()

    def competing_writer() -> float:
        with open_work_manager(database) as manager:
            started = perf_counter()
            attempting.set()
            manager.create_work_item({"title": "Contending write"})
            return perf_counter() - started

    with closing(sqlite3.connect(database)) as db, ThreadPoolExecutor(1) as workers:
        db.execute("BEGIN IMMEDIATE")
        try:
            future = workers.submit(competing_writer)
            if not attempting.wait(timeout=10):
                raise RuntimeError("Competing writer did not start")
            held = perf_counter()
            sleep(0.1)
        finally:
            db.rollback()
        return {
            "held_after_writer_started_seconds": perf_counter() - held,
            "competing_writer_seconds": future.result(timeout=10),
        }


def linux_information() -> dict[str, int | str]:
    result: dict[str, int | str] = {}
    for filename, tag, key in (
        ("/proc/cpuinfo", "model name", "cpu_model"),
        ("/proc/meminfo", "MemAvailable", "available_memory_at_start_bytes"),
        ("/proc/self/status", "VmHWM", "process_memory_bytes"),
    ):
        path = Path(filename)
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            label, _, value = line.partition(":")
            if label.strip() == tag:
                result[key] = (
                    value.strip()
                    if key == "cpu_model"
                    else 1024 * int(value.split()[0])
                )
                break
    return result


def storage(db: sqlite3.Connection, database: Path, scope: UUID) -> dict[str, object]:
    counts = {table: count(db, table) for table in TABLES}
    predicates: dict[str, tuple[str, tuple[str, ...]]] = {
        "work_by_workspace_and_parent": (
            "SELECT id FROM work_items WHERE workspace_id=? AND parent_id IS NULL",
            (scope.hex,),
        ),
        "outbox_by_workspace_and_sequence": (
            "SELECT sequence FROM event_outbox WHERE workspace_id=? AND sequence>? "
            "ORDER BY sequence LIMIT 20",
            (scope.hex, "0"),
        ),
        "fts_term": (
            "SELECT rowid FROM discovery_fts WHERE discovery_fts MATCH ?",
            ("maintenance",),
        ),
    }
    statuses = {
        name: [row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", bindings)]
        for name, (sql, bindings) in predicates.items()
    }
    page_sizes = {
        str(name): int(length)
        for name, length in db.execute(
            "SELECT name, sum(pgsize) FROM dbstat GROUP BY name"
        )
    }
    return {
        "rows": counts,
        "productivity_rows_by_kind": dict(
            db.execute(
                "SELECT kind, count(*) FROM productivity_resources GROUP BY kind"
            )
        ),
        "query_plans": statuses,
        "database_bytes": database.stat().st_size,
        "wal_bytes": (
            database.with_suffix(".sqlite-wal").stat().st_size
            if database.with_suffix(".sqlite-wal").exists()
            else 0
        ),
        "allocation_bytes_by_table_and_index": page_sizes,
        "integrity": db.execute("PRAGMA quick_check").fetchone()[0],
        "journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
        "page_size": db.execute("PRAGMA page_size").fetchone()[0],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tier", choices=TIERS)
    parser.add_argument("output", type=Path)
    parser.add_argument("--repetitions", type=int, default=20)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    machine = linux_information()
    machine.pop("process_memory_bytes", None)
    environment = {
        **machine,
        "python": platform.python_version(),
        "os": platform.platform(),
        "sqlite": sqlite3.sqlite_version,
        "logical_cpus": os.cpu_count(),
        "cpu_architecture": platform.machine(),
    }
    report: dict[str, object] = {
        "environment": environment,
        "tier": args.tier,
        "requested": TIERS[args.tier],
    }
    setup: dict[str, object] = {}
    success = False
    try:
        with TemporaryDirectory(prefix="work-manager-benchmark-") as directory:
            path = Path(directory)
            database = path / "work.sqlite"
            with (
                measure_operation("new_database", setup),
                open_work_manager(database) as manager,
            ):
                manager.initialize_storage()
            with (
                closing(sqlite3.connect(database)) as db,
                open_work_manager(database) as manager,
            ):
                with measure_operation("seed", setup):
                    dataset = seed(manager, db, args.tier)
                report["seeded_storage"] = storage(db, database, dataset.workspace)
            with measure_operation("first_retrieval_fresh_engine", setup):
                with open_work_manager(database) as manager:
                    manager.get_work_item(dataset.workspace, dataset.target.id)
            with open_work_manager(database) as manager:
                operations = sample_workload(manager, dataset, path, args.repetitions)
                report["operations"] = operations
            report["lock_contention"] = lock_contention(database)
            with closing(sqlite3.connect(database)) as db:
                final_storage = storage(db, database, dataset.workspace)
                report["final_storage"] = final_storage
            success = final_storage["integrity"] == "ok" and all(
                not result["failures"] for result in operations.values()
            )
    finally:
        report["workload_passed"] = success
        report["setup"] = setup
        high_water = getrusage(RUSAGE_SELF).ru_maxrss
        report["peak_resident_bytes"] = linux_information().get(
            "process_memory_bytes",
            high_water if platform.system() == "Darwin" else 1024 * high_water,
        )
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
            stream.write("\n")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
