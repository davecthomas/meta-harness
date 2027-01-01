"""The privacy policy and the terms of service, which the sysadmin writes in the console.

    GET    /v1/admin/pages                    both pages' text, and whether each is the one Muxxy ships with
    PUT    /v1/admin/pages/{name}             save a page's text
    DELETE /v1/admin/pages/{name}             go back to the text Muxxy ships with
    POST   /v1/admin/pages/{name}/preview     the page as a visitor would see it, for text not saved yet
    GET    /v1/pages/{name}                   the page as a visitor sees it; the edge asks, for anyone

Google publishes a sign-in screen to accounts outside the organization only when the app links to a privacy
policy. Once it is published, Muxxy's own invitations are all that decide who may sign in, and inviting a
person needs no change in Google Cloud. The two pages are the deployment's own words, so the sysadmin writes
them, in Markdown, and the edge serves them to a visitor who has not signed in, at /privacy and /terms.

The page is drawn here, once, so the console's preview and the public page cannot differ. The text is escaped
before any of it is drawn, and a link may only lead to an http, https or mailto address.
"""

from meta_harness import errors
import html
import re
from collections.abc import Callable
from typing import Any

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import spoken
from psycopg.rows import dict_row
from pydantic import BaseModel, Field


PRIVACY = """# Privacy policy

Muxxy is invite-only.

## What Muxxy keeps

- **Your email address and first name**, from your Google account, and when you last signed in.
- **Your goals, plans, answers and settings**, and the tasks, pull requests and costs of the work.
- **Your model provider keys**, in a secret store. The database holds only each key's last four characters.
- **Your GitHub token**, encrypted, if you connect GitHub.
- **A session cookie.** Muxxy has no advertising or analytics cookies.

## Where it goes

Muxxy shares your data only to do your work.

- **AI model providers** get your goals, issues and code.
- **GitHub** gets code changes, pull requests and comments, in the repositories you choose.
- **Your issue tracker** gets issues and comments, if Muxxy uses one.
- **The cloud provider** stores Muxxy's data.

Muxxy does not sell your data or use it for advertising.

## Who can see it

Each user's goals and work are separate. Administrators see users, settings, costs and logs.

## Removing your data

Remove your keys or disconnect GitHub in Settings. For anything else, ask your administrator.
"""

TERMS = """# Terms of service

By signing in to Muxxy, you agree to these terms.

## Access

Muxxy is invite-only. An administrator can change your role or remove your access.

## Using Muxxy

- You are responsible for your goals and for the repositories and trackers you connect. Muxxy works in your repositories as you.
- Review Muxxy's changes. AI models write them and make mistakes.
- Model providers bill you for calls made with your keys. A goal's budget can stop the goal or only warn you.
- Code Muxxy writes in your repositories is yours.

## Acceptable use

Don't use Muxxy to break the law, harm others, or get around another service's limits. Follow the terms of GitHub, your issue tracker and your model providers.

## The software

Muxxy is open source, under the [Apache License 2.0](https://github.com/davecthomas/meta-harness/blob/main/LICENSE). The service has no warranty and may change or stop.

## Privacy

See the [privacy policy](/privacy).
"""

# Each page: its title, the address the edge serves it at, and the text Muxxy ships with.
PAGES: dict[str, dict[str, str]] = {
    "privacy": {"title": "Privacy policy", "path": "/privacy", "body": PRIVACY},
    "terms": {"title": "Terms of service", "path": "/terms", "body": TERMS},
}
MAX_CHARS = 20000
# The product's tagline, shown under its name on each page, as the console's footer and the invite email show it.
TAGLINE = "The Open Meta-Harness for Converting Ideas to Deployed Code, at Scale"

BOLD = re.compile(r"\*\*(.+?)\*\*")
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
HEADING = re.compile(r"^(#{1,3})\s+(.*)$")
BULLET = re.compile(r"^[-*]\s+(.*)$")
NUMBERED = re.compile(r"^\d+[.)]\s+(.*)$")
# Where a link may lead: another site, a mail address, or a page of this console.
LINKABLE = re.compile(r"^(https?://|mailto:|/[A-Za-z0-9])", re.IGNORECASE)

STYLE = (
    ":root{color-scheme:light dark;--ink:#1d1a26;--soft:#5b5670;--bg:#ffffff;--accent:#670fdc}"
    "@media (prefers-color-scheme:dark){:root{--ink:#ece9f5;--soft:#a9a3bd;--bg:#1a1823;--accent:#b48cff}}"
    "body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,-apple-system,'Segoe UI',sans-serif}"
    "main{max-width:720px;margin:0 auto;padding:32px 16px 64px}"
    "header{display:flex;align-items:center;gap:12px}"
    "header img{width:44px;height:44px;border-radius:10px}"
    "header b{font-size:26px;color:var(--accent)}"
    ".tagline{margin:2px 0 0;color:var(--soft);font-size:13px;font-weight:600}"
    "h1{font-size:28px;margin:28px 0 4px}h2{font-size:19px;margin:28px 0 6px}h3{font-size:16px;margin:20px 0 4px}"
    "a{color:var(--accent)}.soft{color:var(--soft);font-size:14px}"
)


class PageIn(BaseModel):
    body: str = Field(min_length=1, max_length=MAX_CHARS)


def _inline(text: str) -> str:
    """One line's text as HTML: escaped first, then bold and links drawn."""

    def link(found: re.Match[str]) -> str:
        words, address = found.group(1), html.unescape(found.group(2))
        if not LINKABLE.match(address):
            return found.group(0)
        return f'<a href="{html.escape(address, quote=True)}">{words}</a>'

    return LINK.sub(link, BOLD.sub(r"<b>\1</b>", html.escape(text, quote=False)))


def render(markdown: str) -> str:
    """The text as HTML: headings, paragraphs, bulleted and numbered lists, bold and links. Nothing else in the
    text is HTML: a tag typed into it is shown as typed."""
    out: list[str] = []
    paragraph: list[str] = []
    listing: str | None = None

    def close() -> None:
        nonlocal listing
        if paragraph:
            out.append(f"<p>{' '.join(paragraph)}</p>")
            paragraph.clear()
        if listing:
            out.append(f"</{listing}>")
            listing = None

    for raw in markdown.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        heading, bullet, numbered = HEADING.match(line), BULLET.match(line), NUMBERED.match(line)
        if not line:
            close()
        elif heading:
            close()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif bullet or numbered:
            kind = "ul" if bullet else "ol"
            if paragraph or listing != kind:
                close()
                out.append(f"<{kind}>")
                listing = kind
            out.append(f"<li>{_inline((bullet or numbered).group(1))}</li>")  # type: ignore[union-attr]
        else:
            if listing:
                close()
            paragraph.append(_inline(line))
    close()
    return "\n".join(out)


def document(name: str, body: str, saved_at: str | None = None) -> str:
    """The whole page a visitor sees: the Muxxy name and mark, the text, when it last changed, and a way on."""
    page = PAGES[name]
    other = next(p for n, p in PAGES.items() if n != name)
    dated = f'<p class="soft">Last updated {html.escape(saved_at[:10])}</p>' if saved_at else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Muxxy: {html.escape(page['title'])}</title>"
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
        f"<style>{STYLE}</style></head><body><main>"
        '<header><img src="/logo-44.png" alt=""><b>Muxxy</b></header>'
        f'<p class="tagline">{html.escape(TAGLINE)}</p>'
        f"{render(body)}{dated}"
        f'<p class="soft"><a href="{other["path"]}">{html.escape(other["title"])}</a> · '
        '<a href="/">Sign in to Muxxy</a></p>'
        "</main></body></html>"
    )


def _known(name: str) -> str:
    """The page's name, or a 404 that names the pages there are."""
    if name not in PAGES:
        raise errors.NotThere(f"there is no page {name!r}: the pages are {', '.join(PAGES)}")
    return name


def current(conn: psycopg.Connection, name: str) -> dict[str, Any]:
    """One page's text: the sysadmin's when they saved one, else the text Muxxy ships with."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT body, saved_by, saved_at FROM planner.public_page WHERE name = %s", (name,))
        row = cur.fetchone()
    page = PAGES[name]
    found = {"name": name, "title": page["title"], "path": page["path"]}
    if row is None:
        return {**found, "body": page["body"], "shipped": True, "saved_by": None, "saved_at": None}
    return {
        **found,
        "body": row["body"],
        "shipped": False,
        "saved_by": row["saved_by"],
        "saved_at": row["saved_at"].isoformat(),
    }


def register(app: FastAPI, operator: Callable[..., Any], events: Any) -> None:
    """Adds the routes. Every user reads the pages' text under /v1/admin, and only a sysadmin changes it or
    previews a change (access_levels.PUBLIC_PAGES)."""

    @app.get(
        "/v1/admin/pages",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It returns the whole text of the privacy page and the terms page.", never=spoken.Never.TOO_LONG
            )
        ),
    )
    def read(who: str = Depends(operator)) -> dict:
        """Both pages' text."""
        with app.state.pool.connection() as conn:
            return {"pages": [current(conn, name) for name in PAGES], "max_chars": MAX_CHARS}

    @app.put(
        "/v1/admin/pages/{name}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The page is named in the path and no spoken input fills it, so a sysadmin uses the Public pages page in the admin area."
            )
        ),
    )
    def save(name: str, body: PageIn, who: str = Depends(operator)) -> dict:
        """Save a page's text. Visitors see it from the next time they open the page."""
        _known(name)
        if not body.body.strip():
            raise errors.YoursToFix("the page is empty: write its text, or go back to the text Muxxy ships with")
        with app.state.pool.connection() as conn:
            conn.execute(
                "INSERT INTO planner.public_page (name, body, saved_by) VALUES (%s, %s, %s) "
                "ON CONFLICT (name) DO UPDATE SET body = EXCLUDED.body, saved_by = EXCLUDED.saved_by, "
                "saved_at = now()",
                (name, body.body.strip() + "\n", who),
            )
            saved = current(conn, name)
        events.emit("public_page_changed", {"name": name, "shipped": False}, actor=who)
        return saved

    @app.delete(
        "/v1/admin/pages/{name}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The page is named in the path and no spoken input fills it, so a sysadmin uses the Public pages page in the admin area."
            )
        ),
    )
    def reset(name: str, who: str = Depends(operator)) -> dict:
        """Go back to the text Muxxy ships with. With none saved, nothing changes."""
        _known(name)
        with app.state.pool.connection() as conn:
            gone = conn.execute("DELETE FROM planner.public_page WHERE name = %s", (name,))
            now = current(conn, name)
        if gone.rowcount:
            events.emit("public_page_changed", {"name": name, "shipped": True}, actor=who)
        return now

    @app.post(
        "/v1/admin/pages/{name}/preview",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The page is named in the path and no spoken input fills it, so a sysadmin uses the Public pages page in the admin area."
            )
        ),
    )
    def preview(name: str, body: PageIn, who: str = Depends(operator)) -> dict:
        """The page as a visitor would see it with this text, which is not saved."""
        return {"html": document(_known(name), body.body)}

    @app.get(
        "/v1/pages/{name}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It returns the whole privacy page or terms page, which the edge serves to anyone.",
                never=spoken.Never.TOO_LONG,
            )
        ),
    )
    def shown(name: str, who: str = Depends(operator)) -> dict:
        """The page as a visitor sees it. The edge asks for it and serves it to anyone."""
        _known(name)
        with app.state.pool.connection() as conn:
            page = current(conn, name)
        return {"html": document(name, page["body"], page["saved_at"])}
