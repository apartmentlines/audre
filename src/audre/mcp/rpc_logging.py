"""Observe bounded JSON-RPC envelopes and redacted tool arguments at debug level."""

from __future__ import annotations

import json
import logging
from typing import cast

from pydantic import JsonValue
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from audre.diagnostics.redaction import SecretRedactor


class JSONCapture:
    """Retain a bounded copy of bytes already consumed by the application."""

    MAX_BYTES: int = 256 * 1024

    def __init__(self) -> None:
        self.body: bytearray = bytearray()
        self.state: str = "unread"

    def append(self, body: bytes, more_body: bool) -> None:
        """Stop copying oversized payloads without limiting the actual HTTP stream."""
        if self.state == "oversized":
            return
        if len(self.body) + len(body) > self.MAX_BYTES:
            self.body.clear()
            self.state = "oversized"
            return
        self.body.extend(body)
        self.state = "incomplete" if more_body else "complete"

    def envelope(self) -> dict[str, object] | None:
        """Decode complete JSON objects; malformed input remains the protocol handler's job."""
        if self.state != "complete":
            return None
        try:
            value = json.loads(self.body)
        except ValueError, UnicodeError, RecursionError:
            return None
        return cast(dict[str, object], value) if isinstance(value, dict) else None


class RPCDiagnostics:
    """Emit one debug summary per HTTP response without reading ahead of authentication."""

    METHODS: frozenset[str] = frozenset(
        {
            "initialize",
            "ping",
            "tools/list",
            "tools/call",
            "resources/list",
            "resources/templates/list",
            "resources/read",
            "resources/subscribe",
            "resources/unsubscribe",
            "prompts/list",
            "prompts/get",
            "logging/setLevel",
            "completion/complete",
            "notifications/initialized",
            "notifications/cancelled",
            "notifications/progress",
            "notifications/roots/list_changed",
        }
    )

    def __init__(self, app: ASGIApp, logger: logging.Logger) -> None:
        self.app: ASGIApp = app
        self.logger: logging.Logger = logger

    @classmethod
    def method(cls, request: JSONCapture) -> str:
        """Use only known method literals, never arbitrary request IDs or method strings."""
        envelope = request.envelope()
        if envelope is None:
            if request.state == "oversized":
                return "unknown"
            return request.state if request.state != "complete" else "invalid"
        method = envelope.get("method")
        return method if isinstance(method, str) and method in cls.METHODS else "other"

    @staticmethod
    def tool_details(request: JSONCapture, method: str) -> str:
        """Log consumed tool parameters as redacted, single-line JSON."""
        if request.state == "oversized":
            return (
                " request_inspection=request_too_large"
                + f" request_inspection_limit_bytes={request.MAX_BYTES}"
            )
        if method != "tools/call":
            return ""
        envelope = request.envelope()
        params = envelope.get("params") if envelope is not None else None
        if not isinstance(params, dict):
            return " tool_details=unavailable"
        redactor = SecretRedactor()
        try:
            name = json.dumps(redactor.data(cast(JsonValue, params.get("name"))))
            arguments = (
                json.dumps(redactor.data(cast(JsonValue, params["arguments"])))
                if "arguments" in params
                else "omitted"
            )
        except RecursionError:
            return " tool_details=unavailable request_inspection=request_too_deep"
        return f" tool={name} arguments={arguments}"

    @staticmethod
    def outcome(response: JSONCapture, status: int, method: str) -> str:
        """Separate transport failure, protocol errors, tool errors, and tool inventory size."""
        if status >= 400:
            return "http_error"
        if status == 202:
            return "accepted"
        envelope = response.envelope()
        if envelope is None:
            if response.state == "oversized":
                return (
                    "unknown inspection=response_too_large"
                    + f" inspection_limit_bytes={response.MAX_BYTES}"
                )
            return response.state if response.state != "complete" else "invalid"
        if envelope.get("jsonrpc") != "2.0":
            return "invalid"
        if "error" in envelope:
            return "jsonrpc_error"
        if "result" not in envelope:
            return "invalid"
        result = envelope["result"]
        if isinstance(result, dict):
            if result.get("isError") is True:
                return "tool_error"
            if method == "tools/list" and isinstance(result.get("tools"), list):
                return f"result tools={len(result['tools'])}"
        return "result"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass each ASGI message through unchanged and inspect copies only at debug level."""
        request = JSONCapture()
        response = JSONCapture()
        status = 0
        is_json = False

        async def observed_receive() -> Message:
            message = await receive()
            if message["type"] == "http.request":
                request.append(message.get("body", b""), message.get("more_body", False))
            return message

        async def observed_send(message: Message) -> None:
            nonlocal status, is_json
            if message["type"] == "http.response.start":
                status = message["status"]
                content_type = Headers(raw=message.get("headers", [])).get("content-type", "")
                is_json = content_type.split(";", 1)[0].strip().lower() == "application/json"
            elif message["type"] == "http.response.body":
                if is_json:
                    response.append(message.get("body", b""), message.get("more_body", False))
                if not message.get("more_body", False):
                    method = self.method(request)
                    self.logger.debug(
                        "MCP RPC method=%s HTTP=%s outcome=%s%s",
                        method,
                        status,
                        self.outcome(response, status, method),
                        self.tool_details(request, method),
                    )
            await send(message)

        await self.app(scope, observed_receive, observed_send)
