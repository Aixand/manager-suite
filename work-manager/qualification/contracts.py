"""Capture semantic public contracts independently of source file locations."""

import argparse
import inspect
import json
import re
from pathlib import Path

import work_manager
from work_manager import AccessAdmin, InstallationAdmin, WorkManager, application
from work_manager.client import WorkManagerClient
from work_manager.interfaces.rest_client import RESTOperations


def signatures(target: type[object]) -> dict[str, str]:
    members = {
        name: str(inspect.signature(fn))
        for name, fn in inspect.getmembers(target, inspect.isfunction)
        if not name.startswith("_")
    }
    members["__init__"] = str(inspect.signature(target))
    return members


def python_contract() -> dict[str, object]:
    return {
        "exports": sorted(work_manager.__all__),
        "application_exports": sorted(application.__all__),
        "open_work_manager": str(inspect.signature(work_manager.open_work_manager)),
        "open_access_admin": str(inspect.signature(work_manager.open_access_admin)),
        **{
            cls.__name__: signatures(cls)
            for cls in (
                WorkManager,
                AccessAdmin,
                InstallationAdmin,
                WorkManagerClient,
                RESTOperations,
            )
        },
    }


def normalize(text: str) -> str:
    # A type can move between implementation packages without changing its public name.
    text = re.sub(r" at 0x[0-9a-f]+>", ">", text)
    return re.sub(
        r"work_manager\.(?:[a-z_][a-z0-9_]*\.)+(?=[A-Z])", "work_manager.", text
    )


def compare_inventory(before: Path, after: Path) -> None:
    def semantic(path: Path) -> dict[str, list[dict[str, object]]]:
        def remove_location(entry: dict[str, object]) -> dict[str, object]:
            if "line" in entry:
                entry.pop("line")
                entry.pop("file")
            return entry

        data: dict[str, list[dict[str, object]]] = json.loads(
            path.read_text(), object_hook=remove_location
        )
        for key in ("domain_declarations", "rest_operations"):
            data[key].sort(key=lambda row: json.dumps(row, sort_keys=True))
        return data

    old = semantic(before)
    new = semantic(after)
    previous = old.pop("automated_test_functions")
    current = new.pop("automated_test_functions")
    for item in previous:
        current.remove(item)
    if old != new:
        raise ValueError("Inventory changed outside tests and source locations")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(python_contract(), stream, sort_keys=True, indent=2)
    if args.baseline:
        if normalize(args.baseline.read_text()) != normalize(args.output.read_text()):
            raise ValueError("Python public contract changed")
        compare_inventory(
            args.baseline.with_name("inventory.json"),
            args.output.with_name("inventory.json"),
        )


if __name__ == "__main__":
    main()
