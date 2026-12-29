"""One private conversation and decision log per person.

Posts cannot be edited. Only cleanup.py can remove whole threads the owner confirmed.
The caller owns the transaction, including any invitation a post creates. It
checks the host and prepares prose *before* taking the room lock. Nothing here
waits on another service. The sequence of an entry is the room revision at
which it appeared, so even two tabs posting at once see the same order.
"""

from typing import Any, LiteralString
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import call_provenance, display, errors, inbound, outbound, owners
from meta_harness.chatroom.categories import CATEGORIES
from meta_harness.planner import muxxy_devs

PAGE = 30
POSTS = ("message", "insight", "proposal")
VERDICTS = ("accept", "decline")
LIMITS = {"text": 600, "evidence": 300, "alternative": 300, "why": 300, "subject": 80, "topic": 60}
SCOPE = ("repo_id", "repo_name", "account_id", "visibility")
# In a post's source: the model call that wrote the post (call_provenance.py).
MADE_BY = "made_by"
CHANGED = "This thread changed. Read the latest replies or decision before you rule."
REPLACED = "A newer decision stands. You can still decline this proposal or propose a change to the new decision."
DECLINED = "Choose an accepted decision."
REUSED = "This post already exists. Start a new post to change the text."
STOPPED = "Agents can no longer read this comparison."
NO_REPLIES = "Agent replies are off. Post without a reply, or turn agents on."


def _owner(conn: Connection, owner: str) -> None:
    """Row rules hold reads. Even the first insert must be the connection user's own."""
    if (
        not owner
        or owners.is_system(owner)
        or owners.is_service_actor(owner)
        or conn.execute("SELECT planner.muxxy_user()").fetchone() != (owner,)
    ):
        raise inbound.NotAllowed("Sign in to open Agent Chat.")


def lock(conn: Connection, owner: str) -> dict:
    """Create the room on first use and serialize its writers until the caller commits."""
    _owner(conn, owner)
    conn.execute("INSERT INTO chatroom.chat_room (owner) VALUES (%s) ON CONFLICT DO NOTHING", (owner,))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM chatroom.chat_room WHERE owner = %s FOR UPDATE", (owner,))
        return inbound.found(cur.fetchone(), "room")


def bump(conn: Connection, owner: str) -> int:
    """Advance a locked room for a change the owner can see."""
    row = conn.execute(
        "UPDATE chatroom.chat_room SET revision = revision + 1 "
        "WHERE owner = %s AND owner = planner.muxxy_user() RETURNING revision",
        (owner,),
    ).fetchone()
    return inbound.found(row, "room")[0]


def overview(conn: Connection, owner: str) -> dict:
    """Read the revision and each saved repo's latest name without creating or locking a room."""
    _owner(conn, owner)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """SELECT room.revision, coalesce((
                   SELECT jsonb_agg(repo ORDER BY lower(repo_name), repo_id)
                     FROM (
                         SELECT DISTINCT ON (repo_id) repo_id, repo_name
                           FROM chatroom.chat_entry WHERE owner = room.owner
                          ORDER BY repo_id, seq DESC
                     ) repo
               ), '[]'::jsonb) AS repos
               FROM chatroom.chat_room room WHERE owner = %s""",
            (owner,),
        )
        return cur.fetchone() or {"revision": 0, "repos": []}


def enabled(conn: Connection, owner: str) -> bool:
    """Whether the owner turned agents on."""
    _owner(conn, owner)
    row = conn.execute("SELECT enabled FROM chatroom.chat_room WHERE owner = %s", (owner,)).fetchone()
    return bool(row and row[0])


def thread(conn: Connection, owner: str, root_id: str) -> list[dict]:
    """Every post of a thread as it was saved, oldest first, for the ADR agent. A comparison's two insights come
    before its own posts."""
    _owner(conn, owner)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT e.* FROM chatroom.chat_entry e LEFT JOIN chatroom.chat_pair pair "
            "ON pair.owner = e.owner AND pair.root_id = %s "
            "WHERE e.owner = %s AND (e.root_id = %s OR e.id IN (pair.first_id, pair.second_id)) "
            "ORDER BY e.root_id = %s, e.seq",
            (root_id, owner, root_id, root_id),
        )
        return cur.fetchall()


def scope(conn: Connection, owner: str, entry_id: str) -> dict:
    """The identity to check outside the transaction, never part of a public entry."""
    _owner(conn, owner)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT repo_id, repo_name, account_id, visibility FROM chatroom.chat_entry WHERE owner = %s AND id = %s",
            (owner, entry_id),
        )
        return inbound.found(cur.fetchone(), "thread")


def _row(conn: Connection, owner: str, entry_id: str, *, for_update: bool = False) -> dict:
    """The original entry and the current status of its links, under the room lock for a change."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT e.*, pair.first_id, pair.second_id, pair.stopped_at, answer.id AS settled_by, "
            "successor.id AS replaced_by FROM chatroom.chat_entry e "
            "LEFT JOIN chatroom.chat_pair pair ON (pair.owner, pair.root_id) = (e.owner, e.root_id) "
            "LEFT JOIN chatroom.chat_entry answer ON (answer.owner, answer.proposal_id) = (e.owner, e.id) "
            "LEFT JOIN chatroom.chat_entry successor ON (successor.owner, successor.replaces_id) = (e.owner, e.id) "
            "AND successor.verdict = 'accept' WHERE e.owner = %s AND e.id = %s"
            + (" FOR UPDATE OF e" if for_update else ""),
            (owner, entry_id),
        )
        return inbound.found(cur.fetchone(), "thread")


# Only these columns leave the service. Neither account IDs nor internal
# source and request keys belong in an API response.
PUBLIC = """
    SELECT e.id, e.seq, e.at, e.repo_id, e.repo_name, e.root_id, e.parent_id,
           e.kind, e.text, e.evidence, e.why, e.alternative, e.verdict, e.proposal_id, e.replaces_id,
           e.seat, e.ask, e.note_type, e.source, root.subject, root.text AS root_text, root.category, root.topic,
           run.task_id, run.role AS source_role, run.run_id,
           answer.id AS settled_by, successor.id AS replaced_by, other.id AS target_replaced_by,
           pair.first_id, pair.second_id, pair.second_repo_id, pair.second_repo_name, pair.stopped_at,
           reply.reply_state, reply.reply_seat,
           draft.answer->>'title' AS title, draft.answer->>'rule' AS rule, draft.decision_id
      FROM chatroom.chat_entry e
      JOIN chatroom.chat_entry root ON (root.owner, root.id) = (e.owner, e.root_id)
      LEFT JOIN chatroom.chat_run run ON (run.owner, run.start_event_id) = (e.owner, e.start_event_id)
      LEFT JOIN chatroom.chat_pair pair ON (pair.owner, pair.root_id) = (e.owner, e.root_id)
      LEFT JOIN chatroom.chat_entry answer ON (answer.owner, answer.proposal_id) = (e.owner, e.id)
      LEFT JOIN chatroom.chat_entry successor ON (successor.owner, successor.replaces_id) = (e.owner, e.id)
           AND successor.verdict = 'accept'
      LEFT JOIN chatroom.chat_entry other ON (other.owner, other.replaces_id) = (e.owner, e.replaces_id)
           AND other.verdict = 'accept'
      LEFT JOIN LATERAL (
        SELECT CASE WHEN state IN ('queued', 'claimed') THEN 'pending' ELSE outcome END AS reply_state,
               seat AS reply_seat
          FROM chatroom.chat_turn
         WHERE owner = e.owner AND parent_id = e.id AND kind = 'direct'
         LIMIT 1
      ) reply ON true
      LEFT JOIN chatroom.chat_draft draft ON (draft.owner, draft.saved_as) = (e.owner, e.id)
"""


def _public(row: dict) -> dict:
    """Show each proposal as it stands now without rewriting it or its earlier decisions."""
    row["at"] = row["at"].isoformat()
    row["opening_line"] = row.pop("root_text").strip().splitlines()[0]
    settled, replaced = row.pop("settled_by"), row.pop("target_replaced_by")
    row["verdict_choices"] = []
    row["state"] = None
    if row["kind"] == "proposal":
        row["state"] = "settled" if settled else "open"
        if not settled:
            row["verdict_choices"] = ["decline"] if replaced else list(VERDICTS)
    elif row["kind"] == "decision":
        row["state"] = "accepted" if row["verdict"] == "accept" else "declined"
    pair = {k: row.pop(k) for k in ("first_id", "second_id", "second_repo_id", "second_repo_name", "stopped_at")}
    if pair["stopped_at"]:
        pair["stopped_at"] = pair["stopped_at"].isoformat()
    row["pair"] = pair if pair["first_id"] else None
    source = row.pop("source")
    # The architect's own call, which wrote the post. The run's call, behind the record it cites, goes with the source.
    row["provenance"] = call_provenance.shown(source.get("made_by"))
    run_id = row.pop("run_id")
    if run_id:
        fields = ("task", "model", "at", "goal_id", "issue", "files", "findings")
        row["source"] = {k: source[k] for k in fields if k in source}
        row["source"]["run_id"] = run_id
        if call := call_provenance.shown(source.get("call")):
            row["source"]["provenance"] = call
    return row


def get(conn: Connection, owner: str, entry_id: str) -> dict:
    """Read one entry with its root's labels and any comparison, including a stopped one."""
    _owner(conn, owner)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(PUBLIC + "WHERE e.owner = %s AND e.id = %s", (owner, entry_id))
        return _public(inbound.found(cur.fetchone(), "thread"))


def several(conn: Connection, owner: str, entry_ids: list[str]) -> list[dict]:
    """Read these entries as `get` does, newest first."""
    _owner(conn, owner)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(PUBLIC + "WHERE e.owner = %s AND e.id = ANY(%s) ORDER BY e.seq DESC", (owner, entry_ids))
        return [_public(row) for row in cur]


def _retry(conn: Connection, owner: str, request_id: str, expected: dict) -> str | None:
    """Match checked fields before testing anything that may have changed since the first save."""
    if not request_id or not request_id.strip():
        raise errors.YoursToFix("Start a new post and try again.")
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT e.*, p.first_id, p.second_id FROM chatroom.chat_entry e "
            "LEFT JOIN chatroom.chat_pair p ON (p.owner, p.root_id) = (e.owner, e.id) "
            "WHERE e.owner = %s AND e.request_id = %s",
            (owner, request_id),
        )
        previous = cur.fetchone()
    if not previous:
        return None
    if previous["first_id"] != expected.get("first_id") or any(previous[k] != v for k, v in expected.items()):
        raise errors.NotNow(REUSED)
    return previous["id"]


def prose(fields: dict, key: str, *, required: bool = False) -> str:
    """Check what would actually be saved, including any change in length after redaction."""
    value = fields.get(key)
    if value is None or value == "":
        if required:
            raise errors.YoursToFix(f"Fill in {key}.")
        return ""
    outbound.require(value, key, outbound.OWN)
    if value.context and value.context.source == outbound.GENERATED and fields.get("seat") is None:
        raise inbound.NotAllowed("Only you can write a decision or post in your name.")
    if (value.context and not value.context.redact) or any(stage.error for stage in value.report):
        raise errors.Fault("Muxxy couldn't check the post. Try again.")
    if not value.strip() or "\0" in value:
        raise errors.YoursToFix(f"Fill in {key}.")
    if len(value) > LIMITS[key]:
        raise errors.YoursToFix(f"Keep {key} to {display.number(LIMITS[key])} characters.")
    return str(value)


def _insert(conn: Connection, owner: str, request_id: str, post: dict) -> str:
    """Append the complete record. All other changes to the thread are derived from these rows."""
    entry_id = uuid4().hex
    values = {
        "owner": owner,
        "id": entry_id,
        "request_id": request_id,
        "seq": bump(conn, owner),
        "root_id": entry_id,
        "parent_id": None,
        "seat": None,
        "ask": None,
        "note_type": None,
        "start_event_id": None,
        "subject": None,
        "topic": None,
        "category": None,
        "verdict": None,
        "proposal_id": None,
        "replaces_id": None,
        "why": "",
        "alternative": "",
        "evidence": "",
        **post,
        "source": Jsonb(post.get("source", {})),
    }
    conn.execute(
        """INSERT INTO chatroom.chat_entry
           (owner, id, request_id, seq, repo_id, repo_name, account_id, visibility, root_id, parent_id, kind,
            text, evidence, why, alternative, verdict, proposal_id, replaces_id, seat, ask, note_type,
            start_event_id, subject, category, topic, source)
           VALUES
           (%(owner)s, %(id)s, %(request_id)s, %(seq)s, %(repo_id)s, %(repo_name)s, %(account_id)s,
            %(visibility)s, %(root_id)s, %(parent_id)s, %(kind)s, %(text)s, %(evidence)s, %(why)s, %(alternative)s,
            %(verdict)s, %(proposal_id)s, %(replaces_id)s, %(seat)s, %(ask)s, %(note_type)s,
            %(start_event_id)s, %(subject)s, %(category)s, %(topic)s, %(source)s)""",
        values,
    )
    return entry_id


def _post(fields: dict) -> dict:
    kind = fields["kind"]
    if kind not in POSTS:
        raise errors.YoursToFix("Choose a listed kind.")
    if fields.get("category") and fields["category"] not in CATEGORIES:
        raise errors.YoursToFix("Choose a listed category.")
    if (fields.get("ask") is not None or fields.get("ask_any")) and kind != "message":
        raise errors.YoursToFix("Post a message to ask an agent.")
    if fields.get("ask") is not None and fields.get("ask_any"):
        raise errors.YoursToFix("Choose either one agent or any agent.")
    if fields.get("replaces_id") and kind != "proposal":
        raise errors.YoursToFix("Post a proposal to change a decision.")
    if fields.get("parent_id") and any(fields.get(k) for k in ("subject", "category", "topic")):
        raise errors.YoursToFix("Only a new thread can have a subject, category or topic.")
    return {
        **{k: fields[k] for k in SCOPE},
        "kind": kind,
        "text": prose(fields, "text", required=True),
        "evidence": prose(fields, "evidence", required=kind == "insight"),
        "why": prose(fields, "why", required=kind in ("insight", "proposal")),
        "alternative": prose(fields, "alternative", required=kind == "proposal"),
        "subject": prose(fields, "subject") or None,
        "topic": prose(fields, "topic") or None,
        "category": fields.get("category") or None,
        "parent_id": fields.get("parent_id") or None,
        "replaces_id": fields.get("replaces_id") or None,
        "seat": fields.get("seat"),
        "ask": fields.get("ask"),
        "note_type": fields.get("note_type"),
        "start_event_id": fields.get("start_event_id"),
        "source": fields.get("source") or {},
    }


def _target(conn: Connection, owner: str, entry: dict) -> dict:
    """Only a decision in this exact thread can be the target of a replacement."""
    target = _row(conn, owner, entry["replaces_id"], for_update=True)
    if target["verdict"] != "accept" or entry.get("root_id") != target["root_id"]:
        raise errors.YoursToFix("Choose an accepted decision in this thread.")
    return target


def _sources(conn: Connection, room: dict, post: dict, parent: dict | None) -> None:
    """Check citations against the destination, not the repo tab the owner last visited."""
    source = post["source"]
    if not (source or post["start_event_id"] or post["note_type"]):
        return
    owner = room["owner"]
    comparison = parent if parent and parent["first_id"] else None
    if not post["seat"]:
        raise errors.YoursToFix("Only an agent can cite a source from a run.")
    if post["start_event_id"]:
        run = conn.execute(
            "SELECT task_id, run_id, role FROM chatroom.chat_run "
            "WHERE owner = %s AND start_event_id = %s AND generation = %s "
            "AND repo_id = %s AND account_id = %s AND visibility = %s",
            (
                owner,
                post["start_event_id"],
                room["generation"],
                post["repo_id"],
                post["account_id"],
                post["visibility"],
            ),
        ).fetchone()
        if comparison or run != (source.get("task_id"), source.get("run_id"), source.get("role")):
            raise errors.NotNow("This run no longer matches the thread.")
    elif post["note_type"] or source.keys() - {"entries", MADE_BY}:
        raise errors.YoursToFix("Choose a source from this discussion.")
    if not (ids := source.get("entries")):
        return
    if comparison:
        allowed = conn.execute(
            "SELECT id FROM chatroom.chat_entry WHERE owner = %s AND id = ANY(%s) AND (root_id = %s OR id IN (%s, %s))",
            (owner, ids, comparison["root_id"], comparison["first_id"], comparison["second_id"]),
        )
    else:
        allowed = conn.execute(
            "SELECT e.id FROM chatroom.chat_entry e LEFT JOIN chatroom.chat_pair p USING (owner, root_id) "
            "WHERE e.owner = %s AND e.id = ANY(%s) AND p.root_id IS NULL "
            "AND e.repo_id = %s AND e.account_id = %s AND e.visibility = %s",
            (owner, ids, post["repo_id"], post["account_id"], post["visibility"]),
        )
    if {row[0] for row in allowed} != set(ids):
        raise errors.YoursToFix("This source is outside the discussion.")


def append(conn: Connection, owner: str, fields: dict) -> dict:
    """Add a checked message, insight or proposal. Replies cannot move or relabel a thread."""
    post = _post(fields)
    room = lock(conn, owner)
    request_id = fields["request_id"]
    if previous := _retry(conn, owner, request_id, post):
        return get(conn, owner, previous)
    seats = [s for s in (post["seat"], post["ask"]) if s is not None]
    ask_any = fields.get("ask_any")
    if seats or ask_any:
        complete = conn.execute("SELECT count(*) FROM chatroom.chat_seat WHERE owner = %s", (owner,)).fetchone()
        ready = room["enabled"] and complete == (4,)
        if ask_any and not ready:
            # Nobody was chosen, so "choose a listed agent" would say nothing they can do.
            raise errors.YoursToFix(NO_REPLIES)
        if not ready or any(type(s) is not int or not 1 <= s <= 4 for s in seats):
            raise errors.YoursToFix("Choose a listed agent.")
    parent = None
    if post["parent_id"]:
        parent = _row(conn, owner, post["parent_id"])
        if any(parent[k] != post[k] for k in ("repo_id", "account_id", "visibility")):
            raise errors.YoursToFix("Reply in the original repo.")
        if parent["stopped_at"] and (post["seat"] or post["ask"] or ask_any):
            raise errors.NotNow(STOPPED)
        post["root_id"] = parent["root_id"]
    if post["replaces_id"] and _target(conn, owner, post)["replaced_by"]:
        raise errors.NotNow(REPLACED)
    _sources(conn, room, post, parent)
    return get(conn, owner, _insert(conn, owner, request_id, post))


def _settled(conn: Connection, owner: str, proposal: dict) -> None:
    """Stop automatic replies whose nearest proposal is this one, even if already claimed."""
    conn.execute(
        """WITH RECURSIVE branch(id) AS (
               SELECT %s::text
               UNION ALL
               SELECT e.id FROM chatroom.chat_entry e JOIN branch b ON e.parent_id = b.id
                WHERE e.owner = %s AND e.kind <> 'proposal'
           )
           UPDATE chatroom.chat_turn SET state = 'skipped', outcome = 'settled'
            WHERE owner = %s AND root_id = %s AND parent_id IN (SELECT id FROM branch)
              AND kind = 'auto' AND state IN ('queued', 'claimed')""",
        (proposal["id"], owner, owner, proposal["root_id"]),
    )


def result(conn: Connection, owner: str, decision_id: str) -> dict:
    """A ruling changes its proposal, and a replacement also changes the old decision and its alternatives."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"""WITH ruling AS (
                    SELECT owner, id, proposal_id, replaces_id FROM chatroom.chat_entry WHERE owner = %s AND id = %s
                )
                {PUBLIC} JOIN ruling d ON d.owner = e.owner
                WHERE e.id IN (d.id, d.proposal_id, d.replaces_id)
                   OR (e.kind = 'proposal' AND e.replaces_id = d.replaces_id AND answer.id IS NULL)
                ORDER BY (e.id = d.id) DESC, e.seq""",
            (owner, decision_id),
        )
        decision, *affected = (_public(row) for row in cur)
        return {"decision": decision, "affected": affected}


def links(
    conn: Connection, owner: str, entry_id: str, verdict: str, seen: int | None, *, again: bool = False
) -> dict[str, Any]:
    """What a decision on this post would be tied to, when its owner may make one now. The caller holds the room's
    lock. An open proposal is settled by it, and only an open proposal can be declined. Any other post only starts it.
    again: the post may be a decision that still stands. A post is never rewritten, so the new one replaces it.
    seen: the last post of the thread the owner read, or None once the repo's ADR has the decision.

    Raises:
        errors.NotNow: The thread, or the decision the proposal replaces, is not as the owner saw it."""
    if verdict not in VERDICTS:
        raise errors.YoursToFix("Choose a listed verdict.")
    entry = _row(conn, owner, entry_id, for_update=True)
    decision = entry["kind"] == "decision"
    if decision and not again:
        raise errors.YoursToFix("This post is a decision already.")
    if decision and entry["verdict"] != "accept":
        raise errors.YoursToFix(DECLINED)
    if decision and entry["replaced_by"]:
        raise errors.NotNow(CHANGED)
    proposal = entry["kind"] == "proposal" and not entry["settled_by"]
    if verdict == "decline" and not proposal:
        if entry["settled_by"]:
            raise errors.NotNow(CHANGED)
        raise errors.YoursToFix("Choose a proposal to settle.")
    found = {k: entry[k] for k in (*SCOPE, "root_id")} | {"parent_id": entry_id}
    if decision:
        found["replaces_id"] = entry_id
    if proposal:
        found["proposal_id"] = entry_id
        if entry["replaces_id"]:
            target = _target(conn, owner, entry)
            if verdict == "accept":
                if target["replaced_by"]:
                    raise errors.NotNow(REPLACED)
                found["replaces_id"] = target["id"]
    latest = conn.execute(
        "SELECT max(seq) FROM chatroom.chat_entry WHERE owner = %s AND root_id = %s", (owner, entry["root_id"])
    ).fetchone()
    if seen is not None and latest != (seen,):
        raise errors.NotNow(CHANGED)
    return found


def decided(conn: Connection, owner: str, entry_id: str, verdict: str, request_id: str) -> dict | None:
    """What this same save made before, when it is sent again after its answer was lost."""
    previous = _retry(conn, owner, request_id, {"kind": "decision", "parent_id": entry_id, "verdict": verdict})
    return result(conn, owner, previous) if previous else None


def decide(
    conn: Connection,
    owner: str,
    entry_id: str,
    verdict: str,
    text: outbound.Checked | None,
    why: outbound.Checked | None,
    seen: int | None,
    request_id: str,
    draft: dict | None = None,
) -> dict:
    """Decide from the saved discussion. No repo access or paid turn is needed. draft: what the ADR agent wrote
    (drafts.to_save), whose words and model call the decision then has. Without one the owner's own words stand."""
    if draft:
        words = {"text": draft["answer"]["stands"], "why": draft["answer"]["why"]}
    else:
        fields = {"text": text, "why": why}
        words = {key: prose(fields, key, required=True) for key in fields}
    lock(conn, owner)
    post: dict[str, Any] = {"kind": "decision", "parent_id": entry_id, "verdict": verdict, **words}
    if previous := _retry(conn, owner, request_id, post):
        return result(conn, owner, previous)
    post |= links(conn, owner, entry_id, verdict, seen, again=bool(draft))
    if draft:
        post["source"] = {MADE_BY: draft["made_by"]}
    decision_id = _insert(conn, owner, request_id, post)
    if post.get("proposal_id"):
        _settled(conn, owner, {"id": entry_id, "root_id": post["root_id"]})
    return result(conn, owner, decision_id)


def compare(conn: Connection, owner: str, first_id: str, second_id: str, request_id: str) -> dict:
    """Grant access to two individual insights in a separate thread, never their parents or backlogs."""
    lock(conn, owner)
    if previous := _retry(conn, owner, request_id, {"first_id": first_id, "second_id": second_id}):
        return get(conn, owner, previous)
    first, second = (_row(conn, owner, entry_id) for entry_id in (first_id, second_id))
    if first["repo_id"] == second["repo_id"] or any(e["kind"] != "insight" or e["first_id"] for e in (first, second)):
        raise errors.YoursToFix("Choose two insights from different repos outside a comparison.")
    if reason := muxxy_devs.why_not_together(owner, [first["repo_name"], second["repo_name"]], conn=conn):
        raise errors.YoursToFix(reason)
    post = {k: first[k] for k in SCOPE}
    post.update(kind="message", text="Compare these insights.")
    root_id = _insert(conn, owner, request_id, post)
    conn.execute(
        "INSERT INTO chatroom.chat_pair (owner, root_id, first_id, second_id, second_repo_id, second_repo_name) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (owner, root_id, first_id, second_id, second["repo_id"], second["repo_name"]),
    )
    return get(conn, owner, root_id)


def stop(conn: Connection, owner: str, root_id: str) -> dict:
    """End the grant once. Its label and the owner's access to the whole thread survive."""
    lock(conn, owner)
    root = _row(conn, owner, root_id)
    if root_id != root["root_id"] or not root["first_id"]:
        raise errors.YoursToFix("Choose a comparison.")
    if not root["stopped_at"]:
        conn.execute(
            "UPDATE chatroom.chat_pair SET stopped_at = now() WHERE owner = %s AND root_id = %s",
            (owner, root_id),
        )
        conn.execute(
            "UPDATE chatroom.chat_turn SET state = 'skipped', outcome = 'stopped' "
            "WHERE owner = %s AND root_id = %s AND state IN ('queued', 'claimed')",
            (owner, root_id),
        )
        bump(conn, owner)
    return get(conn, owner, root_id)


# Match each distinct word in a post or its root's labels. UNION counts a
# word found in both places just once. Quoting a lexeme makes it literal:
# the search box never supplies tsquery syntax.
SEARCH = """
    WITH terms AS (
        SELECT quote_literal(word)::tsquery AS term
        FROM unnest(tsvector_to_array(to_tsvector('simple', %(words)s))) AS word
    ), hits AS (
        SELECT post.id, term::text FROM terms, chatroom.chat_entry post
         WHERE post.owner = %(owner)s
           AND chatroom.words(post.text, post.evidence, post.why, post.alternative) @@ term
        UNION
        SELECT post.id, term::text FROM terms, chatroom.chat_entry root
          JOIN chatroom.chat_entry post ON (post.owner, post.root_id) = (root.owner, root.id)
         WHERE root.owner = %(owner)s AND root.parent_id IS NULL
           AND chatroom.words(root.subject, root.topic) @@ term
    )
    SELECT id FROM hits GROUP BY id HAVING count(*) = (SELECT count(*) FROM terms)
"""


def entries(
    conn: Connection,
    owner: str,
    *,
    view: str = "discussions",
    repo_id: str | None = None,
    category: str | None = None,
    kind: str | None = None,
    through: int | None = None,
    before: int | None = None,
    thread_of: str | None = None,
    words: str | None = None,
) -> dict:
    """A page and its counts from one snapshot. Pin before grouping, but page only after grouping.

    Otherwise an older match in a thread already shown could stand in for the
    latest one on the next page. A thread itself ignores every list filter.
    """
    _owner(conn, owner)
    if view not in ("discussions", "log"):
        raise errors.YoursToFix("Choose a listed view.")
    if category and category not in CATEGORIES:
        raise errors.YoursToFix("Choose a listed category.")
    if kind and kind not in (*POSTS, "decision"):
        raise errors.YoursToFix("Choose a listed kind.")
    params = {
        "owner": owner,
        "repo_id": repo_id,
        "category": category,
        "kind": kind,
        "through": through,
        "before": before,
        "words": words,
        "limit": PAGE + 1,
    }
    filters: list[LiteralString] = ["e.owner = %(owner)s"]
    searching = not thread_of and words and words.strip()
    proposal_id = None
    if thread_of:
        entry = _row(conn, owner, thread_of)
        params["root_id"] = entry["root_id"]
        filters.append("e.root_id = %(root_id)s")
        proposal_id = entry["id"] if entry["kind"] == "proposal" else entry["proposal_id"]
    else:
        if view == "log":
            filters.append("e.kind <> 'message'")
        if repo_id:
            filters.append(
                "(e.repo_id = %(repo_id)s OR e.root_id IN (SELECT root_id FROM chatroom.chat_pair "
                "WHERE owner = %(owner)s AND second_repo_id = %(repo_id)s))"
            )
        if category:
            filters.append(
                "e.root_id IN (SELECT id FROM chatroom.chat_entry WHERE owner = %(owner)s "
                "AND parent_id IS NULL AND category = %(category)s)"
            )
        if kind:
            filters.append("e.kind = %(kind)s")
        if searching:
            filters.append(f"e.id IN ({SEARCH})")

    # The only fragments here are fixed clauses above. All the caller's
    # values, including search words, go in parameters.
    group = view == "discussions" and not thread_of
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"""WITH matches AS {"MATERIALIZED" if searching else "NOT MATERIALIZED"} (
                    SELECT e.id, e.seq, e.root_id FROM chatroom.chat_entry e WHERE {" AND ".join(filters)}
                ), bounds AS (
                    SELECT coalesce((SELECT revision FROM chatroom.chat_room WHERE owner = %(owner)s), 0) AS revision,
                           coalesce((SELECT max(seq) FROM matches), 0) AS latest,
                           (SELECT count(*) FROM matches WHERE seq > %(through)s) AS newer_count
                ), pinned AS (
                    SELECT {"DISTINCT ON (root_id)" if group else ""} id, seq FROM matches
                     WHERE %(through)s::bigint IS NULL OR seq <= %(through)s
                    {"ORDER BY root_id, seq DESC" if group else ""}
                ), page AS (
                    SELECT id FROM pinned WHERE %(before)s::bigint IS NULL OR seq < %(before)s
                    ORDER BY seq DESC LIMIT %(limit)s
                ), visible AS (
                    {PUBLIC} JOIN page ON page.id = e.id WHERE e.owner = %(owner)s
                )
                SELECT bounds.*, visible.* FROM bounds LEFT JOIN visible ON true ORDER BY seq DESC""",
            params,
        )
        rows = cur.fetchall()
    bounds = {key: rows[0][key] for key in ("revision", "latest", "newer_count")}
    for row in rows:
        for key in bounds:
            del row[key]
    page = [_public(row) for row in rows[:PAGE] if row["id"] is not None]
    result = {
        "entries": page,
        "through": bounds["latest"] if through is None else through,
        "before": page[-1]["seq"] if len(rows) > PAGE else None,
        "newer_count": bounds["newer_count"],
        "thread_seq": bounds["latest"] if thread_of else 0,
        "revision": bounds["revision"],
    }
    if thread_of:
        page.reverse()
        # Keep an older proposal beside the ruling form, outside the pages
        # so that showing earlier replies never duplicates the proposal.
        if proposal_id and page and not any(e["id"] == proposal_id for e in page):
            proposal = get(conn, owner, proposal_id)
            if proposal["seq"] < page[0]["seq"]:
                result["proposal"] = proposal
    return result
