"""Invitations, scoped context and the single append a speaker can make. All writes hold the room lock."""

import secrets
from collections import defaultdict
from dataclasses import asdict
from typing import LiteralString
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import errors
from meta_harness.call_provenance import CallProvenance
from meta_harness.chatroom import store, tools, voices
from meta_harness.planner import muxxy_devs


def rows(conn: Connection, query: LiteralString, *args: object) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, args)
        return cur.fetchall()


def queue(conn: Connection, room: dict, kind: str, key: str, seat: int | None, parent: dict | None = None) -> None:
    """Save the invitation in the transaction that created it."""
    entry = parent or {}
    conn.execute(
        "INSERT INTO chatroom.chat_turn (owner, id, generation, kind, trigger_key, seat, root_id, parent_id, repo_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (owner, trigger_key) DO NOTHING",
        (
            room["owner"],
            uuid4().hex,
            room["generation"],
            kind,
            key,
            seat,
            entry.get("root_id"),
            entry.get("id"),
            entry.get("repo_id"),
        ),
    )


def queue_notes(conn: Connection, room: dict, reports: list[tuple[str, str]] | None = None) -> int:
    """Reserve private notes and live reports by the same key. Only the speaker reads their verified text."""
    if not room["enabled"]:
        return 0
    return conn.execute(
        """INSERT INTO chatroom.chat_turn
               (owner, id, trigger_key, generation, start_event_id, repo_id, source_key, kind, due_at)
           SELECT r.owner, gen_random_uuid()::text, 'note:' || due.source_key, r.generation,
                  r.start_event_id, r.repo_id, due.source_key, 'note', due.received_at
           FROM chatroom.chat_run r JOIN (
               SELECT start_event_id, start_event_id AS source_key, received_at
               FROM chatroom.chat_note WHERE owner = %s AND state = 'pending'
               UNION ALL
               SELECT start_id, source_id, now() FROM unnest(%s::text[], %s::text[]) u(start_id, source_id)
           ) due USING (start_event_id)
           WHERE r.owner = %s AND r.generation = %s AND r.started_at >= %s
           ON CONFLICT DO NOTHING""",
        (
            room["owner"],
            [start for start, _ in reports or ()],
            [key for _, key in reports or ()],
            room["owner"],
            room["generation"],
            room["enabled_at"],
        ),
    ).rowcount


def pick(seats: list[int]) -> int:
    """Choose who replies when nobody was asked. Random, so the same seat doesn't always speak next."""
    return secrets.choice(seats)


def _slots(conn: Connection, owner: str, parent: dict, skip: str = "") -> tuple[int, list[int]]:
    """Number the thread's next automatic reply and list the seats that may take it, none when the thread is full.

    Attempts count across consent changes, failed calls included. The last author and a seat that already tried this
    post are always left out. The first author and a seat already used in this round get a turn only when nobody else
    is left, so a post in a thread with room is still answered.
    """
    root = parent["root_id"]
    used = conn.execute(
        "SELECT id, seat, parent_id FROM chatroom.chat_turn WHERE owner = %s AND root_id = %s "
        "AND (kind = 'auto' OR (kind = 'note' AND parent_id IS NOT NULL)) "
        "ORDER BY CASE WHEN kind = 'note' THEN claimed_at ELSE due_at END, id",
        (owner, root),
    ).fetchall()
    # Another invitation can arrive while this one is answering. An already
    # reserved slot stays in the same round, regardless of how many follow it.
    slot = next((i for i, (job, *_) in enumerate(used, 1) if job == skip), len(used) + 1)
    if slot > 5 or (
        slot > 3
        and not conn.execute(
            "SELECT 1 FROM chatroom.chat_entry WHERE owner = %s AND root_id = %s AND kind = 'proposal' LIMIT 1",
            (owner, root),
        ).fetchone()
    ):
        return slot, []
    authors = conn.execute(
        "SELECT (SELECT seat FROM chatroom.chat_entry WHERE owner = %s AND id = %s), seat "
        "FROM chatroom.chat_entry WHERE owner = %s AND root_id = %s ORDER BY seq DESC LIMIT 1",
        (owner, root, owner, root),
    ).fetchone()
    if not authors:
        return slot, []
    first, last = authors
    tried = {seat for job, seat, post in used if post == parent["id"] and job != skip}
    able = [s for s in voices.SEATS if s not in {last, parent.get("seat"), *tried}]
    spoke = {seat for job, seat, _ in (used[:3] if slot <= 3 else used[3:]) if job != skip}
    if slot <= 3:
        spoke.add(first)
    return slot, [s for s in able if s not in spoke] or able


def _proposal(conn: Connection, owner: str, parent: dict) -> dict | None:
    """Only the nearest proposal on this branch can end this discussion."""
    found = rows(
        conn,
        "WITH RECURSIVE branch AS ("
        " SELECT id, parent_id, kind FROM chatroom.chat_entry WHERE owner = %s AND id = %s"
        " UNION ALL SELECT e.id, e.parent_id, e.kind FROM branch b JOIN chatroom.chat_entry e"
        " ON e.owner = %s AND e.id = b.parent_id AND e.root_id = %s WHERE b.kind <> 'proposal')"
        " SELECT b.id, d.id IS NOT NULL AS settled FROM branch b LEFT JOIN chatroom.chat_entry d"
        " ON d.owner = %s AND d.proposal_id = b.id WHERE b.kind = 'proposal'",
        owner,
        parent["id"],
        owner,
        parent["root_id"],
        owner,
    )
    return found[0] if found else None


def invite(conn: Connection, owner: str, entry: dict, *, successor: bool = False, ask_any: bool = False) -> None:
    """Invite the speaker the owner asked for or reserve one automatic slot. Prose never requests a turn.

    With ask_any, the agent the owner replied to answers. For any other message the model picks who does.
    """
    room = store.lock(conn, owner)
    if not room["enabled"] or len(voices.seats(conn, owner)) != 4:
        return
    pair = entry.get("pair")
    if (pair and pair.get("stopped_at")) or entry["kind"] == "decision":
        return
    if not entry.get("seat") and (entry.get("ask") or ask_any) and entry["kind"] == "message":
        seat = entry["ask"]
        if not seat and entry["parent_id"]:
            seat = store.get(conn, owner, entry["parent_id"])["seat"]
        queue(conn, room, "direct", f"direct:{entry['id']}", seat, entry)
        return
    if not successor and entry["kind"] == "message" and (not pair or entry.get("parent_id")):
        return
    if (_proposal(conn, owner, entry) or {}).get("settled"):
        return
    slot, eligible = _slots(conn, owner, entry)
    if eligible:
        seat = entry["ask"] if entry.get("ask") in eligible else pick(eligible)
        queue(conn, room, "auto", f"auto:{entry['root_id']}:{slot}", seat, entry)


def _same(a: dict, b: dict) -> bool:
    return all(a[k] == b[k] for k in ("repo_id", "account_id", "visibility"))


def access(conn: Connection, t: dict) -> list[dict]:
    """The scopes to recheck outside the lock, including both exact grants for a comparison."""
    owner = t["owner"]
    if t["kind"] == "note":
        run = rows(
            conn,
            "SELECT r.repo_id, r.account_id, r.visibility FROM chatroom.chat_run r "
            "LEFT JOIN chatroom.chat_note n USING (owner, start_event_id) "
            "WHERE r.owner = %s AND r.start_event_id = %s AND r.generation = %s AND (%s OR n.state = 'pending') "
            "AND r.task_id = %s AND r.run_id = %s AND r.role = %s AND r.repo_id = %s",
            owner,
            t["start_event_id"],
            t["generation"],
            bool(t["report_key"]),
            t["task_id"],
            t["run_id"],
            t["role"],
            t["repo_id"],
        )
        if not run or not t["repo_name"] or not _same(run[0], t):
            raise errors.NotNow()
        return [{**run[0], "repo_name": t["repo_name"]}]
    parent = {"id": t["parent_id"], "root_id": t["root_id"]}
    scope = store.scope(conn, owner, t["parent_id"])
    if (
        scope["repo_id"] != t["repo_id"]
        or not conn.execute(
            "SELECT 1 FROM chatroom.chat_entry WHERE owner = %s AND id = %s AND root_id = %s",
            (owner, t["parent_id"], t["root_id"]),
        ).fetchone()
    ):
        raise errors.NotNow()
    if t["kind"] == "auto" and (_proposal(conn, owner, parent) or {}).get("settled"):
        raise errors.NotNow()
    pair = rows(conn, "SELECT * FROM chatroom.chat_pair WHERE owner = %s AND root_id = %s", owner, t["root_id"])
    if not pair:
        return [scope]
    grant = pair[0]
    if grant["stopped_at"] or grant["second_repo_id"] == scope["repo_id"]:
        raise errors.NotNow()
    scopes = []
    for key in ("first_id", "second_id"):
        if not conn.execute(
            "SELECT 1 FROM chatroom.chat_entry e LEFT JOIN chatroom.chat_pair p USING (owner, root_id) "
            "WHERE e.owner = %s AND e.id = %s AND e.kind = 'insight' AND p.root_id IS NULL",
            (owner, grant[key]),
        ).fetchone():
            raise errors.NotNow()
        scopes.append({**store.scope(conn, owner, grant[key]), "insight": grant[key]})
    if not _same(scope, scopes[0]) or scopes[1]["repo_id"] != grant["second_repo_id"]:
        raise errors.NotNow()
    if muxxy_devs.why_not_together(owner, [s["repo_name"] for s in scopes], conn=conn):
        raise errors.NotNow()
    return scopes


def _history(conn: Connection, t: dict, scope: dict, mixed: bool) -> list[dict]:
    """Filter by owner and immutable repo scope before scoring, counting or reading any words."""
    return rows(
        conn,
        "SELECT e.* FROM chatroom.chat_entry e LEFT JOIN chatroom.chat_pair p USING (owner, root_id) "
        "WHERE e.owner = %s AND e.repo_id = %s AND e.account_id = %s AND e.visibility = %s "
        "AND ((%s AND p.root_id = %s AND p.stopped_at IS NULL) OR (NOT %s AND p.root_id IS NULL)) "
        "AND (%s OR e.root_id = %s OR e.kind <> 'message') ORDER BY seq DESC",
        t["owner"],
        scope["repo_id"],
        scope["account_id"],
        scope["visibility"],
        mixed,
        t["root_id"],
        mixed,
        t["kind"] == "note",
        t["root_id"],
    )


def _terms(row: dict) -> set[str]:
    return set(tools.words(" ".join(row.get(k) or "" for k in ("subject", "topic", "text", "why", "alternative"))))


def _matches(conn: Connection, t: dict, history: list[dict], sources: list[dict]) -> list[dict]:
    """Rank ordinary threads by shared words. A common task or path only breaks ties."""
    wanted = set(tools.words(t["note"] + " " + t["title"]))
    paths = {s["path"] for s in sources if s.get("path")}
    by_thread: dict[str, list[dict]] = defaultdict(list)
    for entry in history:
        by_thread[entry["root_id"]].append(entry)

    def score(thread: list[dict]) -> tuple[int, bool, bool, int]:
        shared = set().union(*(_terms(e) & wanted for e in thread))
        task = any(e["source"].get("task_id") == t["task_id"] for e in thread)
        file = any(paths.intersection(e["source"].get("files", [])) for e in thread)
        return len(shared), task, file, thread[0]["seq"]

    matches = []
    for thread in sorted(by_thread.values(), key=score, reverse=True)[:5]:
        latest, root = thread[0], thread[-1]
        if root["parent_id"] or not score(thread)[0]:
            continue
        _, eligible = _slots(conn, t["owner"], latest)
        if (_proposal(conn, t["owner"], latest) or {}).get("settled"):
            eligible = []
        matches.append(
            {
                "id": latest["id"],
                "root_id": root["id"],
                "seq": latest["seq"],
                "eligible": eligible,
                "subject": root["subject"],
                "category": root["category"],
                "topic": root["topic"],
                "text": latest["text"],
            }
        )
    return matches


def context(conn: Connection, t: dict, scopes: list[dict], evidence: list[dict]) -> tools.Invitation:
    """Build fresh lookup tables, including only the two referenced insights in a mixed thread."""
    owner = t["owner"]
    speakers = voices.seats(conn, owner)
    if len(speakers) != 4:
        raise errors.NotNow()
    mixed = len(scopes) == 2
    history = _history(conn, t, scopes[0], mixed)
    if t["kind"] == "note":
        return tools.Invitation(speakers, None, t["note"], evidence, _matches(conn, t, history, evidence))
    thread = {e["id"]: e for e in history if e["root_id"] == t["root_id"]}
    parent, root = thread[t["parent_id"]], thread[t["root_id"]]
    proposal = _proposal(conn, owner, parent)
    chosen = {parent["id"]: parent, root["id"]: root}
    if proposal:
        chosen[proposal["id"]] = thread[proposal["id"]]
    if mixed:
        for scope in scopes:
            chosen[scope["insight"]] = store.get(conn, owner, scope["insight"])
    wanted = _terms(root) | _terms(parent)
    related = [e for e in history if e["id"] not in thread and wanted & _terms(e)]
    related.sort(key=lambda e: len(wanted & _terms(e)), reverse=True)
    if t["kind"] == "auto":
        _, eligible = _slots(conn, owner, parent, t["id"])
        if not eligible:
            raise errors.NotNow()
        t["seat"] = next((s for s in (parent["ask"], t["seat"]) if s in eligible), None) or pick(eligible)
        conn.execute(
            "UPDATE chatroom.chat_turn SET seat = %s WHERE owner = %s AND id = %s", (t["seat"], owner, t["id"])
        )
    required = len(chosen)
    chosen.update(thread)
    chosen.update({e["id"]: e for e in related})
    return tools.Invitation(
        speakers, t["seat"], sources=list(chosen.values()), required=required, owed=t["kind"] == "auto"
    )


def attribution(t: dict, cited: list[dict]) -> tuple[dict, list[str]]:
    """Keep only verified metadata, never note text or model-provided identifiers."""
    if t["kind"] != "note":
        ids = [s["id"] for s in cited]
        return {"entries": ids}, ids
    source: dict = {
        k: tools.excerpt(str(cited[0][k]), 300)
        for k in ("role", "task_id", "run_id", "goal_id", "model", "at", "issue", "task")
        if cited[0].get(k)
    }
    if t["title"] and not source.get("task"):
        source["task"] = tools.excerpt(t["title"], 120)
    if cited[0].get("call"):
        source["call"] = cited[0]["call"]
    source["files"] = list(dict.fromkeys(tools.excerpt(s["path"], 300) for s in cited if s.get("path")))
    ids = list(dict.fromkeys(str(s["event_id"]) for s in cited if s.get("event_id")))
    source["event_ids"] = ids
    return source, ids or [t["start_event_id"]]


def _cites(entry: dict) -> dict:
    """What a saved post cites, less the call that wrote it, which no two posts share."""
    return {key: value for key, value in entry["source"].items() if key != store.MADE_BY}


def publish(
    conn: Connection,
    t: dict,
    scopes: list[dict],
    invitation: tools.Invitation,
    answer: dict,
    fields: dict,
    made_by: CallProvenance,
) -> dict:
    """Check the exact destination and remaining slots again, then save the post and successor together. made_by: the
    model call that wrote the post, kept in its source beside the call of the run it cites."""
    owner, scope = t["owner"], scopes[0]
    parent_id, root_id = t["parent_id"], t["root_id"]
    if t["kind"] == "note" and "parent" in answer:
        match = invitation.matches[answer["parent"] - 1]
        parent_id = match["id"]
        if conn.execute(
            "SELECT max(seq) FROM chatroom.chat_entry WHERE owner = %s AND root_id = %s", (owner, match["root_id"])
        ).fetchone() != (match["seq"],):
            raise errors.NotNow()
    if parent_id:
        parent = store.get(conn, owner, parent_id)
        root_id = parent["root_id"]
        target = store.scope(conn, owner, parent_id)
        if not _same(scope, target) or bool(parent.get("pair")) != (len(scopes) == 2):
            raise errors.NotNow()
        if t["kind"] != "direct":
            if fields["seat"] not in _slots(conn, owner, parent, t["id"])[1]:
                raise errors.NotNow()
            if (_proposal(conn, owner, parent) or {}).get("settled"):
                raise errors.NotNow()
        scope = target
    history = _history(conn, t, scope, len(scopes) == 2)
    if not parent_id and any(
        tools.words(fields["subject"]) == tools.words(e["subject"] or e["text"]) for e in history if not e["parent_id"]
    ):
        raise errors.NotNow()
    cited = [invitation.sources[i - 1] for i in answer["sources"]]
    source, ids = attribution(t, cited)
    if any(
        tools.words(e["text"]) == tools.words(fields["text"]) and (e["root_id"] == root_id or _cites(e) == source)
        for e in history
    ):
        raise errors.NotNow()
    entry = store.append(
        conn,
        owner,
        {
            **scope,
            **fields,
            "source": {**source, store.MADE_BY: asdict(made_by)},
            "parent_id": parent_id,
            "request_id": f"turn:{t['id']}",
            "start_event_id": t["start_event_id"],
        },
    )
    conn.execute(
        "UPDATE chatroom.chat_turn SET root_id = %s, parent_id = %s, seat = %s, source_ids = %s, entry_id = %s "
        "WHERE owner = %s AND id = %s",
        (entry["root_id"], parent_id, fields["seat"], Jsonb(ids), entry["id"], owner, t["id"]),
    )
    invite(conn, owner, entry, successor=True)
    return entry
