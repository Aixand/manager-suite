"""Build and qualify clean core and individual interface-extra installations."""

import os
import sys
from importlib.metadata import version
from importlib.resources import files
from importlib.util import find_spec
from pathlib import Path
from subprocess import run
from tarfile import open as open_archive
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile


def verify_installed(database: Path) -> None:
    from work_manager import ErrorCode, WorkManager, WorkManagerError, open_work_manager
    from work_manager.application import BulkWorkMutationRequest

    assert version("aixand-work-manager")
    assert files("work_manager").joinpath("py.typed").is_file()
    assert all(
        find_spec(name) is None
        for name in ("fastapi", "uvicorn", "httpx", "mcp", "typer", "pytest")
    )
    assert not database.exists()
    with open_work_manager(database) as manager:
        assert isinstance(manager, WorkManager)
        workspace = manager.initialize_storage().defaults.workspace_id
        item = manager.create_work_item({"title": "Work from the installed wheel"})
        command: BulkWorkMutationRequest = {
            "selection": {
                "identifiers": [{"id": item.id, "expected_version": item.version}]
            },
            "command_type": "set_work_priority",
            "payload": {"priority": "high"},
        }
        assert manager.bulk_mutate_work_items(workspace, command).committed
    with open_work_manager(database) as manager:
        reopened = manager.get_work_item(workspace, item.id)
        assert reopened.planning is not None and reopened.planning.priority == "high"
        try:
            manager.get_work_item(workspace, uuid4())
        except WorkManagerError as exc:
            assert exc.code is ErrorCode.RESOURCE_NOT_FOUND
        else:
            raise AssertionError("Unknown work did not produce the public exception")


def run_checked(args: list[str], directory: Path) -> None:
    result = run(
        args, cwd=directory, capture_output=True, text=True, timeout=180, check=False
    )
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)


def install_wheel(project: Path, target: Path, wheel: Path, extra: str = "") -> Path:
    target.mkdir()
    environment = target / "venv"
    requirements = target / "requirements.txt"
    export = [
        "uv",
        "export",
        "--locked",
        "--no-default-groups",
        "--no-emit-project",
        "--output-file",
        str(requirements),
    ]
    if extra:
        export.extend(["--extra", extra])
    run_checked(export, project)
    run_checked(["uv", "venv", "--python", sys.executable, str(environment)], target)
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    run_checked(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            "--no-deps",
            "--requirement",
            str(requirements),
            str(wheel),
        ],
        target,
    )
    return python


def qualify_distribution() -> None:
    script = Path(__file__).resolve()
    project = script.parents[1]
    with TemporaryDirectory(prefix="work-manager-qualification-") as directory:
        target = Path(directory).resolve()
        distribution = target / "dist"
        run_checked(["uv", "build", "--out-dir", str(distribution)], project)
        (wheel,) = distribution.glob("*.whl")
        (source,) = distribution.glob("*.tar.gz")
        license_contents = (project / "LICENSE").read_bytes()
        with ZipFile(wheel) as packaged_wheel:
            (license_path,) = (
                name
                for name in packaged_wheel.namelist()
                if name.endswith(".dist-info/licenses/LICENSE")
            )
            assert packaged_wheel.read(license_path) == license_contents
        with open_archive(source, "r:gz") as archive:
            assert all(".work" not in Path(name).parts for name in archive.getnames())
            for name in (
                "LICENSE",
                "docs/README.md",
                "docs/publication.json",
                "examples/release_check.py",
                "work-manager.schema.json",
                "work-manager.openapi.json",
            ):
                path = source.name.removesuffix(".tar.gz") + "/" + name
                packaged = archive.extractfile(path)
                assert (
                    packaged is not None
                    and packaged.read() == (project / name).read_bytes()
                )

        core = target / "core"
        python = install_wheel(project, core, wheel)
        run_checked(
            [str(python), "-I", str(script), "--installed", str(core / "work.sqlite3")],
            core,
        )
        print("The installed core wheel passed and both sdist schemas match the source")
        probe = script.with_name("qualify_extra.py")
        for extra in ("cli", "server", "mcp", "client"):
            directory = target / extra
            python = install_wheel(project, directory, wheel, extra)
            run_checked([str(python), "-I", str(probe), extra], directory)
            print(f"The installed {extra} extra passed")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        qualify_distribution()
    elif len(sys.argv) == 3 and sys.argv[1] == "--installed":
        verify_installed(Path(sys.argv[2]))
    else:
        raise SystemExit("Run the distribution qualification without arguments")
