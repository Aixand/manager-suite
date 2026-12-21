"""HTTP connection and serialization shared by the typed SDK resources."""

from collections.abc import Mapping
from typing import Literal, TypeVar
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx
from pydantic import SecretStr, TypeAdapter, ValidationError

from work_manager.application.access import credential_components
from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.application.validation import Version
from work_manager.interfaces.contracts import ERROR_RESPONSE, RemoteError
from work_manager.interfaces.settings import is_loopback

T = TypeVar("T")
_VERSION = TypeAdapter(Version)


def workspace_path(workspace_id: object) -> str:
    if not isinstance(workspace_id, UUID):
        raise TypeError("workspace_id must be a UUID")
    return f"workspaces/{workspace_id}"


def resource_path(workspace_id: UUID, collection: str, identifier: object) -> str:
    if not isinstance(identifier, UUID):
        raise TypeError("resource identifier must be a UUID")
    return f"{workspace_path(workspace_id)}/{collection}/{identifier}"


def path_segment(value: object) -> str:
    if not isinstance(value, (str, UUID)) and type(value) is not int:
        raise TypeError("Path parameters must be strings, UUIDs or integers")
    segment = str(value)
    if segment in {"", ".", ".."}:
        raise ValueError("Path parameter cannot be an empty or relative segment")
    return quote(segment, safe="")


def request_document(
    adapter: TypeAdapter[T], data: T, *, exclude_unset: bool = False
) -> object:
    return adapter.dump_python(
        adapter.validate_python(data), mode="json", exclude_unset=exclude_unset
    )


def query_params(data: Mapping[str, object]) -> dict[str, str | int | bool]:
    params: dict[str, str | int | bool] = {}
    for name, value in data.items():
        if isinstance(value, (str, int, bool)):
            params[name] = value
        elif isinstance(value, UUID):
            params[name] = str(value)
        elif value is not None:
            raise TypeError(f"Unsupported query parameter type for {name}")
    return params


class Transport:
    def __init__(
        self,
        base_url: str,
        credential: str | SecretStr,
        *,
        timeout: float | httpx.Timeout = 30.0,
        maximum_response_bytes: int = 64 * 1024 * 1024,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        url = urlsplit(base_url)
        if (
            not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or url.path not in ("", "/")
            or not (
                url.scheme == "https"
                or (url.scheme == "http" and is_loopback(url.hostname))
            )
        ):
            raise ValueError("Use an HTTPS origin or an HTTP loopback origin")
        if type(maximum_response_bytes) is not int or maximum_response_bytes < 1:
            raise ValueError("maximum_response_bytes must be positive")
        raw = (
            credential.get_secret_value()
            if isinstance(credential, SecretStr)
            else credential
        )
        credential_components(raw)
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/api/v1/",
            headers={"Authorization": f"Bearer {raw}", "Accept": "application/json"},
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._maximum_response_bytes = maximum_response_bytes

    def close(self) -> None:
        self._http.close()

    def send(
        self,
        method: Literal["GET", "POST", "PATCH", "DELETE"],
        path: str,
        output: TypeAdapter[T],
        *,
        document: object = None,
        params: Mapping[str, str | int | bool] | None = None,
        expected_version: int | None = None,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
        change_reason: str | None = None,
    ) -> T:
        headers: dict[str, str] = {}
        if expected_version is not None:
            headers["If-Match"] = (
                f'"{_VERSION.validate_python(expected_version, strict=True)}"'
            )
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        if correlation_id is not None:
            headers["X-Correlation-ID"] = correlation_id
        if change_reason is not None:
            headers["X-Change-Reason"] = change_reason
        target = (
            self._http.base_url.copy_with(path=path) if path.startswith("/") else path
        )
        try:
            with self._http.stream(
                method, target, json=document, params=params, headers=headers
            ) as response:
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > self._maximum_response_bytes:
                        raise WorkManagerError(
                            ErrorCode.REQUEST_LIMIT_EXCEEDED,
                            "Remote response exceeds its byte limit",
                            {"limit": self._maximum_response_bytes},
                        )
                    data.extend(chunk)
                if response.is_error:
                    raise RemoteError(
                        response.status_code,
                        ERROR_RESPONSE.validate_json(data)["error"],
                    )
                if not response.is_success:
                    raise WorkManagerError(
                        ErrorCode.INVALID_REQUEST, "Unexpected HTTP response"
                    )
                return output.validate_json(data)
        except httpx.HTTPError:
            raise WorkManagerError(
                ErrorCode.SERVICE_UNAVAILABLE, "Could not complete the remote request"
            ) from None
        except ValidationError:
            raise WorkManagerError(
                ErrorCode.INVALID_REQUEST,
                "Remote response violates the public contract",
            ) from None
