import json
import logging
from re import fullmatch
from threading import BoundedSemaphore
from time import monotonic

import anyio
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.shared import new_id
from work_manager.interfaces.contracts import (
    CORRELATION_PATTERN,
    error_status,
    public_error,
)
from work_manager.interfaces.settings import ServerSettings

_LOG = logging.getLogger("work_manager.request")


class RequestLimits:
    def __init__(
        self, app: ASGIApp, settings: ServerSettings, *, serve_web: bool = False
    ) -> None:
        self.app = app
        self.settings = settings
        self.capacity = BoundedSemaphore(settings.maximum_concurrent_requests)
        self.serve_web = serve_web
        self.asset_capacity = anyio.CapacityLimiter(
            settings.maximum_concurrent_requests
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = new_id()
        started = monotonic()
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["deadline"] = started + self.settings.request_timeout
        status = 499
        response_started = False
        raw_correlation = Headers(scope=scope).get("x-correlation-id")

        async def sent(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status = int(message["status"])
                response_started = True
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = str(request_id)
                if scope["path"].startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        async def reject(error: WorkManagerError) -> None:
            await JSONResponse(
                public_error(error, request_id), status_code=error_status(error)
            )(scope, receive, sent)

        # Browser module preloads arrive in bursts. Queue static reads separately
        # so they neither fail on page load nor occupy API request slots.
        asset = (
            self.serve_web
            and scope["method"] in {"GET", "HEAD"}
            and scope["path"].startswith("/app/")
        )
        if not asset and not self.capacity.acquire(blocking=False):
            await reject(
                WorkManagerError(
                    ErrorCode.REQUEST_LIMIT_EXCEEDED, "Server request capacity is full"
                )
            )
            return
        asset_acquired = False
        try:
            with anyio.fail_after(self.settings.request_timeout):
                if asset:
                    await self.asset_capacity.acquire()
                    asset_acquired = True
                body = bytearray()
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk: bytes = message.get("body", b"")
                    if len(body) + len(chunk) > self.settings.maximum_request_bytes:
                        await reject(
                            WorkManagerError(
                                ErrorCode.REQUEST_PAYLOAD_TOO_LARGE,
                                "Request body exceeds its byte limit",
                            )
                        )
                        return
                    body.extend(chunk)
                    if not message.get("more_body", False):
                        break
                if body:
                    media = (
                        Headers(scope=scope)
                        .get("content-type", "")
                        .partition(";")[0]
                        .strip()
                        .lower()
                    )
                    if media != "application/json" and not media.endswith("+json"):
                        await reject(
                            WorkManagerError(
                                ErrorCode.UNSUPPORTED_MEDIA_TYPE,
                                "Use a JSON content type",
                            )
                        )
                        return

                delivered = False

                async def read_body() -> Message:
                    nonlocal delivered
                    if delivered:
                        return await receive()
                    delivered = True
                    return {
                        "type": "http.request",
                        "body": bytes(body),
                        "more_body": False,
                    }

                await self.app(scope, read_body, sent)
        except TimeoutError:
            if not response_started:
                await reject(
                    WorkManagerError(
                        ErrorCode.SERVICE_UNAVAILABLE,
                        "The request deadline elapsed",
                        {"retryable": False},
                    )
                )
        except Exception:
            if response_started:
                raise
            await reject(WorkManagerError(ErrorCode.INTERNAL_ERROR, "Internal error"))
        finally:
            if asset_acquired:
                self.asset_capacity.release()
            elif not asset:
                self.capacity.release()
            _LOG.info(
                "%s",
                json.dumps(
                    {
                        "request_id": str(request_id),
                        "method": scope.get("method"),
                        "status": status,
                        "duration_ms": round((monotonic() - started) * 1000, 1),
                        "correlation_id": raw_correlation
                        if raw_correlation is not None
                        and fullmatch(CORRELATION_PATTERN, raw_correlation)
                        else None,
                    }
                ),
            )
