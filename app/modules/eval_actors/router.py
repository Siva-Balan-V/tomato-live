from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.dependencies import get_db
from app.modules.eval_actors.schemas import ActorRequest, Actors
from app.modules.eval_actors.service import provision_actors


class EvalActorsRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def gated_handler(request: Request) -> Response:
            # Check the flag before parsing the request or opening a database session.
            if not settings.enable_eval_actors:
                raise HTTPException(status_code=404, detail="Not Found")
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Do not echo raw inputs (including non-finite JSON numbers) in errors.
                errors = [{key: err[key] for key in ("type", "loc", "msg")} for err in exc.errors()]
                return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})

        return gated_handler


router = APIRouter(prefix="/api/eval", tags=["evaluation"], route_class=EvalActorsRoute)


@router.post("/actors", responses={404: {"description": "Evaluation actor provisioning is disabled"}})
def create_actors(payload: ActorRequest, response: Response, db: Session = Depends(get_db)) -> Actors:
    """Provision evaluation-only actors. The returned bearer tokens use the normal token lifetime.

    Restaurants are located at `near` (to six decimals) and have an orderable menu item.
    Riders start available but have no seeded location. Send and repeat fresh
    `POST /api/riders/{id}/location` pings using the stored pickup coordinates
    (available from `GET /api/restaurants/{id}`) before expecting dispatch offers.
    """
    response.headers["Cache-Control"] = "no-store"
    return provision_actors(db, payload)
