import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from pydantic import ValidationError

from work_manager import schema
from work_manager.application.common import canonical
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.shared import JsonObject, JsonValue

FORMAT_VERSION = "1.0.0"
DOMAIN_SCHEMA_VERSION = "0.1.0"
MAX_PACKAGE_BYTES = 32 * 1024 * 1024
MAX_PACKAGE_DEPTH = 48
MAX_PACKAGE_RECORDS = 50_000

PackageInput = schema.PortabilityPackage | str | bytes | Path


@dataclass(frozen=True, slots=True)
class PackageInspection:
    manifest: schema.ExportManifest
    producer_version: str
    domain_schema_version: str
    integrity_verified: bool


def _unique_keys(pairs: list[tuple[str, JsonValue]]) -> JsonObject:
    result: JsonObject = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate object key")
        result[key] = value
    return result


def _reject_constant(_: str) -> JsonValue:
    raise ValueError("Non-finite number")


def _check_depth(document: JsonValue, maximum: int) -> None:
    pending: list[tuple[JsonValue, int]] = [(document, 1)]
    while pending:
        element, depth = pending.pop()
        if depth > maximum:
            raise WorkManagerError(
                ErrorCode.PACKAGE_LIMIT_EXCEEDED, "Package nesting limit was exceeded"
            )
        if isinstance(element, dict):
            pending.extend((value, depth + 1) for value in element.values())
        elif isinstance(element, list):
            pending.extend((value, depth + 1) for value in element)


def _read_package(source: PackageInput, maximum_bytes: int) -> JsonObject:
    try:
        if isinstance(source, Path):
            with source.open("rb") as package:
                raw = package.read(maximum_bytes + 1)
        elif isinstance(source, dict):
            _check_depth(cast(JsonObject, source), MAX_PACKAGE_DEPTH)
            raw = canonical(cast(JsonObject, source)).encode("ascii")
        else:
            raw = source.encode("utf-8") if isinstance(source, str) else source
        if len(raw) > maximum_bytes:
            raise WorkManagerError(
                ErrorCode.PACKAGE_LIMIT_EXCEEDED, "Package byte limit was exceeded"
            )
        decoded: object = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
        )
    except RecursionError as error:
        raise WorkManagerError(
            ErrorCode.PACKAGE_LIMIT_EXCEEDED, "Package nesting limit was exceeded"
        ) from error
    except (OSError, TypeError, ValueError) as error:
        raise WorkManagerError(
            ErrorCode.INVALID_PORTABILITY_PACKAGE,
            "Package is unreadable or contains invalid JSON",
        ) from error
    if not isinstance(decoded, dict):
        raise WorkManagerError(
            ErrorCode.INVALID_PORTABILITY_PACKAGE, "Package root must be a JSON object"
        )
    return cast(JsonObject, decoded)


def content_digest(document: schema.PortabilityPackage) -> str:
    manifest = {
        key: value
        for key, value in cast(JsonObject, document["manifest"]).items()
        if key != "integrity"
    }
    content: JsonObject = {**cast(JsonObject, document), "manifest": manifest}
    return hashlib.sha256(canonical(content).encode("ascii")).hexdigest()


def resource_groups(
    document: schema.PortabilityResources,
) -> Iterable[tuple[str, list[JsonObject]]]:
    for name, value in sorted(cast(JsonObject, document).items()):
        if isinstance(value, list):
            yield name, cast(list[JsonObject], value)


def _identity(value: object) -> UUID:
    if not isinstance(value, str):
        raise ValueError("Expected a UUID string")
    identity = UUID(value)
    if str(identity) != value:
        raise ValueError("Expected canonical UUID text")
    return identity


def _aware(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Expected a timezone-aware timestamp")
    return result


def _check_manifest(package: schema.PortabilityPackage) -> None:
    manifest = package["manifest"]
    counts = {name: len(rows) for name, rows in resource_groups(package["resources"])}
    if sum(counts.values()) > MAX_PACKAGE_RECORDS:
        raise WorkManagerError(
            ErrorCode.PACKAGE_LIMIT_EXCEEDED, "Package resource limit was exceeded"
        )
    if (
        manifest["package_id"] != package["package_id"]
        or manifest["exported_at"] != package["exported_at"]
        or manifest["resource_counts"] != counts
        or manifest["included_families"] != sorted(counts)
        or manifest["integrity"]["digest"] != content_digest(package)
    ):
        raise WorkManagerError(
            ErrorCode.PACKAGE_INTEGRITY_ERROR,
            "Package manifest, resource counts, or checksum do not match",
        )


def _check_scope(package: schema.PortabilityPackage) -> None:
    workspace_id = package["manifest"]["scope"]["workspace_id"]
    package_resources = package["resources"]
    try:
        _identity(workspace_id)
        _identity(package["package_id"])
        _aware(package["exported_at"])
        _aware(package["manifest"]["read_cut"]["evaluated_at"])
        if (
            len(package_resources["workspaces"]) != 1
            or package_resources["workspaces"][0]["id"] != workspace_id
        ):
            raise ValueError("Workspace does not match package scope")
        for name, records in resource_groups(package_resources):
            identities: set[UUID] = set()
            for record in records:
                if name != "workspaces" and record.get("workspace_id") != workspace_id:
                    raise ValueError("A resource is outside the package workspace")
                if (raw := record.get("id")) is not None:
                    identity = _identity(raw)
                    if identity in identities:
                        raise ValueError("Resource identity is duplicated")
                    identities.add(identity)
    except (ValueError, KeyError) as error:
        raise WorkManagerError(
            ErrorCode.INVALID_PACKAGE_REFERENCE,
            "Package scope or resource identity is invalid",
        ) from error


def parse_package(
    source: PackageInput,
    *,
    maximum_bytes: int = MAX_PACKAGE_BYTES,
    maximum_depth: int = MAX_PACKAGE_DEPTH,
) -> schema.PortabilityPackage:
    if type(maximum_bytes) is not int or not 1 <= maximum_bytes <= MAX_PACKAGE_BYTES:
        raise WorkManagerError(
            ErrorCode.INVALID_IMPORT_CONFIGURATION, "Invalid package byte limit"
        )
    if type(maximum_depth) is not int or not 1 <= maximum_depth <= MAX_PACKAGE_DEPTH:
        raise WorkManagerError(
            ErrorCode.INVALID_IMPORT_CONFIGURATION, "Invalid package nesting limit"
        )
    raw = _read_package(source, maximum_bytes)
    _check_depth(raw, maximum_depth)
    if raw.get("format") != "work-manager-portability":
        raise WorkManagerError(
            ErrorCode.INVALID_PORTABILITY_PACKAGE, "Unknown portability package format"
        )
    if (
        raw.get("format_version") != FORMAT_VERSION
        or raw.get("domain_schema_version") != DOMAIN_SCHEMA_VERSION
    ):
        raise WorkManagerError(
            ErrorCode.UNSUPPORTED_PORTABILITY_VERSION,
            "Portability format or domain schema version is unsupported",
        )
    try:
        package = schema.portability_package_adapter.validate_python(raw)
        _check_manifest(package)
        _check_scope(package)
    except (ValidationError, UnicodeError, OverflowError, ValueError) as error:
        raise WorkManagerError(
            ErrorCode.INVALID_PORTABILITY_PACKAGE,
            "Package does not conform to the portability schema",
        ) from error
    return package


def serialize_package(package: schema.PortabilityPackage) -> bytes:
    return canonical(cast(JsonObject, parse_package(package))).encode("ascii")


def inspect_package(source: PackageInput) -> PackageInspection:
    package = parse_package(source)
    return PackageInspection(
        package["manifest"],
        package["producer_version"],
        package["domain_schema_version"],
        True,
    )
