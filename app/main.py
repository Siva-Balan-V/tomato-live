from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.exceptions import AppError
from app.core.readiness import check_postgresql, check_redis
from app.core.redis import close_redis_client
from app.modules import auth, dispatch, orders, payments, riders, restaurants, support, tracking, users
from app.modules.eval_actors.router import router as eval_actors_router
from app.modules.tracking.hub import TrackingHub


@asynccontextmanager
async def lifespan(_app: FastAPI):
    hub = TrackingHub()
    _app.state.tracking_hub = hub
    hub.start()
    try:
        yield
    finally:
        await hub.close()
        close_redis_client()


app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)

for module in (auth, users, orders, payments, riders, dispatch, tracking, support):
    app.include_router(module.router)

app.include_router(restaurants.router)
app.include_router(restaurants.admin_router)
app.include_router(riders.admin_router)
app.include_router(eval_actors_router)


@app.exception_handler(AppError)
async def app_error_handler(request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> JSONResponse:
    services = {
        "postgresql": "healthy" if check_postgresql() else "unhealthy",
        "redis": "healthy" if check_redis() else "unhealthy",
    }
    is_ready = all(status == "healthy" for status in services.values())
    return JSONResponse(
        status_code=200 if is_ready else 503,
        content={"status": "ready" if is_ready else "not_ready", "services": services},
    )
