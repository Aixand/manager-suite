import ipaddress
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal, Self, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from work_manager.application.context import DEFAULT_MAX_BATCH_SIZE
from work_manager.application.discovery.context_models import MAX_CONTEXT_BYTES
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.portability.codec import MAX_PACKAGE_BYTES


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class ServerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    database: Path = Path("work-manager.db")
    host: Annotated[str, Field(min_length=1, max_length=255)] = "127.0.0.1"
    port: Annotated[int, Field(ge=1, le=65535)] = 8000
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    cors_origins: tuple[str, ...] = ()
    tls_certificate: Path | None = None
    tls_private_key: Path | None = None
    maximum_request_bytes: Annotated[int, Field(ge=1, le=MAX_PACKAGE_BYTES)] = (
        MAX_PACKAGE_BYTES
    )
    # MCP includes the structured document and a JSON text copy in the result.
    maximum_mcp_response_bytes: Annotated[
        int, Field(ge=1024, le=4 * MAX_PACKAGE_BYTES)
    ] = 4 * MAX_PACKAGE_BYTES
    maximum_import_bytes: Annotated[int, Field(ge=1, le=MAX_PACKAGE_BYTES)] = (
        MAX_PACKAGE_BYTES
    )
    maximum_export_bytes: Annotated[int, Field(ge=1, le=MAX_PACKAGE_BYTES)] = (
        MAX_PACKAGE_BYTES
    )
    maximum_page_size: Annotated[int, Field(ge=1, le=100)] = 100
    maximum_context_bytes: Annotated[int, Field(ge=1, le=MAX_CONTEXT_BYTES)] = (
        MAX_CONTEXT_BYTES
    )
    maximum_bulk_commands: Annotated[int, Field(ge=1, le=DEFAULT_MAX_BATCH_SIZE)] = (
        DEFAULT_MAX_BATCH_SIZE
    )
    maximum_concurrent_requests: Annotated[int, Field(ge=1, le=128)] = 8
    request_timeout: Annotated[float, Field(gt=0, le=600, allow_inf_nan=False)] = 30.0

    @model_validator(mode="after")
    def validate_transport(self) -> Self:
        if (self.tls_certificate is None) != (self.tls_private_key is None):
            raise ValueError("TLS certificate and private key are both required")
        if not is_loopback(self.host) and self.tls_certificate is None:
            raise ValueError("A nonloopback listener requires TLS")
        for origin in self.cors_origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or parsed.path
                or parsed.query
                or parsed.fragment
                or parsed.username is not None
                or "*" in origin
            ):
                raise ValueError("CORS origins must be explicit HTTP or HTTPS origins")
        return self


def load_server_settings(
    *,
    config_file: Path | None = None,
    overrides: Mapping[str, object] | None = None,
    environment: Mapping[str, str] | None = None,
) -> ServerSettings:
    variables = os.environ if environment is None else environment
    data: dict[str, object] = {}
    try:
        if config_file is not None:
            value: object = json.loads(config_file.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("Expected a configuration object")
            data.update(cast(dict[str, object], value))
        for name in ServerSettings.model_fields:
            if (raw := variables.get(f"WORK_MANAGER_{name.upper()}")) is not None:
                data[name] = (
                    tuple(item.strip() for item in raw.split(",") if item.strip())
                    if name == "cors_origins"
                    else raw
                )
        if overrides is not None:
            data.update(overrides)
        return ServerSettings.model_validate(data)
    except (OSError, ValueError, ValidationError) as exc:
        raise WorkManagerError(
            ErrorCode.INVALID_SERVER_CONFIGURATION, "Invalid server configuration"
        ) from exc
