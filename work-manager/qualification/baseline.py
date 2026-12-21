"""Run baseline qualification checks and record evidence for an exact worktree."""

import argparse
import ast
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
import sys
import time
import tomllib
from graphlib import CycleError, TopologicalSorter
from importlib.metadata import distributions
from importlib.util import resolve_name
from pathlib import Path
from typing import cast
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
INPUT_FILES = (
    ".gitignore",
    "LICENSE",
    "MANIFEST.in",
    "README.md",
    "alembic.ini",
    "pyproject.toml",
    "uv.lock",
    "work-manager.openapi.json",
    "work-manager.schema.json",
)
TRANSPORTS = frozenset({"fastapi", "httpx", "mcp", "starlette", "typer", "uvicorn"})
DEPENDENCY_BOUNDARIES = {
    "core": {"application", "persistence", "interfaces", "config"},
    "application": {"persistence", "interfaces", "config"},
    "persistence": {"interfaces"},
}


def write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def snapshot() -> dict[str, object]:
    paths = {ROOT / name for name in INPUT_FILES if (ROOT / name).is_file()}
    for directory in ("src", "tests", "qualification", "benchmarks"):
        paths.update(
            path
            for path in (ROOT / directory).rglob("*")
            if path.is_file() and path.suffix in {".py", ".mako", ".typed"}
        )
    files = {
        path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(paths)
    }
    workflow = ROOT.parent / ".github" / "workflows" / "product.yml"
    if workflow.is_file():
        files["../.github/workflows/product.yml"] = hashlib.sha256(
            workflow.read_bytes()
        ).hexdigest()
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "parent_commit": revision.stdout.strip() if revision.returncode == 0 else None,
        "worktree_sha256": hashlib.sha256(
            json.dumps(files, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        "files": files,
    }


def import_names(node: ast.AST, package: str) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        module = resolve_name("." * node.level + (node.module or ""), package)
        members = [f"{module}.{alias.name}" for alias in node.names]
        return [module, *members]
    return []


def eager_imports(body: list[ast.stmt]) -> list[ast.Import | ast.ImportFrom]:
    """Include imports in class bodies, which execute when defining the facade."""
    imports: list[ast.Import | ast.ImportFrom] = []
    for node in body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(node)
        elif isinstance(node, ast.ClassDef):
            imports.extend(eager_imports(node.body))
    return imports


def architecture_findings() -> tuple[list[dict[str, object]], tuple[str, ...], int]:
    findings: list[dict[str, object]] = []
    source = ROOT / "src" / "work_manager"
    modules = {
        ".".join(
            ("work_manager", *path.relative_to(source).with_suffix("").parts)
        ).removesuffix(".__init__"): path
        for path in sorted(source.rglob("*.py"))
    }
    graph: dict[str, set[str]] = {}
    for module, path in modules.items():
        relative = path.relative_to(source)
        package = ".".join(("work_manager", *relative.parts[:-1]))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports: set[str] = set()
        for node in eager_imports(tree.body):
            names = import_names(node, package)
            # Importing named submodules only requires their bindings.
            if isinstance(node, ast.ImportFrom) and all(
                name in modules for name in names[1:]
            ):
                names = names[1:]
            imports.update(target for target in names if target in modules)
        imports.discard(module)
        graph[module] = imports
        forbidden = DEPENDENCY_BOUNDARIES.get(relative.parts[0])
        if forbidden is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            for target in import_names(node, package):
                top, *parts = target.split(".")
                if top in TRANSPORTS or (
                    top == "work_manager" and parts and parts[0] in forbidden
                ):
                    findings.append(
                        {
                            "file": path.relative_to(ROOT).as_posix(),
                            "line": node.lineno,
                            "import": target,
                        }
                    )

    try:
        TopologicalSorter(graph).prepare()
    except CycleError as error:
        cycle = tuple(cast(list[str], error.args[1]))
    else:
        cycle = ()
    return findings, cycle, len(modules)


def run_check(
    name: str, command: list[str], output: Path, environment: dict[str, str]
) -> dict[str, object]:
    log = output / f"{name}.log"
    started = time.monotonic()
    with log.open("w", encoding="utf-8") as stream:
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            stdout=stream,
            stderr=subprocess.STDOUT,
            check=False,
        )
    print(f"{name} exited {result.returncode}", flush=True)
    return {
        "name": name,
        "command": command,
        "exit_code": result.returncode,
        "duration_seconds": round(time.monotonic() - started, 3),
        "log": log.name,
    }


def test_counts(path: Path) -> dict[str, int] | None:
    if not path.is_file():
        return None
    cases = list(ElementTree.parse(path).iter("testcase"))
    counts = {
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "expected_failures": 0,
        "unexpected_passes": 0,
    }
    for case in cases:
        skipped = case.find("skipped")
        failure = case.find("failure")
        if failure is not None:
            counts["failed"] += 1
            if (failure.get("message") or "").startswith("[XPASS"):
                counts["unexpected_passes"] += 1
        elif case.find("error") is not None:
            counts["errors"] += 1
        elif skipped is not None:
            outcome = (
                "expected_failures"
                if skipped.get("type") == "pytest.xfail"
                else "skipped"
            )
            counts[outcome] += 1
        else:
            counts["passed"] += 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Directory for a new evidence run")
    args = parser.parse_args()
    output: Path = args.output.resolve()
    output.mkdir(parents=True)
    before = snapshot()
    environment = os.environ.copy()
    environment.update(COVERAGE_FILE=str(output / ".coverage"))
    python = sys.executable
    junit = output / "pytest.xml"
    hits = output / "coverage.json"
    findings, cycle, modules = architecture_findings()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    write_json(
        output / "architecture.json",
        {
            "modules_analyzed": modules,
            "layer_imports": findings,
            "unconditional_module_import_cycle": cycle,
        },
    )
    write_json(
        output / "dependencies.json",
        [
            {
                "name": item.metadata["Name"],
                "version": item.version,
                "license_expression": next(
                    iter(
                        cast(
                            list[str], item.metadata.get_all("License-Expression") or []
                        )
                    ),
                    None,
                ),
                "license_classifiers": [
                    value
                    for value in cast(
                        list[str], item.metadata.get_all("Classifier") or []
                    )
                    if value.startswith("License ::")
                ],
            }
            for item in sorted(distributions(), key=lambda item: item.name.lower())
        ],
    )
    checks = [
        ("ruff", [python, "-m", "ruff", "check", "."]),
        ("format", [python, "-m", "ruff", "format", "--check", "."]),
        ("pyright", [python, "-m", "pyright", "--pythonpath", python]),
        (
            "inventory",
            [
                python,
                "qualification/inventory.py",
                str(output / "implementation-inventory.json"),
            ],
        ),
        ("distribution", [python, "tests/qualify_distribution.py"]),
        (
            "tests",
            [
                python,
                "-m",
                "coverage",
                "run",
                "--branch",
                "--source=work_manager",
                "-m",
                "pytest",
                "--junitxml",
                str(junit),
                "-o",
                "xfail_strict=true",
                "-ra",
            ],
        ),
        ("coverage", [python, "-m", "coverage", "json", "-o", str(hits)]),
    ]
    write_json(output / "snapshot.json", before)
    runs = [run_check(name, command, output, environment) for name, command in checks]
    after = snapshot()
    counts = test_counts(junit)
    coverage = json.loads(hits.read_bytes())["totals"] if hits.is_file() else None
    passed = (
        before == after
        and not findings
        and not cycle
        and all(run["exit_code"] == 0 for run in runs)
        and counts is not None
        and counts["passed"] > 0
        and all(value == 0 for name, value in counts.items() if name != "passed")
        and coverage is not None
    )
    write_json(
        output / "baseline.json",
        {
            "product": project["project"]["name"],
            "package_version": project["project"]["version"],
            "python": platform.python_version(),
            "platform": platform.platform(),
            "sqlite": sqlite3.sqlite_version,
            "snapshot": before["worktree_sha256"],
            "snapshot_changed": before != after,
            "architecture_findings": len(findings),
            "architecture_import_cycle": cycle,
            "checks": runs,
            "tests": counts,
            "coverage": coverage,
            "baseline_passed": passed,
        },
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
