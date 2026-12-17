"""The Health page's calls: each problem the services logged, and what a sysadmin decides on its row.

    GET  /v1/sysadmin/health                          every problem of the last week, in the page's order, and
                                                      apart those kept quiet for a sysadmin's choice
    POST /v1/sysadmin/health/{signature}/dismiss      dismiss it for a day, a week or for good, with a reason
    POST /v1/sysadmin/health/{signature}/undismiss    undo its dismissal
    POST /v1/sysadmin/health/{signature}/file         file it as an issue, or link it to the open issue that
                                                      already holds its signature (health/filing.py)
    POST /v1/sysadmin/health/{signature}/fix          file it first when it has no open issue, then start a sysadmin goal on
                                                      its issue (health/fixing.py)
    PUT  /v1/sysadmin/health/{signature}/kind         set its kind, which every sweep keeps for the signature, or
                                                      give it back to the rules with none

The problems are the deployment's, so only a sysadmin reads or changes them: the edge lets only a sysadmin reach
/v1/sysadmin, and admin_only holds the same rule here (docs/technical-design.md).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, Field

from meta_harness.work import Work
from meta_harness import auth, db, outbound, outside
from meta_harness.health import causes, destination, filing, fixing, moves, rules, store, verifying
from meta_harness.health import settings as health_settings
from meta_harness.planner import actions
from meta_harness import errors
from meta_harness import inbound

log = logging.getLogger("meta_harness.planner")


class Dismissal(BaseModel):
    held_for: str = Field(alias="for")
    reason: str = ""


class KindChoice(BaseModel):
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


def _fixing() -> str:
    """Why Fix it is off now, saying what to fix: the settings, or no task slot kept for System health. Empty when a
    goal may start."""
    try:
        settings = health_settings.current()
    except Exception as err:  # noqa: BLE001 - nothing is started while the settings cannot be read
        return f"the System health settings could not be read: {err}. {health_settings.FIX}"
    return fixing.refusal(settings) or fixing.slots_refusal() or ""


def _auto_start() -> str:
    """The auto_start setting, off when the settings cannot be read."""
    try:
        return health_settings.current().auto_start
    except Exception:  # noqa: BLE001 - nothing starts on its own while the settings cannot be read
        return "off"


def register(
    app: FastAPI,
    operator: Callable[..., str],
    tracker: Any = None,
    events: Any = None,
    started: Callable[[dict, str], Awaitable[None]] | None = None,
    apps: Any = None,
) -> None:
    """Adds the Health page's routes. The edge lets only a sysadmin reach them; admin_only holds the rule too.
    tracker and events: what File issue writes to and records on. started: what sets a goal Fix it started going,
    as a goal a person creates is (its first sweep); None leaves it to the next timed sweep. apps: the
    deployment's GitHub Apps, whose own pages a card's button opens; None leaves the button on the general page."""

    def _app_pages() -> dict[str, str]:
        # A route that works in a thread has no event loop of its own: the read runs in one made for it.
        return destination.app_pages(lambda: asyncio.run(apps.pages())) if apps is not None else {}

    @app.get("/v1/sysadmin/health-assignee", dependencies=[Depends(auth.admin_only)])
    def assignee(who: str = Depends(operator)) -> dict:
        """Who System health's issues go to now, for the settings page: the account, and whether it is the
        sysadmin's own, matched by email while none is picked. An empty account means none is picked and none
        matched."""
        try:
            settings = health_settings.current()
        except Exception as err:  # noqa: BLE001 - the page then shows the saved setting alone
            raise inbound.NotReady(f"the System health settings could not be read: {err}. Reload the page") from err
        return {"account": settings.assignee, "matched": settings.assignee_matched}

    @app.get("/v1/sysadmin/health-preview", dependencies=[Depends(auth.admin_only)])
    def preview(
        per_day: int = Query(ge=1, le=1_000_000),
        spread: int = Query(ge=1, le=1_000_000),
        hours: int = Query(ge=1, le=1_000_000),
        who: str = Depends(operator),
    ) -> dict:
        """Which of the week's defects these lines for a high defect would make high, saving nothing: the
        settings page shows it while the lines are edited."""
        with app.state.pool.connection() as conn:
            return store.preview(conn, rules.Lines(per_day=per_day, spread=spread, hours=hours))

    @app.get("/v1/sysadmin/health", dependencies=[Depends(auth.admin_only)])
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
                found, quiet = store.listed(conn), store.listed(conn, quiet=True)
                fixes = moves.record(conn)
            titles = filing.titles(
                sorted({n for p in (*found, *quiet) for n in (*p["tasks"], *p["goals"])}), with_names=True
            )
        fixing_off = _fixing()
        auto = _auto_start() if not fixing_off else "off"
        # The GitHub App's own page is asked for only when a card's button goes there.
        to_app = any(str(p.get("fix_at") or "").startswith(destination.APP) for p in (*found, *quiet))
        pages = _app_pages() if to_app else {}
        for problem in (*found, *quiet):
            _final(problem, how, fixing_off, auto)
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
            # Whether a filed high defect starts its fix on its own (health/starting.py): high, or off while the
            # setting is off or nothing may start. A row's auto_start says whether it starts, or why it waits.
            "auto_start": auto,
            # The title of each task and goal a problem names, by its id, with a task's short name after its title:
            # what the page's search finds a problem by.
            "titles": titles,
            # Why summaries wait, and the configuration kind that lifts it; empty when none waits (health/summary.py).
            "summaries_wait": _summaries_wait(),
        }

    @app.post("/v1/sysadmin/health/{signature}/file", dependencies=[Depends(auth.admin_only)])
    async def file_issue(signature: str, who: str = Depends(operator)) -> dict:
        """Files the problem as an issue in the System health settings' tracker, or links it to the open issue
        that already holds its signature, with a comment carrying the new counts."""
        try:
            signature = await asyncio.to_thread(_current, signature)
            filed = await filing.file(signature, tracker, events, who)
        except store.NotFound:
            raise errors.NotThere(_gone(signature)) from None
        except store.Refused as err:
            raise errors.NotNow(str(err)) from None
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

    @app.post("/v1/sysadmin/health/{signature}/fix", dependencies=[Depends(auth.admin_only)])
    async def fix_it(signature: str, who: str = Depends(operator)) -> dict:
        """Starts a sysadmin goal on the filed problem's issue, with System health's goal budget as a hard cap, and
        moves the problem to fixing."""
        try:
            signature = await asyncio.to_thread(_current, signature)
            await _filed_first(signature, who)
            goal = await asyncio.to_thread(fixing.start, signature, events, who)
        except store.NotFound:
            raise errors.NotThere(_gone(signature)) from None
        except store.Refused as err:
            raise errors.NotNow(str(err)) from None
        except outbound.Blocked as err:
            raise errors.YoursToFix(f"{err}. Nothing was filed") from None
        except filing.FilingError as err:
            raise errors.OutsideError(str(err)) from None
        except Exception as err:  # noqa: BLE001 - every failure answers with what to do
            log.error(
                "Fix it failed for problem %s: %s: %s", signature, type(err).__name__, err, extra={"problem": "defect"}
            )
            raise errors.Fault(
                "Muxxy could not start a goal on the problem. The planner's log says why. Try Fix it again later"
            ) from None
        if started is not None:
            try:
                await started(goal, who)
            except Exception as err:  # noqa: BLE001 - the goal is made and active: the next timed sweep starts it
                log.warning(
                    "goal %s: its first sweep could not start now, and the next one starts it: %s", goal["id"], err,
                    extra={"problem": "defect"},
                )  # fmt: skip
        return {"signature": signature, "state": rules.FIXING, "goal_id": goal["id"]}

    async def _filed_first(signature: str, who: str) -> None:
        """Files the problem when Fix it is pressed on one with no open issue, so one press files it and starts
        its goal. A problem already filed with an open issue goes straight to its goal."""
        with db.session(autocommit=True) as conn:
            problem = store.one(conn, signature)
        if "file_issue" in store.buttons(problem):
            if why := await asyncio.to_thread(fixing.slots_refusal):
                raise store.Refused(why)  # before filing: no issue is left with no goal to fix it
            await filing.file(signature, tracker, events, who)

    @app.post("/v1/sysadmin/health/{signature}/dismiss", dependencies=[Depends(auth.admin_only)])
    def dismiss(signature: str, body: Dismissal, who: str = Depends(operator)) -> dict:
        """Dismisses the problem for the time picked, with the sysadmin's reason. It comes back when that time
        ends, or when it reaches high after a dismissal that was not for good. A press on a cause's card
        dismisses every problem on it."""
        with app.state.pool.connection() as conn:
            try:
                # A cause's card is dismissed whole: every line that logged the cause, or none of them.
                with conn.transaction():
                    moved = [
                        store.dismiss(conn, member, body.held_for, body.reason, who)
                        for member in _card(conn, signature)
                    ]
            except store.NotFound:
                raise errors.NotThere(_gone(signature)) from None
        _recorded(events, moved, "a sysadmin dismissed it")
        return {"signature": signature, "state": rules.DISMISSED}

    @app.post("/v1/sysadmin/health/{signature}/undismiss", dependencies=[Depends(auth.admin_only)])
    def undismiss(signature: str, who: str = Depends(operator)) -> dict:
        """Undoes the problem's dismissal: it is seen again, and suggested at once when it is a defect. A press on
        a cause's card undoes it for every problem on it."""
        lines, suggestions, _ = _settings()
        with app.state.pool.connection() as conn:
            try:
                with conn.transaction():
                    moved = [
                        store.undismiss(conn, member, _outage(), lines, suggestions)
                        for member in _card(conn, signature)
                    ]
            except store.NotFound:
                raise errors.NotThere(_gone(signature)) from None
        _recorded(events, moved, "a sysadmin undid its dismissal")
        return {"signature": signature}

    @app.put("/v1/sysadmin/health/{signature}/kind", dependencies=[Depends(auth.admin_only)])
    def choose_kind(signature: str, body: KindChoice, who: str = Depends(operator)) -> dict:
        """Sets the problem's kind. Muxxy keeps that choice for the signature from then on, over its rules. With
        no kind, the rules decide again. A press on a cause's card sets it for every problem on it."""
        lines, suggestions, _ = _settings()
        with app.state.pool.connection() as conn:
            try:
                with conn.transaction():
                    moved = [
                        store.choose_kind(conn, member, body.kind, who, _outage(), lines, suggestions)
                        for member in _card(conn, signature)
                    ]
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


def _card(conn: Any, signature: str) -> list[str]:
    """The problems a press on a card acts on: the one named, and every other on its cause's card
    (health/causes.py). A problem that shares no card, or is not listed, is alone."""
    signature = store.current(conn, signature)
    # The page's two lists group apart, so a card holds the problems of one list.
    for listed in (store.listed(conn), store.listed(conn, quiet=True)):
        if any(problem["signature"] == signature for problem in listed):
            return causes.members(listed, signature)
    return [signature]


def _final(problem: dict, how: str, fixing_off: str, auto: str) -> None:
    """The problem as the page shows it now (store.final). Every problem the page serves goes through here."""
    store.final(problem, how == filing.OFF, fixing_off, auto, filing_auto=how == filing.AUTOMATIC)


def _summaries_wait() -> dict[str, str]:
    """Why summaries wait now, as the sweep last recorded it. Unreadable, the page shows nothing of it."""
    from meta_harness.health import summary

    try:
        return summary.held()
    except Exception as err:  # noqa: BLE001 - the page still lists the problems
        log.info("the Health page could not read why summaries wait: %s", err)
        return {"why": "", "config": ""}


def _current(signature: str) -> str:
    """The signature the problem is kept under now, for a page that still holds one from before version 3."""
    with db.session(autocommit=True) as conn:
        return store.current(conn, signature)


def _gone(signature: str) -> str:
    return (
        f"there is no problem {signature}: it did not happen for a week, so Muxxy dropped it. Read the Health page "
        "again for the problems there are now"
    )
