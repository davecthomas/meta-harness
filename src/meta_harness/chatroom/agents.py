"""Consent and the room's durable work queue. Only a committed claim can dispatch a model call."""

import logging
from functools import partial

from psycopg import Connection

from meta_harness import ai, db, display, errors, owners, passes
from meta_harness.chatroom import changes, model, notes, repos, store, tools, turns, voices

log = logging.getLogger(__name__)
CHANGED = "This setting changed. Check it before trying again."
SETUP_FAILED = "Some agents still need names. Another try counts toward both Agent Chat limits."
# How many posts in a row a room may lose before its page says so.
LOST = 3
# How a turn ended when the model gave nothing to post.
UNANSWERED = "unanswered"
# How a turn ended when what it was about had changed, such as access to the repo or a proposal settled meanwhile.
UNVERIFIED = "unverified"
TROUBLE = {
    UNANSWERED: "The AI model gave your architects nothing to post about the last {n} updates. They try again at the next one.",
    "failed": "Muxxy couldn't post what your architects said about the last {n} updates. The fault is in Muxxy, so there "
    "is nothing for you to change.",
}


def _off(conn: Connection, owner: str) -> None:
    conn.execute(
        "UPDATE chatroom.chat_room SET enabled = false, generation = generation + 1, confirmed_model = NULL, "
        "enabled_at = NULL WHERE owner = %s",
        (owner,),
    )
    conn.execute(
        "UPDATE chatroom.chat_turn SET state = 'skipped', outcome = 'canceled' "
        "WHERE owner = %s AND state IN ('queued', 'claimed')",
        (owner,),
    )
    conn.execute(
        "UPDATE chatroom.chat_note SET state = 'skipped', text = NULL WHERE owner = %s AND state = 'pending'",
        (owner,),
    )
    store.bump(conn, owner)


def _room(conn: Connection, owner: str, settings: dict) -> dict:
    """End consent only for a known change. A failed read pauses work without erasing it."""
    room = store.lock(conn, owner)
    changed = settings["model"] and settings["model"] != room["confirmed_model"]
    if room["enabled"] and (settings.get("invalid") or changed):
        if changed:
            settings["problem"] = model.MODEL_CHANGED
        _off(conn, owner)
        room = store.lock(conn, owner)
    return room


def _pending(conn: Connection, owner: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM chatroom.chat_turn WHERE owner = %s AND kind = 'name' "
            "AND state IN ('queued','claimed') LIMIT 1",
            (owner,),
        ).fetchone()
    )


def _activity(conn: Connection, room: dict) -> str | None:
    """Explain the latest run update without reading the note or exposing the task or provider's response."""
    if not room["enabled"]:
        return None
    row = conn.execute(
        """SELECT CASE WHEN t.state IN ('queued', 'claimed') THEN 'pending'
                       WHEN t.outcome IS NOT NULL THEN t.outcome
                       WHEN r.ended_at IS NULL THEN 'waiting'
                       ELSE 'no_report' END
             FROM chatroom.chat_run r LEFT JOIN chatroom.chat_turn t USING (owner, start_event_id)
            WHERE r.owner = %s AND r.generation = %s AND r.started_at >= %s
            ORDER BY coalesce(t.due_at, r.started_at) DESC, t.claimed_at DESC LIMIT 1""",
        (room["owner"], room["generation"], room["enabled_at"]),
    ).fetchone()
    return row[0] if row else "no_run"


def _lost(conn: Connection, room: dict) -> tuple[int, str]:
    """How many turns in a row the room lost up to now, and how the last of them ended."""
    count, last = conn.execute(
        """SELECT count(*), (array_agg(outcome ORDER BY claimed_at DESC))[1] FROM chatroom.chat_turn
            WHERE owner = %(owner)s AND generation = %(generation)s AND kind <> 'name'
              AND outcome IN ('failed', 'unanswered')
              AND claimed_at > coalesce((SELECT max(claimed_at) FROM chatroom.chat_turn
                    WHERE owner = %(owner)s AND generation = %(generation)s AND outcome IN ('answered', 'quiet')),
                  '-infinity')""",
        {"owner": room["owner"], "generation": room["generation"]},
    ).fetchone() or (0, None)
    return count, last or ""


def _trouble(conn: Connection, room: dict) -> str | None:
    """What the page says while the room keeps losing posts. None: it doesn't."""
    count, last = _lost(conn, room)
    return TROUBLE[last].format(n=display.number(count)) if room["enabled"] and count >= LOST else None


def status(owner: str) -> dict:
    """Read the four permanent seats and the settings the owner would be confirming now."""
    settings = model.status(owner)
    with db.session() as conn:
        room = _room(conn, owner, settings)
        agents = voices.seats(conn, owner)
        failed = room["enabled"] and len(agents) < 4 and not _pending(conn, owner)
        return {
            "model": settings["model"],
            "day": settings["day"],
            "month": settings["month"],
            "enabled": room["enabled"],
            "revision": room["revision"],
            "generation": room["generation"],
            "agents_available": True,
            "agents": agents,
            "activity": _activity(conn, room),
            "setup_failed": failed,
            "problem": settings["problem"] or (SETUP_FAILED if failed else None),
            "trouble": _trouble(conn, room),
        }


async def configure(
    owner: str, role: str, enabled: bool, generation: int, model_name: str, request_id: str, retry: bool = False
) -> dict:
    """Commit consent and any missing naming invitations. A timer cannot initiate or retry setup."""
    settings = model.status(owner)
    keys = {s: f"name:{request_id}:{s}" for s in voices.SEATS}
    with db.session() as conn:
        room = _room(conn, owner, settings)
        if settings["problem"] and enabled:
            # Keep a revocation even when the request that discovered it cannot proceed.
            conn.commit()
            raise errors.NotNow(settings["problem"])
        seen = (
            conn.execute(
                "SELECT generation FROM chatroom.chat_turn WHERE owner = %s AND trigger_key = ANY(%s) LIMIT 1",
                (owner, list(keys.values())),
            ).fetchone()
            if enabled
            else None
        )
        same = room["enabled"] == enabled and (not enabled or retry or model_name == room["confirmed_model"])
        if retry and (not enabled or not room["enabled"]):
            raise errors.NotNow(CHANGED)
        if enabled and not (request_id or "").strip():
            raise errors.YoursToFix("Try again with a new request.")
        if seen and (not same or seen[0] != room["generation"]):
            raise errors.NotNow(CHANGED)
        # Re-enabling four named seats creates no naming turns. A lost response can still be retried.
        repeated = same and not retry and generation + 1 == room["generation"]
        if generation != room["generation"] and not repeated:
            raise errors.NotNow(CHANGED)
        if not enabled:
            if room["enabled"]:
                _off(conn, owner)
        elif not seen and (retry or not room["enabled"]):
            if not retry:
                if not model_name or model_name != settings["model"]:
                    raise errors.NotNow(CHANGED)
                conn.execute(
                    "UPDATE chatroom.chat_room SET enabled = true, enabled_at = now(), generation = generation + 1, "
                    "confirmed_model = %s, role = %s WHERE owner = %s",
                    (model_name, role, owner),
                )
                store.bump(conn, owner)
                room = store.lock(conn, owner)
            named = {s["seat"] for s in voices.seats(conn, owner)}
            previous = conn.execute(
                "SELECT 1 FROM chatroom.chat_turn WHERE owner = %s AND kind = 'name' LIMIT 1", (owner,)
            ).fetchone()
            if (retry or not previous) and len(named) < 4 and not _pending(conn, owner):
                for seat, key in keys.items():
                    if seat not in named:
                        turns.queue(conn, room, "name", key, seat)
                if retry:
                    store.bump(conn, owner)
        elif not same:
            raise errors.NotNow(CHANGED)
    return status(owner)


def invite(conn: Connection, owner: str, entry: dict, *, ask_any: bool = False) -> None:
    """Called only in the transaction adding a new human entry."""
    if entry.get("seat") is None:
        turns.invite(conn, owner, entry, ask_any=ask_any)


def _current(conn: Connection, t: dict) -> bool:
    """Check generation and claim attempt under the same lock as dispatch or publication."""
    room = store.lock(conn, t["owner"])
    return (
        room["enabled"]
        and room["generation"] == t["generation"]
        and bool(
            conn.execute(
                "SELECT 1 FROM chatroom.chat_turn WHERE owner = %s AND id = %s AND state = 'claimed' AND attempts = %s",
                (t["owner"], t["id"], t["attempts"]),
            ).fetchone()
        )
    )


def _finish(conn: Connection, t: dict, outcome: str) -> None:
    owner = t["owner"]
    state = "skipped" if outcome in ("failed", UNANSWERED, UNVERIFIED) else "done"
    conn.execute(
        "UPDATE chatroom.chat_turn SET state = %s, outcome = %s WHERE owner = %s AND id = %s",
        (state, outcome, owner, t["id"]),
    )
    if t["kind"] == "name" and state == "skipped":
        conn.execute(
            "UPDATE chatroom.chat_turn SET state = 'skipped', outcome = 'canceled' "
            "WHERE owner = %s AND kind = 'name' AND state = 'queued'",
            (owner,),
        )
    if t["kind"] == "note" and t["source_key"] == t["start_event_id"]:
        conn.execute(
            "UPDATE chatroom.chat_note SET state = %s, text = NULL WHERE owner = %s AND start_event_id = %s",
            (state, owner, t["start_event_id"]),
        )
    store.bump(conn, owner)
    log.info("Chatroom %s ended: %s", t["kind"], outcome)


def _claim(owner: str, seen: list[str]) -> dict | None:
    """Serialize one room, giving direct questions priority and reserving each note by its opening event."""
    settings = model.status(owner)
    with db.session() as conn:
        room = _room(conn, owner, settings)
        if not room["enabled"] or settings["problem"]:
            return None
        for held in turns.rows(
            conn,
            "SELECT *, claimed_at < now() - interval '2 minutes' AS stale FROM chatroom.chat_turn "
            "WHERE owner = %s AND state = 'claimed'",
            owner,
        ):
            if not held["stale"]:
                return None
            if held["outcome"] == "sent":
                _finish(conn, held, "failed")
            else:
                conn.execute(
                    "UPDATE chatroom.chat_turn SET state = 'queued' WHERE owner = %s AND id = %s", (owner, held["id"])
                )
        if len(voices.seats(conn, owner)) == 4:
            turns.queue_notes(conn, room)
        jobs = turns.rows(
            conn,
            "UPDATE chatroom.chat_turn SET state = 'claimed', claimed_at = now(), attempts = attempts + 1 "
            "WHERE owner = %s AND id = (SELECT id FROM chatroom.chat_turn WHERE owner = %s AND generation = %s "
            "AND state = 'queued' AND due_at <= now() AND NOT (id = ANY(%s)) "
            "ORDER BY (kind = 'direct') DESC, due_at, seat, id LIMIT 1) RETURNING *",
            owner,
            owner,
            room["generation"],
            seen,
        )
        if not jobs:
            return None
        t = jobs[0]
        t["model"] = room["confirmed_model"]
        if t["kind"] == "note":
            run = turns.rows(
                conn,
                "SELECT n.text AS note, r.task_id, r.run_id, r.role, r.account_id, r.visibility "
                "FROM chatroom.chat_run r LEFT JOIN chatroom.chat_note n "
                "ON n.owner = r.owner AND n.start_event_id = r.start_event_id "
                "AND n.start_event_id = %s AND n.state = 'pending' "
                "WHERE r.owner = %s AND r.start_event_id = %s",
                t["source_key"],
                owner,
                t["start_event_id"],
            )
            t.update(run[0])
            t["report_key"] = t["source_key"] if t["note"] is None else ""
        return t


def _dispatch(conn: Connection, t: dict) -> None:
    """After this commit even a crash must not buy the same call again."""
    conn.execute("UPDATE chatroom.chat_turn SET outcome = 'sent' WHERE owner = %s AND id = %s", (t["owner"], t["id"]))


async def _access(scopes: list[dict]) -> None:
    for scope in scopes:
        await repos.check({k: scope[k] for k in store.SCOPE})


async def _name(t: dict, role: str) -> None:
    owner = t["owner"]
    with db.session() as conn:
        if not _current(conn, t):
            return
        offered = voices.choices(conn, owner)
        prompt, schema = tools.naming(offered)
        _dispatch(conn, t)
    answer, _ = await model.ask(owner, role, "", t["model"], prompt, schema)
    settings = model.status(owner)
    with db.session() as conn:
        _room(conn, owner, settings)
        if _current(conn, t):
            voices.pick(conn, owner, t["seat"], offered, answer)
            _finish(conn, t, "named")


def _later(t: dict) -> None:
    """A private note can precede its evidence. A report we already saw may have been superseded."""
    with db.session() as conn:
        if not _current(conn, t):
            return
        if (
            t["report_key"]
            or conn.execute(
                "SELECT 1 FROM chatroom.chat_run WHERE owner = %s AND start_event_id = %s AND ended_at < now() - %s",
                (t["owner"], t["start_event_id"], notes.GRACE),
            ).fetchone()
        ):
            _finish(conn, t, UNVERIFIED)
        else:
            conn.execute(
                "UPDATE chatroom.chat_turn SET state = 'queued', claimed_at = NULL, due_at = now() "
                "WHERE owner = %s AND id = %s",
                (t["owner"], t["id"]),
            )


async def _evidence(t: dict) -> list[dict]:
    return await notes.evidence(t["owner"], t["start_event_id"], report_key=t["report_key"])


async def _speak(t: dict, role: str) -> None:
    owner = t["owner"]
    evidence = []
    if t["kind"] == "note":
        evidence = await _evidence(t)
        if not evidence:
            _later(t)
            return
        t["repo_name"] = evidence[0]["repo_name"]
        t["title"] = evidence[0].get("task", "")
        if t["report_key"]:
            t["note"] = evidence[0]["text"]
        if not t["note"] or any(s[k] != t[k] for s in evidence for k in ("role", "task_id", "run_id")):
            raise errors.NotNow()
        scope_keys = ("start_event_id", "repo_id", "account_id", "visibility")
        if any(k in s and s[k] != t[k] for s in evidence for k in scope_keys):
            raise errors.NotNow()
    with db.session() as conn:
        scopes = turns.access(conn, t)
    await _access(scopes)
    with db.session() as conn:
        if not _current(conn, t):
            return
        invitation = turns.context(conn, t, scopes, evidence)
        prompt, schema = invitation.request()
        _dispatch(conn, t)
    repo = scopes[0]["repo_name"] if len(scopes) == 1 else ""
    about = {"goal_id": evidence[0].get("goal_id") or "", "task_id": t["task_id"]} if evidence else {}
    answer, made_by = await model.ask(owner, role, repo, t["model"], prompt, schema, **about)
    post = invitation.read(answer)
    if post:
        if t["kind"] == "note" or post["kind"] == "insight":
            quote = "\n".join(invitation.sources[i - 1]["text"] for i in post["sources"])
            post["evidence"] = tools.excerpt(quote, store.LIMITS["evidence"])
        for key in store.LIMITS.keys() & post.keys():
            if post[key]:
                post[key] = await model.prepare(post[key])
    settings = model.status(owner)
    with db.session() as conn:
        _room(conn, owner, settings)
        if not _current(conn, t):
            return
        if post and scopes != turns.access(conn, t):
            raise errors.NotNow()
        posted = post and turns.publish(conn, t, scopes, invitation, post, made_by)
        _finish(conn, t, "answered" if posted else "quiet")


def _ended(err: Exception) -> str:
    """The outcome a failure leaves. One that is neither the model's nor a change in the room is Muxxy's own."""
    if isinstance(err, errors.OutsideError):
        return UNANSWERED
    return UNVERIFIED if isinstance(err, errors.NotNow) else "failed"


async def _job(t: dict, role: str) -> None:
    try:
        if t["kind"] == "name":
            await _name(t, role)
        else:
            await _speak(t, role)
    except Exception as err:  # A provider or database error may contain the private text.
        # The class name stays inside the log call: it is for the log and never for a person.
        code = f" ({err.reason})" if isinstance(err, tools.Rejected) else ""
        if isinstance(err, ai.AiError) and err.finish:
            # Why the model stopped: "length" is an answer cut off at its token limit.
            code = f" ({err.finish})"
        log.warning("Chatroom %s failed: %s", t["kind"], type(err).__name__ + code, extra={"problem": "work"})
        # The model answered with nothing to post, so the post is still owed a reply. No other failure buys another call.
        unposted = t["kind"] == "auto" and isinstance(err, tools.Rejected)
        with db.session() as conn:
            if _current(conn, t):
                _finish(conn, t, _ended(err))
                if (lost := _lost(conn, t)) and lost[0] >= LOST:
                    log.error("Chatroom lost its last %s posts in a row", lost[0], extra={"problem": "defect"})
                if unposted:
                    turns.invite(conn, t["owner"], store.get(conn, t["owner"], t["parent_id"]), successor=True)


async def run(owner: str, role: str) -> None:
    """Take the room's turns one after another in the caller's owner work, and tell the console of each as it ends. A
    wake alone never creates a conversation."""
    if not owner or owners.is_system(owner) or owner != owners.asking():
        return
    seen: list[str] = []
    while t := _claim(owner, seen):
        seen.append(t["id"])
        await passes.part("chatroom turn", partial(_job, t, role))
        await passes.part("announce Chatroom", partial(changes.announce, owner))
