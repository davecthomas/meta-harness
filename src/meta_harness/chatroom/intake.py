"""The worker can ask about a run or send one note. Neither answer contains room data."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import inbound, owners, passes
from meta_harness.chatroom import jobs, notes
from meta_harness.work import Work

Identifier = Annotated[str, Field(min_length=1, max_length=300)]


class Attempt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    task_id: Identifier
    run_id: Identifier


class Offer(Attempt):
    repo: Identifier


class Note(Attempt):
    start_event_id: Identifier
    generation: int = Field(ge=0, le=2**63 - 1)
    text: str = Field(min_length=1, max_length=300)


async def offer(body: Offer) -> dict:
    with Work.for_deployment("Chatroom offer").run():
        result = await notes.offer(body.task_id, body.run_id, body.repo)
        if result:
            passes.once("show Chatroom task", jobs.resume(result["start_event_id"], replies=False))
        return result


async def receive(body: Note) -> Response:
    with Work.for_deployment("Chatroom note").run():
        if await notes.receive(**body.model_dump()):
            passes.once("read Chatroom note", jobs.resume(body.start_event_id))
    return Response(status_code=204)


def routes(caller: Callable) -> APIRouter:
    def worker(who: inbound.Caller = Depends(caller)) -> None:
        if not who.service or who.from_browser or owners.asking() is not None:
            raise inbound.NotAllowed("Only a worker can send a note.")

    router = APIRouter(prefix="/v1/chatroom", dependencies=[Depends(worker)])
    router.post("/offer")(offer)
    router.post("/notes", status_code=204)(receive)
    return router
