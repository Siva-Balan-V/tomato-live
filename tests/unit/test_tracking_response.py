import asyncio
from importlib import import_module
from uuid import uuid4

from app.modules.tracking.hub import TrackingHub


def test_waiting_to_send_headers_cannot_leak_payload_after_token_expiry(monkeypatch):
    tracking = import_module("app.modules.tracking.router")
    clock = 100.0
    messages = []
    monkeypatch.setattr(tracking, "time", lambda: clock)

    async def send(message):
        nonlocal clock
        messages.append(message)
        if message["type"] == "http.response.start":
            clock = 102.0

    async def receive():
        await asyncio.Future()

    async def body():
        yield b"event: tracking\ndata: private tracking data\n\n"

    async def run():
        hub = TrackingHub()
        sub = hub.subscribe(uuid4())
        await tracking.TrackingResponse(body(), hub, sub, expires_at=101)({}, receive, send)
        assert hub.subscriber_count == 0

    asyncio.run(run())
    assert [message["type"] for message in messages] == ["http.response.start", "http.response.body"]
    assert messages[-1]["body"] == b""
