from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.exceptions import AppError
from app.modules import auth, dispatch, orders, payments, riders, support, tracking, users

app = FastAPI(title=settings.app_name, debug=settings.debug)

for module in (auth, users, orders, payments, riders, dispatch, tracking, support):
    app.include_router(module.router)


@app.exception_handler(AppError)
async def app_error_handler(request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
