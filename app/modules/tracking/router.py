from contextlib import aclosing
from time import monotonic, time
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials
from jwt.exceptions import InvalidTokenError
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from app.core.auth import bearer_scheme
from app.core.config import settings
from app.core.exceptions import AppError, ServiceUnavailableError, UnauthorizedError
from app.core.security import decode_access_token
from app.modules.tracking.service import TERMINAL_STATUSES, TrackingSnapshot, load_snapshot

router = APIRouter(prefix="/api/orders", tags=["tracking"])


def tracking_frame(snapshot: TrackingSnapshot) -> bytes:
    return f"event: tracking\ndata: {snapshot.model_dump_json()}\n\n".encode()


class TrackingResponse(StreamingResponse):
    def __init__(self, body, hub, subscription, expires_at: int):
        super().__init__(body, media_type="text/event-stream", headers={
            "Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no",
        })
        self.hub = hub
        self.subscription = subscription
        self.expires_at = expires_at

    async def __call__(self, scope, receive, send):
        async def bounded_send(message):
            timeout = 10
            if message.get("body"):
                # Headers or socket backpressure can delay a frame past JWT expiry.
                remaining = self.expires_at - time()
                if remaining <= 0:
                    return
                timeout = min(timeout, remaining)
            with anyio.fail_after(timeout):
                await send(message)

        try:
            async with aclosing(self.body_iterator), anyio.create_task_group() as group:
                async def stream():
                    try:
                        await self.stream_response(bounded_send)
                    except (OSError, TimeoutError):
                        pass
                    finally:
                        group.cancel_scope.cancel()

                group.start_soon(stream)
                await self.listen_for_disconnect(receive)
                group.cancel_scope.cancel()
        finally:
            self.hub.unsubscribe(self.subscription)


@router.get("/{order_id}/track", response_class=StreamingResponse, responses={
    200: {"content": {"text/event-stream": {}}},
})
async def track_order(
    order_id: UUID,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
):
    if credentials is None:
        raise UnauthorizedError("Not authenticated")
    try:
        claims = decode_access_token(credentials.credentials)
        customer_id = UUID(claims["sub"])
        expires_at = claims["exp"]
        if type(expires_at) is not int or expires_at <= time():
            raise ValueError
    except (InvalidTokenError, KeyError, TypeError, ValueError, OverflowError):
        raise UnauthorizedError("Invalid or expired token") from None

    hub = request.app.state.tracking_hub
    subscription = hub.subscribe(order_id)
    try:
        try:
            first = await run_in_threadpool(load_snapshot, order_id, customer_id)
        except SQLAlchemyError:
            raise ServiceUnavailableError("Tracking state temporarily unavailable") from None
        if expires_at <= time():
            raise UnauthorizedError("Invalid or expired token")
    except BaseException:
        hub.unsubscribe(subscription)
        raise

    async def events():
        if expires_at <= time():
            return
        previous = tracking_frame(first)
        hub.bind_rider(subscription, first.rider_id)
        yield previous
        if first.status in TERMINAL_STATUSES:
            return
        refresh_at = monotonic() + settings.tracking_refresh_seconds
        heartbeat_at = monotonic() + settings.tracking_heartbeat_seconds
        while (remaining := expires_at - time()) > 0:
            now = monotonic()
            with anyio.move_on_after(max(0, min(refresh_at - now, heartbeat_at - now, remaining))):
                await subscription.changed.wait()
            if expires_at <= time():
                return
            now = monotonic()
            if subscription.changed.is_set() or now >= refresh_at:
                # Clear before reading so notifications during I/O trigger another read.
                subscription.changed.clear()
                try:
                    snapshot = await run_in_threadpool(load_snapshot, order_id, customer_id)
                except AppError:
                    return
                except SQLAlchemyError:
                    if expires_at > time():
                        yield b'event: tracking_error\ndata: {"code":"state_unavailable"}\n\n'
                    return
                if expires_at <= time():
                    return
                hub.bind_rider(subscription, snapshot.rider_id)
                frame = tracking_frame(snapshot)
                refresh_at = monotonic() + settings.tracking_refresh_seconds
                if frame != previous:
                    previous = frame
                    yield frame
                    heartbeat_at = monotonic() + settings.tracking_heartbeat_seconds
                if snapshot.status in TERMINAL_STATUSES:
                    return
            if monotonic() >= heartbeat_at and expires_at > time():
                yield b": heartbeat\n\n"
                heartbeat_at = monotonic() + settings.tracking_heartbeat_seconds

    return TrackingResponse(events(), hub, subscription, expires_at)
