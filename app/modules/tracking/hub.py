import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.modules.tracking.notifications import tracking_channel


@dataclass(eq=False)
class Subscription:
    order_id: UUID
    rider_id: UUID | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)


class TrackingHub:
    def __init__(self):
        self.orders: dict[UUID, set[Subscription]] = {}
        self.riders: dict[UUID, set[Subscription]] = {}
        self._task: asyncio.Task | None = None

    @property
    def subscriber_count(self):
        return sum(map(len, self.orders.values()))

    def subscribe(self, order_id: UUID) -> Subscription:
        sub = Subscription(order_id)
        self.orders.setdefault(order_id, set()).add(sub)
        return sub

    @staticmethod
    def _remove(index, key, sub):
        if key in index:
            index[key].discard(sub)
            if not index[key]:
                del index[key]

    def bind_rider(self, sub: Subscription, rider_id: UUID | None):
        if rider_id == sub.rider_id:
            return
        self._remove(self.riders, sub.rider_id, sub)
        sub.rider_id = rider_id
        if rider_id is not None:
            self.riders.setdefault(rider_id, set()).add(sub)
            # Re-read after binding to catch a ping between the snapshot and binding.
            sub.changed.set()

    def unsubscribe(self, sub: Subscription):
        self._remove(self.orders, sub.order_id, sub)
        self._remove(self.riders, sub.rider_id, sub)

    def start(self):
        self._task = asyncio.create_task(self._listen())

    async def close(self):
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    async def _listen(self):
        async with Redis.from_url(
            settings.redis_url, decode_responses=True,
            socket_connect_timeout=settings.redis_socket_timeout_seconds,
        ) as redis:
            while True:
                try:
                    async with redis.pubsub() as pubsub:
                        await pubsub.subscribe(tracking_channel())
                        async for message in pubsub.listen():
                            if message["type"] == "subscribe":
                                for subscribers in self.orders.values():
                                    for sub in subscribers:
                                        sub.changed.set()
                            elif message["type"] == "message":
                                kind, _, value = message["data"].partition(":")
                                try:
                                    key = UUID(value)
                                except ValueError:
                                    continue
                                index = self.orders if kind == "order" else self.riders if kind == "rider" else {}
                                for sub in index.get(key, ()):
                                    sub.changed.set()
                except (RedisError, OSError, UnicodeError):
                    await asyncio.sleep(1)
