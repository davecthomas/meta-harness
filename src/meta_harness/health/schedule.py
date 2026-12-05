"""When System health's fix goals may use more than their own task slots, and when their fixes merge.

A merge to main deploys itself, and a fix goal's tasks share the VM with users' tasks. So the System health
settings hold a schedule, `schedule`, in one time zone:

- The task slots kept for sysadmin goals (the task policy's `system_parallel`) run fix goals at all times.
- In the off-hours window (7 PM to 5 AM US Central as shipped) a sysadmin goal's task may also take a task slot
  no user's task holds (scheduler/admission.py), and a fix's pull request merges only then.
- In the quiet window (midnight to 4 AM), while no user's task runs, a sysadmin goal's own parallel limit is
  lifted too, so its tasks may fill every slot Muxxy has.

A window is two hours of the day, from and to, in the schedule's time zone. It runs from the first up to the
second, past midnight when the second is the smaller, and all day when they are equal. `problems` is the save's
check. `read` never raises: a schedule it cannot use reads as CLOSED, in which no window is ever open, so a bad
value gives a fix goal nothing extra and merges nothing early, and the save's check names it.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TIMEZONE = "America/Chicago"
WINDOWS = ("off_hours", "quiet")
WHAT = {
    "off_hours": "when fix goals may use task slots users leave free, and when their fixes merge",
    "quiet": "when fix goals may use every task slot while no user's task runs",
}


@dataclass(frozen=True)
class Window:
    """Hours of the day, in the schedule's time zone: open from `start` up to `end`. closed: never open."""

    start: int
    end: int
    closed: bool = False

    def holds(self, hour: int) -> bool:
        """Whether the window is open during this hour of the day."""
        if self.closed:
            return False
        if self.start == self.end:
            return True
        if self.start < self.end:
            return self.start <= hour < self.end
        return hour >= self.start or hour < self.end


@dataclass(frozen=True)
class Schedule:
    """The schedule as the scheduler and the Task Manager use it."""

    timezone: str = TIMEZONE
    off_hours: Window = Window(19, 5)
    quiet: Window = Window(0, 4)

    def local(self, now: datetime) -> datetime:
        return now.astimezone(ZoneInfo(self.timezone))

    def in_off_hours(self, now: datetime) -> bool:
        return self.off_hours.holds(self.local(now).hour)

    def in_quiet(self, now: datetime) -> bool:
        return self.quiet.holds(self.local(now).hour)

    def opens(self, window: Window, now: datetime) -> datetime | None:
        """When the window next opens, in the schedule's time zone: now when it is open, None when it never is."""
        if window.closed:
            return None
        local = self.local(now)
        if window.holds(local.hour):
            return local
        start = local.replace(hour=window.start, minute=0, second=0, microsecond=0)
        return start if start > local else start + timedelta(days=1)


SHIPPED = Schedule()
# What a schedule that cannot be used reads as: no window ever opens.
CLOSED = Schedule(TIMEZONE, Window(0, 0, closed=True), Window(0, 0, closed=True))


def clock(hour: int) -> str:
    """An hour of the day as people say it: 7 PM, midnight, noon."""
    if hour % 24 == 0:
        return "midnight"
    if hour == 12:
        return "noon"
    return f"{hour % 12} {'AM' if hour < 12 else 'PM'}"


def zone(name: str) -> str:
    """The time zone as a sentence names it: its city."""
    return name.rsplit("/", 1)[-1].replace("_", " ") + " time"


def spans(schedule: Schedule, window: Window) -> str:
    """The window in words: 7 PM to 5 AM Chicago time."""
    return f"{clock(window.start)} to {clock(window.end)} {zone(schedule.timezone)}"


def at(when: datetime) -> str:
    """A time a window opens, as a sentence says it: 7 PM."""
    return clock(when.hour)


def _hour(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 23


def problems(value: Any) -> dict[str, str]:
    """Each bad part of a `schedule` setting by its name (`schedule.off_hours` for a window), with why and what
    it may be. A missing schedule, and a missing part of one, is the shipped one."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        return {"schedule": "schedule must be an object with timezone, off_hours and quiet"}
    found: dict[str, str] = {}
    for key in value:
        if key not in ("timezone", *WINDOWS):
            found[f"schedule.{key}"] = f"schedule.{key} is not a part of the schedule. Remove it"
    name = value.get("timezone", TIMEZONE)
    try:
        if not isinstance(name, str) or not name:
            raise ZoneInfoNotFoundError(name)
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        found["schedule.timezone"] = (
            f"schedule.timezone must be a time zone's name, such as {TIMEZONE}, not {name!r}: the zone the "
            "schedule's hours are in"
        )
    for window in WINDOWS:
        given = value.get(window)
        if given is None:
            continue
        if not isinstance(given, dict) or set(given) != {"from", "to"} or not all(_hour(h) for h in given.values()):
            found[f"schedule.{window}"] = (
                f'schedule.{window} must be two hours of the day from 0 to 23, such as {{"from": 19, "to": 5}}: '
                f"{WHAT[window]}"
            )
    return found


def read(value: Any) -> Schedule:
    """The schedule from the setting: the shipped one for a part left out, CLOSED when any part is bad."""
    if value is None:
        return SHIPPED
    if problems(value):
        return CLOSED

    def window(name: str, shipped: Window) -> Window:
        given = value.get(name)
        return Window(given["from"], given["to"]) if given else shipped

    return Schedule(
        str(value.get("timezone") or TIMEZONE),
        window("off_hours", SHIPPED.off_hours),
        window("quiet", SHIPPED.quiet),
    )


def current() -> Schedule:
    """The schedule in use, read from the System health settings now. Never raises: settings that cannot be read
    are CLOSED, which gives nothing extra."""
    from meta_harness.config import store

    try:
        document = store.current_document("system_health")
    except Exception:  # noqa: BLE001 - the caller's next pass reads again; meanwhile nothing extra is given
        return CLOSED
    return read(document.get("schedule")) if isinstance(document, dict) else CLOSED


def now() -> datetime:
    """The time now, which a test replaces."""
    return datetime.now(UTC)


def merge_opens(goal: dict[str, Any] | None, plan: Schedule | None = None, at_time: datetime | None = None) -> str:
    """When this goal's pull requests may next merge, as a sentence says it (7 PM Chicago time); "" when they may
    merge now. Only a sysadmin goal waits: a merge to main deploys itself, so a fix merges in off hours, at every
    level, whoever asks. A schedule that cannot be used is closed, so its fixes wait until it is fixed."""
    from meta_harness import owners

    if not goal or not owners.for_sysadmin(goal):
        return ""
    plan = plan or current()
    at_time = at_time or now()
    if plan.in_off_hours(at_time):
        return ""
    opens = plan.opens(plan.off_hours, at_time)
    if opens is None:
        return "a time not set yet: fix the schedule under Configuration, System health"
    return f"{at(opens)} {zone(plan.timezone)}"
