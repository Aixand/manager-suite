"""Characterize bounded discovery against 10,000 canonical work items."""

import json
import sqlite3
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from work_manager import ErrorCode, WorkManagerError, open_work_manager
from work_manager.application.discovery.fields import MAX_CANDIDATES
from work_manager.application.discovery.validation import QuerySpecInput


def main() -> None:
    checks: dict[str, object] = {}
    with TemporaryDirectory(prefix="work-manager-scale-limits-") as directory:
        filename = Path(directory) / "work.sqlite"
        with open_work_manager(filename) as manager:
            scope = manager.initialize_storage().defaults.workspace_id
            started = time.perf_counter()
            total = 10_000
            for start in range(0, total, 100):
                result = manager.bulk_capture(
                    [
                        {"content": f"Scale item {index:05}"}
                        for index in range(start, start + 100)
                    ]
                )
                assert len(result.items) == 100
            assert manager.list_work_items(scope, {"limit": 1}).total == total
            checks["work_items"] = total
            checks["seed_seconds"] = time.perf_counter() - started
            query: QuerySpecInput = {"grammar_version": 1, "family": "work_item"}
            started = time.perf_counter()
            try:
                manager.query_resources(scope, query)
            except WorkManagerError as failure:
                assert failure.code is ErrorCode.QUERY_EVALUATION_LIMIT
                assert failure.details is not None
                assert failure.details["limit"] == MAX_CANDIDATES
                checks["broad_structured_query"] = {
                    "result": failure.code.value,
                    "execution_seconds": time.perf_counter() - started,
                    "limit": failure.details["limit"],
                }
            else:
                raise AssertionError("Unbounded query unexpectedly succeeded")
            started = time.perf_counter()
            filtered = manager.query_resources(
                scope,
                {
                    **query,
                    "where": {
                        "field": "title",
                        "op": "eq",
                        "value": "Scale item 09000",
                    },
                },
                page_size=1,
            )
            assert (
                len(filtered.items) == 1
                and filtered.items[0].document["title"] == "Scale item 09000"
            )
            checks["filtered_query_seconds"] = time.perf_counter() - started
        with sqlite3.connect(filename) as db:
            checks["activity_entries"] = db.execute(
                "SELECT COUNT(*) FROM activity_events"
            ).fetchone()[0]
            checks["knowledge_entries"] = db.execute(
                "SELECT COUNT(*) FROM knowledge_records"
            ).fetchone()[0]
            assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        checks["database_bytes"] = filename.stat().st_size
    print(json.dumps(checks, indent=2))


if __name__ == "__main__":
    main()
