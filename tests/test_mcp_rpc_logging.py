"""Verify bounded, debug-only MCP diagnostics without altering ASGI traffic."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from starlette.types import Message, Receive, Scope, Send

from audre.config.settings import MCPSettings
from audre.mcp.address import ServiceAddress
from audre.mcp.rpc_logging import JSONCapture
from audre.mcp.transport import RequestBoundary


@pytest.mark.parametrize(
    "method, response, status, expected",
    [
        (
            "initialize",
            {"result": {"serverInfo": {"name": "private-result"}}},
            200,
            "outcome=result",
        ),
        (
            "tools/list",
            {"result": {"tools": [{"name": "private-tool"}]}},
            200,
            "outcome=result tools=1",
        ),
        (
            "tools/list",
            {"error": {"code": -32603, "message": "private-error"}},
            200,
            "outcome=jsonrpc_error",
        ),
        (
            "tools/call",
            {"result": {"isError": True, "content": "private-result"}},
            200,
            "outcome=tool_error",
        ),
        ("private-method\n", {"result": {}}, 200, "method=other"),
        (
            "tools/list",
            {"error": "private-error"},
            401,
            "method=unread HTTP=401 outcome=http_error",
        ),
    ],
)
@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
def test_rpc_diagnostics_preserve_traffic_and_exclude_secrets(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    response: dict[str, object],
    status: int,
    expected: str,
    level: int,
) -> None:
    """Distinguish protocol outcomes, including auth rejection before body consumption."""
    caplog.set_level(level, logger="audre.mcp.transport")
    if level != logging.DEBUG:

        def reject_capture(self: JSONCapture, body: bytes, more_body: bool) -> None:
            pytest.fail("RPC bodies must not be copied outside debug logging")

        monkeypatch.setattr(JSONCapture, "append", reject_capture)
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": "private-id",
            "method": method,
            "params": {"secret": "private-argument"},
        }
    ).encode()
    output = json.dumps({"jsonrpc": "2.0", "id": "private-id", **response}).encode()
    incoming: list[Message] = [
        {"type": "http.request", "body": payload[:20], "more_body": True},
        {"type": "http.request", "body": payload[20:], "more_body": False},
    ]
    outgoing: list[Message] = [
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        },
        {"type": "http.response.body", "body": output[:15], "more_body": True},
        {"type": "http.response.body", "body": output[15:], "more_body": False},
    ]
    received: list[Message] = []
    sent: list[Message] = []

    async def receive() -> Message:
        return incoming[len(received)]

    async def send(message: Message) -> None:
        sent.append(message)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if status != 401:
            received.append(await receive())
            received.append(await receive())
        for message in outgoing:
            await send(message)

    address = ServiceAddress.resolve(MCPSettings(public_base_url="https://audre.example"))
    boundary = RequestBoundary(app, address=address)
    asyncio.run(
        boundary(
            {
                "type": "http",
                "method": "POST",
                "path": "/mcp",
                "headers": [(b"host", b"audre.example")],
            },
            receive,
            send,
        )
    )
    assert received == ([] if status == 401 else incoming)
    assert sent == outgoing
    details = [record for record in caplog.records if "MCP RPC" in record.getMessage()]
    if level == logging.DEBUG:
        assert len(details) == 1
        assert details[0].levelno == logging.DEBUG
        assert expected in details[0].getMessage()
        if status != 401 and method != "private-method\n":
            assert f"method={method} HTTP={status}" in details[0].getMessage()
    else:
        assert details == []
    if status == 401:
        assert any(record.levelno == logging.WARNING for record in caplog.records)
    assert "private-" not in caplog.text


@pytest.mark.parametrize(
    "payload",
    [b"not-json", b"\xff", b"[]", b"[" * 2000, b'{"method":' + b"1" * 10000 + b"}"],
)
def test_malformed_diagnostic_payloads_do_not_raise(payload: bytes) -> None:
    """Invalid encodings, nesting, integers, and envelopes cannot break the HTTP response."""
    capture = JSONCapture()
    capture.append(payload, False)
    assert capture.envelope() is None


def test_diagnostic_capture_discards_oversized_bodies() -> None:
    """Bound retained memory across chunks and never decode a truncated envelope."""
    capture = JSONCapture()
    capture.append(b" " * JSONCapture.MAX_BYTES, True)
    capture.append(b" ", True)
    capture.append(b'{"method":"tools/list"}', False)
    assert capture.body == b""
    assert capture.state == "oversized"
    assert capture.envelope() is None
