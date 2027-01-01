"""A setting with a safe default that is set badly: the service runs on the default and says so.

A bad setting used to stop its service at startup, naming it. For a setting whose default does no harm, such as
how often a loop runs, the owner chose otherwise on 2026-11-24 (VL-14520): the service uses the default, logs an
error naming the setting, the value and the rule, and records it. A setting whose default could cost money, widen
access or hide a mistake still stops its service: those are not read here.

A service sends what it recorded as one event, `settings_checked`, once as it starts (`report`) and again each time the
record changes. Its newest report stands until it sends another: the planner shows it in what needs the operator, and
System health checks a setting problem against it (health/setup_feed.py). Nothing sends it by the clock.
"""

import logging
import math
from typing import Any, Callable
from urllib.parse import urlsplit

from meta_harness import environment
from meta_harness.events import problem

log = logging.getLogger("meta_harness.settings")
DEFAULTED_MESSAGE = "%s is %r, which is not %s: using %s. %s"

# This process's settings that fell back to their default, by name: what its report says.
DEFAULTED: dict[str, dict[str, str]] = {}
# Sends this process's report (checked), for a setting read while the service runs; None until the service sends its
# first (report).
_resend: Callable[[], object] | None = None


def report(service: str, emit: Callable[..., object]) -> None:
    """Sends this process's settings as a `settings_checked` event now, and from now on again each time the record of
    them changes (note, clear, defaulted), so what needs the operator follows a setting read while the service runs,
    such as the task policy against the VM's room. problems.reporting calls it once as a service starts, and nothing
    else does. service: the service's name, as its problem reports give it. emit: its event client's."""
    global _resend
    source = problem.source_id(service)
    _resend = lambda: emit("settings_checked", checked(source))  # noqa: E731
    _send_again()


def note(name: str, entry: dict[str, str]) -> bool:
    """Record a setting the service runs on a default for, read while it runs, and send the report again when the
    record changed. True when it changed, so the caller logs it once."""
    if DEFAULTED.get(name) == entry:
        return False
    DEFAULTED[name] = entry
    _send_again()
    return True


# What a setting reports as its default when it is empty and nothing stands in for it, such as a Jira project's
# pick-up status: what needs the operator says what it leaves undone and what to set (planner/actions.py).
NOT_SET = "not set"


def unset(name: str, said: str) -> bool:
    """Record a setting found empty while the service runs, with nothing to stand in for it, and send the report
    again when that is new. said: what the empty setting leaves undone and where to set it. True when it is new,
    so the caller logs it once."""
    return note(name, {"setting": name, "value": "", "default": NOT_SET, "fix": said})


def clear(name: str) -> None:
    """Drop a setting's record once it is fixed, and send the report again, so it leaves what needs the operator
    without a restart."""
    if DEFAULTED.pop(name, None) is not None:
        _send_again()


def _send_again() -> None:
    """Send the report again when the service installed how. One that cannot be sent is logged; the service runs."""
    if _resend is None:
        return
    try:
        _resend()
    except Exception as err:  # noqa: BLE001 - the report is a notice; the service keeps running
        log.warning("could not send the settings report again: %s", err, extra={"problem": "outside"})


def defaulted(name: str, raw: str, default: Any, rule: str, place: str | None = None, fix: str | None = None) -> Any:
    """Record that a setting fell back, send the report again, log it as an error, and return the default. place:
    where it is fixed (problems.FIX_AT) when that is no setting of the environment, such as a console settings page.
    fix: what to do, when the setting is not one a person sets by hand, such as one a deploy writes. A setting read on
    each use, such as the default of an Advanced setting, is sent and logged once for the same value."""
    fix = fix or f"Set {name} to {rule}, or remove it to keep {default}, then restart the service"
    if not note(name, {"setting": name, "value": raw[:200], "default": str(default), "fix": fix}):
        return default
    # A setting set wrong is the sysadmin's to fix, not a defect (docs/technical-design.md).
    log.error(
        DEFAULTED_MESSAGE,
        name,
        raw,
        rule,
        default,
        fix,
        extra={"problem": "setup", "fix_at": place or f"environment:{name}"},
    )
    return default


def seconds(name: str, default: float) -> float:
    """A number of seconds from the environment, 0 or more: the default when it is left out, and when it is not
    such a number (with the fallback recorded)."""
    raw = environment.by_name(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if math.isnan(value) or math.isinf(value) or value < 0:
        return defaulted(name, raw, default, "a number of seconds, 0 or more")
    return value


def count(name: str, default: int, least: int = 1) -> int:
    """A whole number from the environment, `least` or more: the default when it is left out, and when it is not
    such a number (with the fallback recorded)."""
    raw = environment.by_name(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return defaulted(name, raw, default, f"a whole number, {least} or more")
    if value < least:
        return defaulted(name, raw, default, f"a whole number, {least} or more")
    return value


def address(setting: environment.Setting) -> str:
    """The web address of another service from the environment: the setting's default when it is left out, and when
    it is not a web address (with the fallback recorded)."""
    raw = setting().strip()
    if not raw:
        return setting.default
    try:
        parts = urlsplit(raw)
        # Reading the port checks it: one that is no number raises ValueError.
        usable = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
    except ValueError:
        usable = False
    return raw if usable else defaulted(setting.name, raw, setting.default, f"an address such as {setting.default}")


def checked(service: str) -> dict[str, Any]:
    """The settings this process is running on a default for, including changes after startup."""
    return {"service": service, "defaulted": list(DEFAULTED.values())}
