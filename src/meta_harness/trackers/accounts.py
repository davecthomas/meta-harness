"""Whether the account Muxxy signs in to each tracker with can do what Muxxy needs there (`Tracker.login`).

The planner checks each tracker that is set up as it starts, every CHECK_SECONDS after, and soon after the trackers
configuration is saved (`saved`), so a token that lost a scope or a project permission shows before a goal fails on
it. What it found is on the Issue trackers configuration (GET /v1/trackers, `login`), with how often it is checked,
and a `tracker_login_checked` event tells every console when it changed. Each thing the account lacks is an error System
health reports, as a setting a tracker's admin grants. A check that could not be made, and each place that could not
be checked, is a warning the tracker's error marks: no answer, or a sign-in Jira refused. The planner starts either
way: goals on other trackers still run, and each call a tracker refuses still says why.

Every account a check found is kept (planner.tracker_account), so a change Muxxy made under an earlier sign-in stays
its own after the sign-in changes (`former`, JiraTracker.editors): a person's own account only up to the last check
that found Muxxy signed in with it, since the person may edit by hand once Muxxy has moved to an account of its own. `posts_as_person` says whether what Muxxy
writes in a tracker shows under a person's name.
"""

import asyncio
import logging
import time
from dataclasses import asdict
from datetime import timedelta
from typing import Any

from meta_harness import db
from meta_harness.health import scheduled
from meta_harness.trackers import registry
from meta_harness.trackers.base import Account, FormerAccount, Login, TrackerError

log = logging.getLogger(__name__)

# How often the planner checks each tracker's sign-in, and how often its pass looks whether a check is due: a save
# of the trackers configuration asks for one within that.
CHECK_SECONDS = 3600.0
TICK_SECONDS = 15.0
# What the last check found, by tracker (`kept`), and when the last check ran, by the monotonic clock.
_found: dict[str, dict[str, Any]] = {}
_last: list[float] = []
# Whether a save of the trackers configuration asked for a check before the next is due.
_asked: list[bool] = [False]


def kept(scheme: str) -> dict[str, Any] | None:
    """What the last check of the tracker's sign-in found, for the configuration page:
    - `account`: its id, name and whether it is a person's, or None for a tracker with no sign-in of Muxxy's own;
    - `missing`: each place with what the account lacks there, which the tracker's admin grants;
    - `unchecked`: each place that could not be checked, with why;
    - `failed`: why the check could not be made at all, "" when it was;
    - `every_seconds`: how often it is checked.
    None before a check, and for a tracker that is not set up."""
    found = _found.get(scheme)
    return dict(found) if found is not None else None


def posts_as_person(scheme: str) -> bool:
    """Whether what Muxxy writes in the tracker shows under a person's name: Muxxy signs in to it with an account of
    its own, and that account is a person's. False for a tracker with no sign-in of Muxxy's own (GitHub, where it
    writes with each goal's access, and Muxxy's own tracker). For one with a sign-in, what the last check found; in a
    process that made none, or whose check could not be made, what the sign-in's settings say
    (`Supported.made_for_muxxy`), so a service account's comments read as Muxxy's own in every service."""
    spec = registry.spec(scheme)
    if spec is None or not spec.credentials:
        return False
    account = (_found.get(scheme) or {}).get("account")
    return not spec.made_for_muxxy() if account is None else bool(account.get("person", True))


def saved(kind: str) -> None:
    """After a save of the configuration: a save of the trackers asks for a check at the pass's next look."""
    if kind == "trackers":
        _asked[0] = True


def former(scheme: str) -> list[FormerAccount]:
    """Every account a check found Muxxy signed in to the tracker with, and up to when a change made with each is
    Muxxy's own: a person's until one check's interval after it was last found, an account made for Muxxy always."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT account_id, person, last_seen_at FROM planner.tracker_account WHERE tracker = %s", (scheme,)
        ).fetchall()
    return [FormerAccount(str(row[0]), row[2] + timedelta(seconds=CHECK_SECONDS) if row[1] else None) for row in rows]


def record(scheme: str, account: Account) -> None:
    """Keeps an account Muxxy signs in to the tracker with, and when a check last found it."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.tracker_account (tracker, account_id, name, person) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (tracker, account_id) DO UPDATE SET name = EXCLUDED.name, person = EXCLUDED.person, "
            "last_seen_at = now()",
            (scheme, account.id, account.name, account.person),
        )


async def turn(trackers: Any, events: Any) -> None:
    """The planner's pass, every TICK_SECONDS: checks each sign-in when CHECK_SECONDS have gone by since the last
    check that ran, or a save asked for one. A check that could not run, such as one whose configuration could not be
    read, is tried again at the next look."""
    now = time.monotonic()
    if not (_asked[0] or not _last or now - _last[0] >= CHECK_SECONDS):
        return
    await check(trackers, events)
    _asked[0] = False
    _last[:] = [now]


async def check(trackers: Any, events: Any = None) -> None:
    """Checks the sign-in of each tracker that is set up, through the planner's adapters (trackers: its `Trackers`),
    keeps what it found and each account, and tells events when what it found changed."""
    # The configuration is read from the database: off the event loop.
    set_up = (await asyncio.to_thread(registry.document)).get("trackers") or {}
    adapter_of = getattr(trackers, "adapter", None)
    for scheme, spec in registry.SUPPORTED.items():
        sign_in = scheduled.Check("planner", f"tracker sign-in check:{scheme}", CHECK_SECONDS, 300.0)
        adapter = adapter_of(scheme) if adapter_of is not None and scheme in set_up else None
        if adapter is None:
            if spec.credentials and scheme not in set_up:
                await asyncio.to_thread(sign_in.retire)
            _found.pop(scheme, None)
            continue
        try:
            # A tracker that uses the goal's access has no sign-in to test. Its empty answer proves nothing.
            if spec.credentials:
                async with sign_in.observe(from_start=True) as outcome:
                    found: Login = await adapter.login()
                    outcome.passed = not (found.missing or found.unchecked)
            else:
                found = await adapter.login()
        except TrackerError as err:
            result: dict[str, Any] = {"account": None, "missing": [], "unchecked": [], "failed": str(err)}
            # Its error marks it: a sign-in the tracker refused is a setting, no answer another system's failure.
            log.warning("Muxxy could not check its %s sign-in: %s", spec.title, err)
        else:
            result = {
                "account": asdict(found.account) if found.account else None,
                "missing": list(found.missing),
                "unchecked": [place.said(spec.title) for place in found.unchecked],
                "failed": "",
            }
            if found.account:
                await asyncio.to_thread(record, scheme, found.account)
            if found.missing:
                log.error(
                    "The %s account Muxxy signs in with can't do all Muxxy needs there. %s A %s admin grants it",
                    spec.title,
                    " ".join(found.missing),
                    spec.title,
                    extra={"problem": "setup", "fix_at": "config:trackers"},
                )
            for place in found.unchecked:
                # Its error marks it, as above.
                log.warning("Muxxy couldn't check its %s sign-in in %s: %s", spec.title, place.where, place.error)
        before = _found.get(scheme)
        _found[scheme] = {**result, "every_seconds": CHECK_SECONDS}
        if events is not None and (before is None or any(before.get(k) != v for k, v in result.items())):
            events.emit("tracker_login_checked", {"tracker": scheme, **result})
