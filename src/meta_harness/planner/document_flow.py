"""What follows the end of a stage of a goal's document, and the routes that end one.

    GET  /v1/goals/{id}/document-review          the document's review as the goal's page shows it, with its story
    POST /v1/goals/{id}/document-review          Review again: Muxxy reads the document where it lives and reviews it
    POST /v1/goals/{id}/document-review/accept   Accept as it is: the goal goes on with the findings left open
    POST /v1/goals/{id}/document-review/answers  one question's answer: the document's next fix writes it in
    POST /v1/goals/{id}/document-improve         Improve the document, or Improve again: Muxxy fixes the document in a
                                                 pull request, from the goal's newest review

A spec goal reviews its document (document_review.py) and improves it in a pull request when its review leaves a fix
(document_improve.py). Neither stage decides what comes after it: this module does, in one place, and every move is
goal_types.advance. When a stage ends, the goal

- moves to improve, when its review leaves a fix and it stops after a stage past review (`review_ended`);
- goes back to review once its fix merged (`improve_turn`), or on its owner's Review again (`back_to_review`);
- stops at the stage it stops after, keeping how that stage ended, or moves on to its plan (`ended`);
- runs on to the later stop its owner picks, once it stopped after one: Improve this document, Plan this document,
  Plan and build this document (`next_stage`).

The turns and these routes take what they need from the planner as one record (stage_deps.Deps). Every read of the
document is told to the improve stage once the routes are added (`register`, document_improve.was_read).
"""

from meta_harness import spoken
import asyncio
from collections.abc import Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import access_levels, errors, passes, said
from meta_harness.planner import document_fix, document_improve, document_lives, document_review, goal_types
from meta_harness.planner import document_questions, document_story, review_run
from meta_harness.planner.stage_deps import Deps


# Why a spoken conversation answers no question of a document's review.
ANSWER_UNSPOKEN = spoken.Unspoken(
    "A question is picked by its finding's id and its answer by a number, which no one says. Answer it with the "
    "buttons on the goal's page."
)


class Answer(BaseModel):
    """A person's answer to one question of a document's review: one of its options, by its number from 1, or their
    own words."""

    finding: str = Field(min_length=1, max_length=64)
    option: int | None = None
    words: str = Field(default="", max_length=4000)


async def ended(goal_id: str, how: str, who: str, deps: Deps) -> dict | None:
    """The review and improve stages are over for the goal (how: REVIEWED when its review passed, ACCEPTED when its
    owner accepted it, UNREVIEWED when they accepted it with no review that ran): one that stops after its review or
    its improvement pauses there, keeping how it ended, and any other moves on to its plan. A goal that stops after
    Improve, whose review passed after a fix of it merged, ends IMPROVED. Returns the goal, or None when it is no
    longer reviewing, or another pass moved it first."""

    def stop_or_move() -> dict | None:
        goal = deps.load(goal_id)
        if goal.get("status") != goal_types.REVIEWING:
            return None
        stop = goal_types.stop_of(goal)
        if stop not in goal_types.KEPT_STAGES:
            return goal_types.advance(goal, goal_types.PLAN, who, deps.events)
        ending = how
        if how == goal_types.REVIEWED and stop == goal_types.IMPROVE and document_fix.landed(goal_id):
            ending = goal_types.IMPROVED
        left_open = (
            len(document_review.still_blocking(document_review.rows(goal_id))) if how == goal_types.ACCEPTED else 0
        )
        return goal_types.advance(goal, goal_types.STOP, who, deps.events, ending, left_open)

    return await asyncio.to_thread(stop_or_move)


async def review_turn(goal: dict, deps: Deps) -> bool:
    """A goal's turn in its review stage (document_review.turn), and what follows a review that ended
    (`review_ended`). Returns whether another stage's turn follows in this pass: never, from review."""
    told = await document_review.turn(goal, deps.tasks, deps.events, deps.tracker(goal), deps.load, deps.failures)
    if told is not None:
        await review_ended(*told, deps)
    return False


async def review_ended(goal: dict, stands: str, deps: Deps) -> None:
    """What follows a review of the goal's document that ended (stands: BLOCKED or PASSED). A document that could not
    be read after its fix merged waits on its owner with why (document_review.asks), and the goal never goes on from
    the review before the fix. A review that leaves a fix moves the goal to improve and files the fix
    (document_improve.due), and so does a person's answer to one of its questions, which runs again a fix that ended
    without landing: that fix is theirs. A review that passed ends the stage (`ended`). One that blocks waits on its
    owner."""
    found = await asyncio.to_thread(document_review.rows, goal["id"])
    if await asyncio.to_thread(document_fix.unread, goal["id"], found):
        return
    if await asyncio.to_thread(document_improve.due, goal, stands == review_run.BLOCKED):
        who = await asyncio.to_thread(document_questions.answerer, goal["id"]) or review_run.PLANNER
        moved = await asyncio.to_thread(goal_types.advance, goal, goal_types.IMPROVE, who, deps.events)
        if moved is not None:
            await document_improve.start(moved, deps.tracker(moved), deps.tasks, deps.events, who)
        return
    if stands == review_run.PASSED:
        await ended(goal["id"], goal_types.REVIEWED, review_run.PLANNER, deps)


async def improve_turn(goal: dict, deps: Deps) -> bool:
    """A goal's turn in its improve stage (document_improve.turn). Once its fix merged, the goal goes back to review.
    Returns whether it did, for its review's turn to follow in this pass."""

    async def back() -> bool:
        moved = await asyncio.to_thread(goal_types.advance, goal, goal_types.REVIEW, review_run.PLANNER, deps.events)
        return moved is not None

    return await document_improve.turn(goal, deps.tasks, deps.events, deps.tracker(goal), back)


async def improve(goal: dict, who: str, deps: Deps) -> None:
    """Runs the improve stage of a goal just moved into it (document_improve.start). A review that leaves nothing to
    fix ends the stage at once, as the review left the document (document_review.how_left)."""
    if await document_improve.start(goal, deps.tracker(goal), deps.tasks, deps.events, who):
        return
    how = await asyncio.to_thread(document_review.how_left, goal["id"])
    await ended(goal["id"], how, who, deps)


async def back_to_review(goal: dict, who: str, deps: Deps) -> dict:
    """A goal in its improve stage goes back to review on its owner's Review again, leaving the fix that ended
    (document_improve.leave). A fix still under way is not left: its pull request decides first."""
    if goal_types.stage_of(goal) != goal_types.IMPROVE:
        return goal
    if why := await asyncio.to_thread(document_improve.under_way, goal["id"]):
        raise errors.NotNow(why)
    await document_improve.leave(goal, deps.tracker(goal), deps.tasks, deps.events, who, accepted=False)
    moved = await asyncio.to_thread(goal_types.advance, goal, goal_types.REVIEW, who, deps.events)
    if moved is None:
        raise errors.NotNow(said.MOVED_ON)
    return moved


async def next_stage(goal: dict, who: str, deps: Deps, stop: str | None = None) -> dict | None:
    """The button of a later stop of a goal that stopped after a stage of its document (goal_types.later_stops), from
    Resume. stop: the stop its owner picked, else its next stage (goal_types.next_stage). Improve this document moves
    its stop and its stage on to improve and fixes the document (`improve`), and it stops again once the document is
    improved. Plan this document moves them on to plan and starts its planning run, and approving its plan stops it
    again, "Planned", until Build this plan. Plan and build this document moves its stage to plan and its stop to
    build, so approving its plan builds it. Returns the goal as served, or None for a goal whose next stage is no
    document's: Build this plan is the plan's.

    Raises:
        errors.NotNow: The stop is not one the goal offers now: another person or pass moved it first.
    """
    after = goal_types.next_stage(goal)
    if after not in (goal_types.IMPROVE, goal_types.PLAN):
        return None
    stop = stop or after
    if stop not in goal_types.later_stops(goal):
        raise errors.NotNow(said.MOVED_ON)
    to = goal_types.IMPROVE if stop == goal_types.IMPROVE else goal_types.PLAN
    moved = await asyncio.to_thread(goal_types.advance, goal, to, who, deps.events, stop=stop)
    if moved is None:
        raise errors.NotNow(said.MOVED_ON)
    if to == goal_types.IMPROVE:
        await improve(moved, who, deps)
    else:
        await deps.planned(moved, who)
    return goal_types.as_served(await asyncio.to_thread(deps.load, goal["id"]))


def register(app: FastAPI, operator: Callable[..., str], deps: Deps) -> None:
    """Adds the routes, and has every read of a goal's document settle what its merged fix applied
    (document_improve.was_read), whichever stage or route reads it."""
    document_lives.on_read(document_improve.was_read)

    def reviewing(goal_id: str) -> dict:
        """The reviewing goal, for whoever is asking to change it: every route that takes it moves its review on."""
        goal = deps.load(goal_id, access_levels.CHANGE)
        if goal.get("status") != goal_types.REVIEWING:
            raise errors.NotNow(said.NOT_REVIEWING)
        return goal

    def page(goal_id: str) -> dict:
        """The goal's document review and its story, as the goal's page reads both."""
        return {"review": document_review.current(goal_id), "story": document_story.of(goal_id, deps.tasks)}

    @app.get(
        "/v1/goals/{goal_id}/document-review",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Shows a goal's document review with each finding.",
                (
                    "show the document review for {goal}",
                    "what did the document review find on {goal}",
                    "read the review of {goal}'s document",
                ),
                takes={"goal_id": spoken.Input.goal()},
            )
        ),
    )
    def document_review_read(goal_id: str, who: str = Depends(operator)) -> dict:
        """The goal's document review, with every finding, as its page shows it, and what the document went through:
        each review, what it found and what Muxxy did about it (document_story.of)."""
        deps.load(goal_id)
        return page(goal_id)

    @app.post("/v1/goals/{goal_id}/document-review/answers", openapi_extra=spoken.route(ANSWER_UNSPOKEN))
    async def answer_question(goal_id: str, body: Answer, who: str = Depends(operator)) -> dict:
        """A person's answer to one open question of the goal's document (document_questions.answer), whatever stage the
        goal stops after. It is recorded while no turn of the goal runs, so a fix never starts without an answer that
        was taken. The goal's turn runs at once after, so the fix that writes the answer into the document starts now
        (`review_ended`). Returns what the review's own read returns, with the answer on its finding."""

        def take() -> dict:
            goal = reviewing(goal_id)
            if goal_types.stage_of(goal) == goal_types.IMPROVE:
                raise errors.NotNow(document_improve.under_way(goal_id) or said.ANSWER_AFTER_FIX)
            if review_run.standing(document_review.rows(goal_id)) == review_run.RUNNING:
                raise errors.NotNow(said.DOCUMENT_REVIEW_RUNNING)
            document_questions.answer(goal_id, body.finding, body.option, body.words, who, deps.events)
            return goal

        async with deps.held(goal_id):
            goal = await asyncio.to_thread(take)
        passes.once("turn of an answered document", deps.turn(goal))
        return await asyncio.to_thread(page, goal_id)

    @app.post(
        "/v1/goals/{goal_id}/document-review",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Reviews the goal's document again.",
                (
                    "review the document again for {goal}",
                    "review {goal}'s document again",
                    "run the document review again on {goal}",
                ),
                takes={"goal_id": spoken.Input.goal()},
            )
        ),
    )
    async def review_again(goal_id: str, who: str = Depends(operator)) -> dict:
        """Review again: Muxxy reads the document where it lives and reviews it, however many reviews it has had. A
        version whose review finished is reviewed again as its next round (Document.may_review). A goal whose fix
        of its document ended without landing goes back to review."""
        goal = await asyncio.to_thread(reviewing, goal_id)
        goal = await back_to_review(goal, who, deps)
        try:
            started = await document_review.start(goal, deps.tasks, deps.events, deps.tracker(goal), asked_by=who)
        except review_run.ReviewError as err:
            raise errors.NotNow(str(err)) from err
        if started is None:
            raise errors.NotNow(said.DOCUMENT_REVIEW_RUNNING)
        return {"review": await asyncio.to_thread(document_review.current, goal_id)}

    @app.post(
        "/v1/goals/{goal_id}/document-review/accept",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Accepts the document as it is, with its open findings, and lets the goal go on.",
                (
                    "accept the document for {goal}",
                    "accept {goal}'s document as it is",
                    "go on with {goal}'s document",
                ),
                takes={"goal_id": spoken.Input.goal()},
            )
        ),
    )
    async def accept(goal_id: str, who: str = Depends(operator)) -> dict:
        """Accept as it is: the review's open findings stay open, and the goal goes on, leaving a fix of its document
        that ended without landing. One that stops after its review or its improvement ends "Accepted with N open
        findings", or "Accepted without a review" when no review ran; any other is planned, with the findings in its
        plan prompt. The document is read first, so the findings a merged fix applied read as revised before the
        ones left open are counted, and the count the goal keeps and the event records is the one its plan reads."""
        goal = await asyncio.to_thread(reviewing, goal_id)
        found = await asyncio.to_thread(document_review.rows, goal_id)
        if goal_types.stage_of(goal) == goal_types.IMPROVE:
            if why := await asyncio.to_thread(document_improve.under_way, goal_id):
                raise errors.NotNow(why)
            await document_improve.leave(goal, deps.tracker(goal), deps.tasks, deps.events, who, accepted=True)
        elif review_run.standing(found) == review_run.RUNNING:
            raise errors.NotNow(said.DOCUMENT_REVIEW_RUNNING)
        elif await asyncio.to_thread(document_review.asks, goal) is None:
            raise errors.NotNow(said.NOTHING_TO_ACCEPT)
        try:
            await document_lives.read(goal, deps.tracker(goal), who, deps.events)
        except document_lives.Unreadable:
            # The findings stay open: the plan reads the saved copy, and its read tries again.
            pass
        # Read again after the document's read, which may have revised what a merged fix applied.
        found = await asyncio.to_thread(document_review.rows, goal_id)
        left_open = len(document_review.still_blocking(found))
        how = goal_types.ACCEPTED if document_review.reviewed(found) else goal_types.UNREVIEWED
        moved = await ended(goal_id, how, who, deps)
        if moved is None:
            raise errors.NotNow(said.NOT_REVIEWING)
        deps.events.emit(
            "document_review_accepted",
            {"goal_id": goal_id, "open": left_open},
            actor=who,
            tags={"goal_id": goal_id},
        )
        if moved.get("status") == "planning":
            await deps.planned(moved, who)
        return await deps.served(goal_id)

    @app.post(
        "/v1/goals/{goal_id}/document-improve",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Has Muxxy improve the goal's document to fix what the review found.",
                (
                    "improve the document for {goal}",
                    "fix {goal}'s document",
                    "improve {goal}'s document",
                ),
                takes={"goal_id": spoken.Input.goal()},
            )
        ),
    )
    async def improve_route(goal_id: str, who: str = Depends(operator)) -> dict:
        """Improve the document, on a review that blocks and waits on its owner with no fix of its own yet
        (document_improve.improvable), and Improve again, after a fix that ended without landing: Muxxy fixes the
        document in a pull request from the goal's newest review. On a goal that stops after its review, the stop moves
        on to Improve, as Improve this document does (goal_types.advance)."""
        goal = await asyncio.to_thread(reviewing, goal_id)
        if goal_types.stage_of(goal) == goal_types.REVIEW:
            if not await asyncio.to_thread(document_improve.improvable, goal):
                raise errors.NotNow(await asyncio.to_thread(document_improve.not_improvable, goal_id))
            moved = await asyncio.to_thread(goal_types.advance, goal, goal_types.IMPROVE, who, deps.events)
            if moved is None:
                raise errors.NotNow(said.MOVED_ON)
            goal = moved
        elif why := await asyncio.to_thread(document_improve.under_way, goal_id):
            raise errors.NotNow(why)
        await improve(goal, who, deps)
        return await deps.served(goal_id)
