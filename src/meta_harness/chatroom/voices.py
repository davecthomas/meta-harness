"""The four permanent seats. Naming sees the remaining choices and nothing from a repo."""

import json
import re
from pathlib import Path

from psycopg import Connection
from psycopg.rows import dict_row

from meta_harness import errors
from meta_harness.config import skills

CONFIG = Path(__file__).resolve().parents[3] / "config" / "chatroom.json"
VOICES = {
    "Skeptic": "chat-skeptic",
    "Enthusiast": "chat-enthusiast",
    "Historian": "chat-historian",
    "Minimalist": "chat-minimalist",
}
SEATS = (1, 2, 3, 4)
# Only reviewed nouns and invented words may enter the pool. A blocklist of
# people's names, roles, brands and model names would always miss some.
HANDLES = frozenset(
    "Trestle Thimble Purl Rivet Bobbin Nudge Piplet Snip Clasp Loomlet Quill Sprocket "
    "Grommet Wicket Crimp Plinth Hinge Rafter Squiggle".split()
)


def instructions(voice: str) -> str:
    """Show the owner exactly the architect's instructions that go into the prompt."""
    return skills.shipped_text(VOICES[voice])


def check_settings() -> list[str]:
    """Refuse a broken or ambiguous list at startup, before anyone buys a name."""
    try:
        names = json.loads(CONFIG.read_text(encoding="utf-8"))["names"]
        if (
            isinstance(names, list)
            and len(names) >= 8
            and all(isinstance(n, str) and re.fullmatch("[A-Za-z]{3,16}", n) and n in HANDLES for n in names)
            and len({n.lower() for n in names}) == len(names)
        ):
            return names
    except (OSError, ValueError, TypeError, KeyError):
        pass
    raise errors.SettingError(f"Check {CONFIG.name}. List at least eight different approved names.")


def seats(conn: Connection, owner: str) -> list[dict]:
    """Return the speakers in seat order, including a partial setup."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT seat, name, voice FROM chatroom.chat_seat WHERE owner = %s ORDER BY seat", (owner,))
        return cur.fetchall()


def choices(conn: Connection, owner: str) -> dict[str, list[str]]:
    """Remove taken choices and names that could be mistaken for the room's owner."""
    taken = seats(conn, owner)
    used = {s["name"].lower() for s in taken}
    details = conn.execute(
        "SELECT first_name FROM planner.console_user WHERE email = %s "
        "UNION ALL SELECT login FROM planner.github_connection WHERE lower(identity) = %s",
        (owner, owner),
    ).fetchall()
    for value in (owner, *(row[0] for row in details)):
        used.update(re.findall("[a-z]+", (value or "").lower()))
    return {
        "names": [n for n in check_settings() if n.lower() not in used],
        "voices": [v for v in VOICES if v not in {s["voice"] for s in taken}],
    }


def pick(conn: Connection, owner: str, seat: int, offered: dict, answer: dict) -> None:
    """Keep the first pick still free under the room lock, never replacing an earlier winner."""
    if any(s["seat"] == seat for s in seats(conn, owner)):
        return
    free = choices(conn, owner)
    if not isinstance(answer, dict) or answer.keys() != offered.keys():
        raise errors.OutsideError()
    chosen = {}
    for key, options in offered.items():
        order = answer[key]
        if not isinstance(order, list) or any(v not in options for v in order) or len(set(order)) != len(order):
            raise errors.OutsideError()
        chosen[key] = next((v for v in order if v in free[key]), None)
        if not chosen[key]:
            raise errors.OutsideError()
    conn.execute(
        "INSERT INTO chatroom.chat_seat (owner, seat, name, voice) VALUES (%s, %s, %s, %s)",
        (owner, seat, chosen["names"], chosen["voices"]),
    )
