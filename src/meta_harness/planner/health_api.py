"""The Health page's calls: each problem the services logged, and what a sysadmin decides on its row.

    GET  /v1/sysadmin/health                          every problem of the last week, in the page's order, and
                                                      apart those kept quiet for a sysadmin's choice
    GET  /v1/sysadmin/health/events                   how Muxxy's own events are doing, and each pass of the
                                                      planner (health/event_checks.py)
    GET  /v1/sysadmin/health-brief                    what is wrong with Muxxy and how far its fix is, for someone
                                                      who reads no problem (health/brief.py)
    POST /v1/sysadmin/health/{signature}/dismiss      dismiss it for a day, a week or for good, with a reason
    POST /v1/sysadmin/health/{signature}/undismiss    undo its dismissal
    POST /v1/sysadmin/health/{signature}/file         file it as an issue, or link it to the open issue that
                                                      already holds its signature (health/filing.py)
    POST /v1/sysadmin/health/{signature}/send         send a filed problem that waits for a sysadmin to the
                                                      Self-healing system goal: its issue gets System health's label,
                                                      and that goal works on it again (store.send)
    PUT  /v1/sysadmin/health/{signature}/kind         set its kind, which every sweep keeps for the signature, or
                                                      give it back to the rules with none

The problems are the deployment's: a sysadmin reads and changes them, and a Muxxy dev reads them to steer the goals
that fix them (access_levels.HEALTH). Everyone reads the brief (access_levels.HEALTH_BRIEF). The edge holds each route
to the access table, and so does the planner's app (auth.held_to_table).
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Query
from pydantic import ConfigDict, Field

from meta_harness.work import Work
from meta_harness import db, outbound, outside, spoken
from meta_harness.health import (
    ask_audit,
    authorization,
    brief,
    causes,
    destination,
    dispatch,
    event_checks,
    filing,
    moves,
    presentation,
    rules,
    selection,
    store,
    verifying,
)
from meta_harness.health import settings as health_settings
from meta_harness.planner import actions, aside_api, self_healing
from meta_harness.tasks.client import TaskApiError
from meta_harness import errors
from meta_harness import inbound

log = logging.getLogger("meta_harness.planner")


class Dismissal(selection.Command):
    # The page sends `for`; a spoken call sends `held_for`, the name the route's input is checked by.
    model_config = ConfigDict(populate_by_name=True)

    held_for: str = Field(alias="for")
    reason: str = ""


class KindChoice(selection.Command):
    # None gives the problem's kind back to the rules.
    kind: str | None = None


def _settings() -> tuple[rules.Lines, bool, str]:
    """The sysadmin's lines, whether suggestions are on, and the repo a problem's code is in. The shipped ones
    when the settings cannot be read, which Needs you already names."""
    try:
        settings = health_settings.current()
    except Exception as err:  # noqa: BLE001 - the page still lists the problems
        log.warning(
            "the Health page read the shipped System health settings: %s",
            err,
            extra={"problem": "setup", "fix_at": "config:system_health"},
        )
        return rules.Lines(), True, ""
    return settings.lines, settings.suggestions, settings.repo


def _outage() -> Callable[[dict], bool]:
    """Whether an outside system's outage is behind a problem, as the sweep judges it (actions.waits_out)."""
    try:
        systems = outside.health_now()
    except Exception as err:  # noqa: BLE001 - judged with no outage behind it; the next sweep reads again
        log.warning("the Health page could not read outside systems' health: %s", err, extra={"problem": "defect"})
        systems = None
    return lambda problem: actions.waits_out(problem, systems)


def _filing() -> tuple[str, str]:
    """How filing is done now (filing.mode), and why System health is off when it is, as the page's one sentence
    beside its button to the settings (settings.stopped); empty otherwise."""
    try:
        settings = health_settings.current()
    except Exception as err:  # noqa: BLE001 - nothing is filed while the settings cannot be read
        return filing.OFF, f"Muxxy files no issues until the System health settings can be read: {err}."
    return filing.mode(settings), health_settings.stopped(settings)


# Ended tasks the Self-healing system goal's retry sends back to work: a closed task was not left by a failure.
RETRIED = ("failed", "canceled")


def _retry_ended(tasks: Any, ref: str, who: str) -> tuple[str, list[str]]:
    """Sends the issue's ended tasks back to work when the Self-healing system goal holds it and every task of it
    ended without a merged change: through the Task API, as the sysadmin pressing Retry on each would
    (aside_api.restart). Returns the goal that watches System health's label ("" when none does) and the tasks sent
    back.

    Raises:
        TaskApiError: The Task API refused a task or did not answer.
        errors.NotNow: A task has nothing of its own to try.
    """
    watching = self_healing.watching()
    if watching is None:
        return "", []
    found = verifying.work_on(ref)
    if found.goal != watching["id"] or not found.ended:
        return watching["id"], []
    retried = []
    for task_id, status in found.tasks:
        if status in RETRIED:
            task = tasks.get(task_id)
            with Work.for_deployment("the repair a sysadmin sent back").run():
                dispatch.sent_retry(task, ref)
            aside_api.restart(tasks, task, who)
            retried.append(task_id)
    return watching["id"], retried


ASSIGNEE_SPOKEN = spoken.Spoken(
    "Says who System health files its issues to now.",
    ("who does system health file issues to", "who gets the health issues", "who is the system health assignee"),
)

PREVIEW_SPOKEN = spoken.Spoken(
    "Shows which of this week's defects the given lines would make high, and saves nothing.",
    ("preview the health defect lines", "which defects would become high", "try the system health lines"),
    takes={"per_day": spoken.Input.number(), "spread": spoken.Input.number(), "hours": spoken.Input.number()},
)

HEALTH_SPOKEN = spoken.Spoken(
    "Lists the problems System health found in the last week, and the ones kept quiet.",
    (
        "what problems does system health show",
        "list the health problems",
        "what is wrong with muxxy right now",
        "show the system health page",
    ),
)

BRIEF_SPOKEN = spoken.Spoken(
    "Says how many problems of each kind Muxxy has, in which service and how far each fix is.",
    (
        "give me the health brief",
        "how bad are muxxy's problems",
        "how many problems are there",
        "brief me on system health",
    ),
)

EVENTS_SPOKEN = spoken.Spoken(
    "Says whether Muxxy's own events arrive, whether any was lost and what each pass of the planner did.",
    (
        "are muxxy's events arriving",
        "check the health of events",
        "was any event lost",
        "how are the planner passes doing",
    ),
)

FILE_SPOKEN = spoken.Spoken(
    "Files a System health problem as an issue, or links it to the open issue that already holds it.",
    ("file an issue for the problem", "file the health problem as an issue", "open an issue for the problem"),
    takes={"signature": spoken.Input.words()},
    at_once=True,
)

SEND_SPOKEN = spoken.Spoken(
    "Sends a filed problem that waits for a sysadmin to the Self-healing system goal.",
    (
        "send the problem to the self-healing goal",
        "hand the problem to self-healing",
        "let self-healing take the problem",
    ),
    takes={"signature": spoken.Input.words()},
)

DISMISS_SPOKEN = spoken.Spoken(
    "Dismisses a System health problem for a day, a week or for good, with a reason.",
    ("dismiss the health problem", "hide the problem for a while", "stop showing the problem"),
    takes={
        "signature": spoken.Input.words(),
        "held_for": spoken.Input.choice(
            spoken.Choice(("day", "a day"), "day"),
            spoken.Choice(("week", "a week"), "week"),
            spoken.Choice(("good", "forever"), "good"),
        ),
        "reason": spoken.Input.words(),
    },
)

UNDISMISS_SPOKEN = spoken.Spoken(
    "Brings a dismissed System health problem back.",
    ("undo the dismissal of the problem", "bring the problem back", "show the dismissed problem again"),
    takes={"signature": spoken.Input.words()},
)

KIND_SPOKEN = spoken.Spoken(
    "Sets the kind of a System health problem.",
    ("set the kind of the problem", "change the problem's kind", "make the problem a defect"),
    takes={
        "signature": spoken.Input.words(),
        "kind": spoken.Input.choice(*(spoken.Choice((v,), v) for v in rules.KINDS)),
    },
)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    tracker: Any = None,
    events: Any = None,
    tasks: Any = None,
    apps: Any = None,
) -> None:
    """Adds the Health page's routes, which the access table holds (access_levels.HEALTH).
    tracker and events: what File issue and Send to the self-healing goal write to and record on. tasks: the Task
    API, which a send asks to retry the Self-healing system goal's ended task. apps: the deployment's GitHub Apps,
    whose own pages a card's button opens; None leaves the button on the general page."""

    def _app_pages() -> dict[str, str]:
        # A route that works in a thread has no event loop of its own: the read runs in one made for it.
        return destination.app_pages(lambda: asyncio.run(apps.pages())) if apps is not None else {}

    @app.get("/v1/sysadmin/health-assignee", openapi_extra=spoken.route(ASSIGNEE_SPOKEN))
    def assignee(who: str = Depends(operator)) -> dict:
        """Who System health's issues go to now, for the settings page: the account, and whether it is the
        sysadmin's own, matched by email while none is picked. An empty account means none is picked and none
        matched."""
        try:
            settings = health_settings.current()
        except Exception as err:  # noqa: BLE001 - the page then shows the saved setting alone
            raise inbound.NotReady(f"the System health settings could not be read: {err}. Reload the page") from err
        return {"account": settings.assignee, "matched": settings.assignee_matched}

    @app.get("/v1/sysadmin/health-preview", openapi_extra=spoken.route(PREVIEW_SPOKEN))
    def preview(
        per_day: int = Query(ge=1, le=1_000_000),
        spread: int = Query(ge=1, le=1_000_000),
        hours: int = Query(ge=1, le=1_000_000),
        who: str = Depends(operator),
    ) -> dict:
        """Which of the week's defects these lines for a high defect would make high, saving nothing: the
        settings page shows it while the lines are edited."""
        with app.state.pool.connection() as conn:
            return presentation.preview(conn, rules.Lines(per_day=per_day, spread=spread, hours=hours))

    @app.get("/v1/sysadmin/health", openapi_extra=spoken.route(HEALTH_SPOKEN))
    def health(who: str = Depends(operator)) -> dict:
        """Every problem of the last week, by kind, defect first, high before normal, with the buttons its row
        offers. repo: where its code is, for a link to the line; label: the one each filed issue carries; kinds and
        dismiss_for: what the row's choices are picked from."""
        _, suggestions, repo = _settings()
        how, off_because = _filing()
        # Read as the deployment, past each user's row rules: a problem names whichever user's goal or task it
        # was logged for, and the sysadmin finds it by their titles.
        with Work.for_deployment("the problems System health lists").run():
            with app.state.pool.connection() as conn:
                found, quiet = presentation.page(conn)
                fixes = moves.record(conn)
            titles = filing.titles(
                sorted({n for p in (*found, *quiet) for n in (*p["tasks"], *p["goals"])}), with_names=True
            )
        # The GitHub App's own page is asked for only when a card's button goes there.
        to_app = any(str(p.get("fix_at") or "").startswith(destination.APP) for p in (*found, *quiet))
        pages = _app_pages() if to_app else {}
        for problem in (*found, *quiet):
            if "freshness" in problem:
                if problem["attention"] and problem["decision_action"] == "settings":
                    destination.apply(problem, problem.get("fix_at"), pages)
                continue
            store.final(problem, how)
            # The buttons best first, with the recommended one and why (health/moves.py).
            moves.rank(problem, fixes)
            # A setup problem whose log call named where it is fixed gets a button there, first (health/destination.py).
            destination.apply(problem, problem.get("fix_at"), pages)
        return {
            # One card for each cause: the lines that logged one missing permission, one setting or one system
            # that did not answer share a card (health/causes.py).
            "problems": causes.grouped(found),
            "quiet": causes.grouped(quiet),
            "repo": repo,
            # The label of each issue System health files, unless a sysadmin decides on its fix: no setting holds it,
            # so the settings page shows it from here (settings.LABEL).
            "label": health_settings.LABEL,
            "suggestions": suggestions,
            "kinds": list(rules.KINDS),
            "dismiss_for": list(rules.DISMISS_FOR),
            # How suggested defects are filed (ask, automatic or off), and why filing is off when it is.
            "filing": {"mode": how, "off_because": off_because},
            # The title of each task and goal a problem names, by its id, with a task's short name after its title:
            # what the page's search finds a problem by.
            "titles": titles,
            # Why summaries wait, and the configuration kind that lifts it; empty when none waits (health/summary.py).
            "summaries_wait": _summaries_wait(),
        }

    @app.get("/v1/sysadmin/health-brief", openapi_extra=spoken.route(BRIEF_SPOKEN))
    def in_brief(who: str = Depends(operator)) -> dict:
        """What is wrong with Muxxy and how far its fix is: how many problems of each kind, in which service and in
        which state. It holds no line that was logged and names no goal, task, repo or person."""
        # Read as the deployment, past each user's row rules: only what brief.lines keeps of a problem is served.
        with Work.for_deployment("the brief of Muxxy's problems").run(), app.state.pool.connection() as conn:
            return brief.read(conn)

    @app.get("/v1/sysadmin/health/events", openapi_extra=spoken.route(EVENTS_SPOKEN))
    def events_part(who: str = Depends(operator)) -> dict:
        """Whether events arrive, whether any was lost and whether each change had one, with the newest problem of
        each that is not so, and what each pass of the planner did."""
        with db.session(Work.for_deployment("the checks of Muxxy's own events"), autocommit=True) as conn:
            return event_checks.read(conn)

    @app.post("/v1/sysadmin/health/{signature}/file", openapi_extra=spoken.route(FILE_SPOKEN))
    async def file_issue(signature: str, body: selection.Command | None = None, who: str = Depends(operator)) -> dict:
        """Files the problem as an issue in the System health settings' tracker, or links it to the open issue
        that already holds its signature, with a comment carrying the new counts."""
        try:
            signature = await asyncio.to_thread(_current, signature, body, "file")
            with authorization.selected(body):
                filed = await filing.file(signature, tracker, events, who)
        except errors.NotNow:
            raise
        except store.NotFound:
            raise errors.NotThere(_gone(signature)) from None
        except outbound.Blocked as err:
            raise errors.YoursToFix(f"{err}. Nothing was filed") from None
        except filing.FilingError as err:
            raise errors.OutsideError(str(err)) from None
        except Exception as err:  # noqa: BLE001 - every failure answers with what to do
            log.error(
                "File issue failed for problem %s: %s: %s", signature, type(err).__name__, err,
                extra={"problem": "defect"},
            )  # fmt: skip
            raise errors.Fault(
                "Muxxy could not file the problem. The planner's log says why. Try File issue again later"
            ) from None
        return {"signature": signature, "state": rules.FILED, **filed}

    @app.post("/v1/sysadmin/health/{signature}/send", openapi_extra=spoken.route(SEND_SPOKEN))
    async def send(signature: str, body: selection.Command | None = None, who: str = Depends(operator)) -> dict:
        """Sends a filed problem that waits for a sysadmin to the Self-healing system goal: the row stops holding it
        (store.send), the goal's ended task on its issue goes back to work, and the issue gets System health's
        label. goal_id: the goal that watches the label, "" when none does, so the page opens New goal with the
        Self-healing system card picked."""
        with authorization.selected(body):
            permit = await asyncio.to_thread(authorization.obtain, signature, "send", manual=True)
        with authorization.working(permit):
            return await send_selected(signature, body, who)

    async def send_selected(signature: str, body: selection.Command | None, who: str) -> dict:
        try:
            signature = await asyncio.to_thread(_current, signature, body, "send")
            if why := await asyncio.to_thread(_refusal):
                raise errors.NotNow(why)
            # The issue goes back into the goal before the press is saved: a failed take-back leaves the hold, and
            # the card still offers Send.
            before = await asyncio.to_thread(_sendable, signature)
            await authorization.before()
            await filing.take_back_sent(tracker, events, before)
            moved, row = await asyncio.to_thread(_send, signature, body)
        except store.NotFound:
            raise errors.NotThere(_gone(signature)) from None
        except store.Refused as err:
            raise errors.NotNow(str(err)) from None
        except filing.FilingError as err:
            raise errors.OutsideError(str(err)) from None
        _recorded(events, [moved], "a sysadmin sent it to the self-healing goal")
        ref = str(row["issue_ref"])
        try:
            await authorization.before()
            goal_id, retried = await asyncio.to_thread(_retry_ended, tasks, ref, who)
        except TaskApiError as err:
            raise errors.OutsideError(
                f"the task service did not send the task for {ref} back to work: {err.detail}. Open the task and "
                "press Retry"
            ) from None
        try:
            await authorization.before()
            await filing.send(tracker, row)
        except filing.FilingError as err:
            raise errors.OutsideError(str(err)) from None
        return {"signature": signature, "state": moved.state, "goal_id": goal_id, "retried": retried}

    @app.post("/v1/sysadmin/health/{signature}/dismiss", openapi_extra=spoken.route(DISMISS_SPOKEN))
    def dismiss(signature: str, body: Dismissal, who: str = Depends(operator)) -> dict:
        """Dismisses the problem for the time picked, with the sysadmin's reason. It comes back when that time
        ends, or when it reaches high after a dismissal that was not for good. A press on a cause's card
        dismisses every problem on it."""
        with app.state.pool.connection() as conn:
            try:
                # A cause's card is dismissed whole: every line that logged the cause, or none of them.
                with conn.transaction():
                    moved = [
                        store.dismiss(conn, member, body.held_for, body.reason, who, selected=bool(body.selection))
                        for member in _card(conn, signature, body, "dismiss")
                    ]
                    for change in moved:
                        ask_audit.acted(conn, change.signature, "dismiss")
            except store.NotFound:
                raise errors.NotThere(_gone(signature)) from None
        _recorded(events, moved, "a sysadmin dismissed it")
        return {"signature": signature, "state": rules.DISMISSED}

    @app.post("/v1/sysadmin/health/{signature}/undismiss", openapi_extra=spoken.route(UNDISMISS_SPOKEN))
    def undismiss(signature: str, body: selection.Command | None = None, who: str = Depends(operator)) -> dict:
        """Undoes the problem's dismissal: it is seen again, and suggested at once when it is a defect. A press on
        a cause's card undoes it for every problem on it."""
        lines, suggestions, _ = _settings()
        with app.state.pool.connection() as conn:
            try:
                with conn.transaction():
                    moved = [
                        store.undismiss(conn, member, _outage(), lines, suggestions)
                        for member in _card(conn, signature, body, "undismiss")
                    ]
                    for change in moved:
                        ask_audit.acted(conn, change.signature, "undismiss")
            except store.NotFound:
                raise errors.NotThere(_gone(signature)) from None
        _recorded(events, moved, "a sysadmin undid its dismissal")
        return {"signature": signature}

    @app.put("/v1/sysadmin/health/{signature}/kind", openapi_extra=spoken.route(KIND_SPOKEN))
    def choose_kind(signature: str, body: KindChoice, who: str = Depends(operator)) -> dict:
        """Sets the problem's kind. Muxxy keeps that choice for the signature from then on, over its rules. With
        no kind, the rules decide again. A press on a cause's card sets it for every problem on it."""
        lines, suggestions, _ = _settings()
        with app.state.pool.connection() as conn:
            try:
                with conn.transaction():
                    moved = [
                        store.choose_kind(conn, member, body.kind, who, _outage(), lines, suggestions)
                        for member in _card(conn, signature, body, "kind")
                    ]
                    for change in moved:
                        ask_audit.acted(conn, change.signature, "kind")
            except store.NotFound:
                raise errors.NotThere(_gone(signature)) from None
            except store.Refused as err:
                raise errors.YoursToFix(str(err)) from None
        why = f"a sysadmin set its kind to {body.kind}" if body.kind else "a sysadmin gave its kind back to the rules"
        _recorded(events, moved, why)
        return {"signature": signature, "kind": body.kind}


def _recorded(events: Any, moved: list[store.Moved], reason: str) -> None:
    """Records each problem a sysadmin's press changed, once the change is committed: Needs you and every open page
    hear of it from the event and read it again at once, as they do a filing or a fix's move."""
    for one in moved:
        verifying.record(events, one.signature, one.state, one.was, reason, one.goal_id)


def _card(conn: Any, signature: str, command: selection.Command | None, action: str) -> list[str]:
    """The problems a press on a card acts on: the one named, and every other on its cause's card
    (health/causes.py). A problem that shares no card, or is not listed, is alone."""
    selected = selection.require(conn, signature, command, action)
    if selected is not None:
        # Lock exact rows first. The legacy store resolves old signatures for old clients only.
        for member in selected:
            store._row(conn, member)
        selection.consume(conn, command)
        return selected
    signature = store.current(conn, signature)
    # The page's two lists group apart, so a card holds the problems of one list.
    for listed in (store.listed(conn), store.listed(conn, quiet=True)):
        if any(problem["signature"] == signature for problem in listed):
            return causes.members(listed, signature)
    return [signature]


def _refusal() -> str:
    """Why no issue may get the label now: filing's refusal (suggestions or System health off), saying what to fix.
    Empty when one may."""
    try:
        settings = health_settings.current()
    except Exception as err:  # noqa: BLE001 - nothing is sent while the settings cannot be read
        return f"the System health settings could not be read: {err}. {health_settings.FIX}"
    return filing.refusal(settings) or ""


def _sendable(signature: str) -> dict:
    """store.sendable, as the deployment."""
    with Work.for_deployment("the problems System health lists").run(), db.session() as conn:
        permit = authorization.active()
        before = store.sendable(conn, signature, selected=bool(permit and permit.record))
        # Taking the issue back can change the tracker before store.send runs.
        ask_audit.acted(conn, signature, "send")
        return before


def _send(signature: str, command: selection.Command | None) -> tuple[store.Moved, dict]:
    """store.send, as the deployment: another person's goal may hold the problem's issue."""
    with Work.for_deployment("the problems System health lists").run(), db.session() as conn, conn.transaction():
        selected = selection.require(conn, signature, command, "send")
        return store.send(conn, signature, selected=bool(selected))


def _summaries_wait() -> dict[str, str]:
    """Why summaries wait now, as the sweep last recorded it. Unreadable, the page shows nothing of it."""
    from meta_harness.health import summary

    try:
        return summary.held()
    except Exception as err:  # noqa: BLE001 - the page still lists the problems
        log.info("the Health page could not read why summaries wait: %s", err)
        return {"why": "", "config": ""}


def _current(signature: str, command: selection.Command | None, action: str) -> str:
    """The signature the problem is kept under now, for a page that still holds one from before version 3."""
    with db.session() as conn:
        if selection.require(conn, signature, command, action) is not None:
            return signature
        return store.current(conn, signature)


def _gone(signature: str) -> str:
    return (
        f"there is no problem {signature}: it did not happen for a week, so Muxxy dropped it. Read the Health page "
        "again for the problems there are now"
    )
