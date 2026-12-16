# Author: Salman Malik
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from portops.config import get_settings
from portops.llm import ClaudeModel, ModelUnavailable
from portops.service import Conflict, NotAllowed, NotFound, Service, open_service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


class NewRequest(BaseModel):
    question: str = Field(min_length=3, max_length=2000)


class Decision(BaseModel):
    approve: bool
    reason: str = Field(default="", max_length=500)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    async with open_service(settings, ClaudeModel(settings)) as service:
        app.state.service = service
        yield


app = FastAPI(title="Portfolio Operations Agent", lifespan=lifespan)
bearer = HTTPBearer()


def get_service(request: Request) -> Service:
    return request.app.state.service


ServiceDep = Annotated[Service, Depends(get_service)]


async def current_user(
    service: ServiceDep, credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)]
) -> dict[str, Any]:
    user = await service.user_for_token(credentials.credentials)
    if not user:
        raise HTTPException(401, "Unknown token.")
    return user


UserDep = Annotated[dict[str, Any], Depends(current_user)]


def _error_handler(status: int) -> Any:
    def handle(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=status)

    return handle


for error, code in {NotFound: 404, NotAllowed: 403, Conflict: 409, ModelUnavailable: 502}.items():
    app.add_exception_handler(error, _error_handler(code))


async def visible_request(request_id: UUID, user: UserDep, service: ServiceDep) -> dict[str, Any]:
    found = await service.get(str(request_id))
    if user["role"] != "manager" and found["user_id"] != user["id"]:
        raise HTTPException(404, "No request with that id.")
    return found


@app.post("/requests", status_code=201)
async def create(body: NewRequest, user: UserDep, service: ServiceDep) -> dict[str, Any]:
    return await service.start(user, body.question)


@app.get("/requests/{request_id}")
async def read(found: Annotated[dict[str, Any], Depends(visible_request)]) -> dict[str, Any]:
    return found


@app.get("/requests/{request_id}/audit")
async def audit(
    found: Annotated[dict[str, Any], Depends(visible_request)], service: ServiceDep
) -> list[dict[str, Any]]:
    return await service.audit(str(found["id"]))


@app.post("/requests/{request_id}/retry")
async def retry(
    found: Annotated[dict[str, Any], Depends(visible_request)], service: ServiceDep
) -> dict[str, Any]:
    return await service.retry(str(found["id"]))


@app.get("/approvals")
async def approvals(user: UserDep, service: ServiceDep) -> list[dict[str, Any]]:
    if user["role"] != "manager":
        raise HTTPException(403, "Only managers can see pending changes.")
    return await service.pending()


@app.post("/approvals/{approval_id}")
async def decide(
    approval_id: UUID, body: Decision, user: UserDep, service: ServiceDep
) -> dict[str, Any]:
    return await service.decide(user, str(approval_id), body.approve, body.reason)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
