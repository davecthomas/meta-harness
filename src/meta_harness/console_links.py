"""The console's address, and links to its pages, for what Muxxy writes outside the console.

MH_CONSOLE_ORIGIN holds every address the console is served at, comma-separated, the one people are given first. The
edge reads it to know whom to take a change from (edge/app.py). The services read it here, to link a task or a goal
in a tracker's comment. The release stack sets it on both (deploy/terraform/release/main.tf). A service with no
address, or one that is not a web address, writes no link: the text reads the same without one, and what needs the
operator lists the setting until it is fixed (fallback.py).
"""

import logging

from meta_harness import environment, fallback

log = logging.getLogger("meta_harness.settings")

SETTING = "MH_CONSOLE_ORIGIN"
# Each page a link may open, by what it shows.
PAGES = {"task": "/tasks/", "goal": "/goals/"}
# Where the setting is fixed: the release stack writes it, for the edge and for the VM's services.
FIX = (
    "The release stack sets it from the console's addresses (deploy/terraform/release/main.tf, local "
    "console_origins): deploy again, or fix those addresses in the platform stack"
)
UNSET = f"{SETTING} is not set, so tracker comments link to no console page. {FIX}"


def origins(value: str | None = None) -> tuple[str, ...]:
    """Every address the console is served at, as MH_CONSOLE_ORIGIN lists them, the one people are given first.
    value: the setting's text, when the caller read it already; None reads the environment."""
    raw = environment.MH_CONSOLE_ORIGIN() if value is None else value
    return tuple(part.strip().rstrip("/") for part in raw.split(",") if part.strip())


def usable(origin: str) -> bool:
    """Whether a console address can be linked to: https, or http on the local machine."""
    return origin.startswith("https://") or origin.startswith("http://localhost")


def address() -> str:
    """The console's address people are given, or "" when there is none to link to. A missing or bad one is listed
    in what needs the operator, once for each value."""
    given = origins()
    if not given:
        if fallback.unset(SETTING, UNSET):
            log.error(
                "%s is not set, so tracker comments link to no console page. %s",
                SETTING,
                FIX,
                extra={"problem": "setup", "fix_at": f"environment:{SETTING}"},
            )
        return ""
    if not usable(given[0]):
        fallback.defaulted(SETTING, given[0], "no link", "the console's https address", fix=FIX)
        return ""
    fallback.clear(SETTING)
    return given[0]


def page(what: str, ident: str) -> str:
    """The link to a task's page (what "task") or a goal's ("goal"), or "" when the console's address is not known."""
    base = address()
    return f"{base}{PAGES[what]}{ident}" if base and ident else ""


def check_settings() -> None:
    """Reads the console's address when the service starts, so a missing or bad one is in what needs the operator
    from the start, and not only once a tracker comment is written."""
    address()
