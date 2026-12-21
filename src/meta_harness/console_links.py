"""The console's address, and links to its pages, for what Muxxy writes outside the console.

MH_CONSOLE_ORIGIN holds every address the console is served at, comma-separated, the one people are given first. The
edge reads it to know whom to take a change from (edge/app.py). The services read it here, to link a task or a goal
in a tracker's comment. A service that has no address, or one that is not a web address, writes no link: the text
reads the same without one, and the fallback is recorded for the sysadmin (fallback.py).
"""

from meta_harness import environment, fallback

SETTING = "MH_CONSOLE_ORIGIN"
# Each page a link may open, by what it shows.
PAGES = {"task": "/tasks/", "goal": "/goals/"}


def origins(value: str | None = None) -> tuple[str, ...]:
    """Every address the console is served at, as MH_CONSOLE_ORIGIN lists them, the one people are given first.
    value: the setting's text, when the caller read it already; None reads the environment."""
    raw = environment.MH_CONSOLE_ORIGIN() if value is None else value
    return tuple(part.strip().rstrip("/") for part in raw.split(",") if part.strip())


def usable(origin: str) -> bool:
    """Whether a console address can be linked to: https, or http on the local machine."""
    return origin.startswith("https://") or origin.startswith("http://localhost")


def address() -> str:
    """The console's address people are given, or "" when there is none to link to."""
    given = origins()
    if not given:
        return ""
    if not usable(given[0]):
        fallback.defaulted(SETTING, given[0], "no link", "the console's https address, such as https://<site>.web.app")
        return ""
    return given[0]


def page(what: str, ident: str) -> str:
    """The link to a task's page (what "task") or a goal's ("goal"), or "" when the console's address is not known."""
    base = address()
    return f"{base}{PAGES[what]}{ident}" if base and ident else ""
