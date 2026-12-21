"""Whether the account Muxxy signs in to each tracker with can do what Muxxy needs there (`Tracker.login`).

The planner checks each tracker that is set up as it starts and every CHECK_SECONDS after, so a token that lost a
scope or a project permission shows before a goal fails on it. What it found is on the Issue trackers configuration
(GET /v1/trackers, `login`), and each thing missing is an error System health reports. The planner starts either way:
goals on other trackers still run, and each call a tracker refuses still says why.

`posts_as_person` says whether what Muxxy writes in a tracker shows under a person's name, from the last check: a
deployment's first sign-in is often someone's own account, until a service account is made for Muxxy.
"""

import asyncio
import logging
from dataclasses import asdict
from typing import Any

from meta_harness.trackers import registry
from meta_harness.trackers.base import Login, TrackerError, TrackerSettingError

log = logging.getLogger(__name__)

# How often the planner checks each tracker's sign-in.
CHECK_SECONDS = 3600.0
# What the last check found, by tracker: `kept` gives it to the configuration page.
_found: dict[str, dict[str, Any]] = {}


def kept(scheme: str) -> dict[str, Any] | None:
    """What the last check of the tracker's sign-in found: `account` (its id, name and whether it is a person's, or
    None for a tracker with no sign-in of Muxxy's own), `missing` (each thing Muxxy can't do there, in plain words)
    and `failed` (why the check could not be made, "" when it was). None before a check, and for a tracker that is
    not set up."""
    found = _found.get(scheme)
    return dict(found) if found is not None else None


def posts_as_person(scheme: str) -> bool:
    """Whether what Muxxy writes in the tracker shows under a person's name: the account it signs in with is a
    person's own. True until a check says the account was made for Muxxy, so nothing passes for Muxxy's own account's
    words before it is."""
    account = (_found.get(scheme) or {}).get("account")
    return True if account is None else bool(account.get("person", True))


async def check(trackers: Any) -> None:
    """Checks the sign-in of each tracker that is set up, through the planner's adapters (trackers: its `Trackers`),
    and keeps what it found. Logs each thing missing as an error, and a check that could not be made as a warning
    the tracker's error marks."""
    # The configuration is read from the database: off the event loop.
    set_up = (await asyncio.to_thread(registry.document)).get("trackers") or {}
    adapter_of = getattr(trackers, "adapter", None)
    for scheme, spec in registry.SUPPORTED.items():
        adapter = adapter_of(scheme) if adapter_of is not None and scheme in set_up else None
        if adapter is None:
            _found.pop(scheme, None)
            continue
        try:
            found: Login = await adapter.login()
        except TrackerError as err:
            _found[scheme] = {"account": None, "missing": [], "failed": str(err)}
            # Each kind of failure is its own problem: a setting to fix, or a tracker that did not answer.
            if isinstance(err, TrackerSettingError):
                log.warning(
                    "Muxxy can't check its %s sign-in until a setting is fixed: %s",
                    spec.title,
                    err,
                    extra={"problem": "setup", "fix_at": err.fix_at or "config:trackers"},
                )
            else:
                log.warning(
                    "Muxxy could not ask %s about its sign-in: %s", spec.title, err, extra={"problem": "outside"}
                )
            continue
        _found[scheme] = {
            "account": asdict(found.account) if found.account else None,
            "missing": list(found.missing),
            "failed": "",
        }
        if found.missing:
            log.error(
                "The %s account Muxxy signs in with can't do all Muxxy needs there. %s A %s admin grants it",
                spec.title,
                " ".join(found.missing),
                spec.title,
                extra={"problem": "setup", "fix_at": "config:trackers"},
            )
