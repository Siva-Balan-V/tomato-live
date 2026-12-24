import asyncio
import json
from collections import Counter
from types import SimpleNamespace

import httpx
import pytest

from scripts.challenge_http import Metrics, read_tracking


@pytest.mark.parametrize("status, errors", [("DELIVERED", 0), ("CANCELLED", 1)])
def test_delivery_simulator_requires_delivered_sse_terminal(status, errors):
    async def run():
        metrics = Metrics()
        tracking = {"statuses": Counter(), "locations": Counter(), "terminal": False, "server_eof": False}
        order = SimpleNamespace(id="order-id", tracking=tracking, transitions={})
        payload = json.dumps({"order_id": order.id, "status": status, "location_state": "terminal"})
        transport = httpx.MockTransport(lambda _: httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, text=f"event: tracking\ndata: {payload}\n\n",
        ))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            await read_tracking(client, order, {}, 1, metrics, asyncio.Event())
        assert metrics.report()["error_count"] == errors
        assert metrics.counts["sse_active"] == 0

    asyncio.run(run())
