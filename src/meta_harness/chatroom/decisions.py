"""Ask the ADR agent for a decision, offer what it wrote, then save what the owner approves
(docs/specs/repo-decisions.md).

Muxxy asks by itself once the architects are done with a thread (`offer`), and the owner reads each decision that is
ready (`offers`). They can also ask from the form of any post (`ask`). That ask answers at once and the model writes
behind it, since a request can end before the ADR agent does.

A save names a draft, and the words and the model call come from that draft (chatroom/drafts.py). When the owner adds
the decision to the repo's ADR, the planner keeps it first, so a save it refuses leaves nothing in the room.

With no ADR agent the owner types the decision, and it stays in the room.
"""

import asyncio
import logging
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from psycopg import Connection

from meta_harness import ai, clients, db, errors, inbound, outbound, passes
from meta_harness.chatroom import adr, changes, cleanup, drafts, model, repos, store, tools, turns, voices
from meta_harness.planner import decisions as repo_decisions
from meta_harness.tasks.client import TaskApiError

log = logging.getLogger(__name__)
OFF = "Turn on agents to have the ADR agent write this decision."
UNWRITABLE = "The ADR agent couldn't write this decision. Ask it again."
IN_ADR = "This decision is in the repo's ADR already."
IN_ROOM = "Agent Chat has this decision already. Add it to the repo's ADR, or cancel."
OWN_WORDS = "Decline a proposal in your own words."
NOT_NAMED = "Choose only decisions and lines the ADR agent named."
# The most asks Muxxy makes by itself in one pass for one owner, and the most decisions one read offers.
ASKS, OFFERS = 5, 50


@dataclass(frozen=True)
class Agent:
    """Whether the ADR agent can write for a post. problem: why it can't, and what to do. repo: the post's repo by its
    current name when its owner may start a goal there, so may add a decision to it. Otherwise empty. file: the name of
    that repo's rules file."""

    model: str
    problem: str | None
    repo: str
    file: str


@dataclass(frozen=True)
class Save:
    """What the owner chose in the form. seen: the last post of the thread they read. text, why: their own words, when
    no draft is named. add: whether the decision goes to the repo's ADR. replaces, lines: the decisions and the lines
    of the rules file it takes the place of, by what the draft calls each."""

    request_id: str
    verdict: str
    seen: int
    text: outbound.Checked | None = None
    why: outbound.Checked | None = None
    draft: str = ""
    add: bool = False
    replaces: Sequence[str] = ()
    lines: Sequence[int] = ()


def _scopes(conn: Connection, owner: str, entry: dict[str, Any]) -> list[dict]:
    """Each repo the ADR agent would read about: the post's, and the other one of a comparison."""
    if entry["pair"] and entry["pair"]["stopped_at"]:
        raise errors.NotNow(store.STOPPED)
    asked = {"owner": owner, "kind": "direct", "parent_id": entry["id"]}
    asked |= {key: entry[key] for key in ("root_id", "repo_id")}
    try:
        return turns.access(conn, asked)
    except errors.NotNow:
        raise errors.NotNow(repos.ACCESS) from None


def _settings(owner: str) -> tuple[str, str | None]:
    """The models an ask would use, and what stops one that has nothing to do with the post."""
    settings = model.status(owner, model.DECISION)
    with db.session() as conn:
        on = store.enabled(conn, owner)
    return settings["model"], (None if on else OFF) or settings["problem"] or model.over(owner)


async def _reach(scope: dict) -> tuple[str, str, str | None]:
    """A post's repo as `Agent` holds it, with its rules file, and why its owner can't reach it when they can't."""
    try:
        repo = (await repos.check(scope))["repo_name"]
    except errors.NotNow as err:
        return "", repo_decisions.FILE, str(err)
    return repo, (await asyncio.to_thread(repo_decisions.standing, repo)).file, None


async def _agent(owner: str, entry_id: str) -> Agent:
    models, problem = await asyncio.to_thread(_settings, owner)
    unreadable = None
    with db.session() as conn:
        scope = store.scope(conn, owner, entry_id)
        try:
            others = _scopes(conn, owner, store.get(conn, owner, entry_id))[1:]
        except errors.NotNow as err:
            others, unreadable = [], str(err)
    repo, file, lost = await _reach(scope)
    try:
        for other in others if repo else []:
            await repos.check({key: other[key] for key in store.SCOPE})
    except errors.NotNow as err:
        lost = str(err)
    return Agent(models, problem or unreadable or lost, repo, file)


def _shown(conn: Connection, owner: str, entry_id: str, agent: Agent) -> dict[str, Any]:
    found = drafts.form(conn, owner, entry_id)
    return {
        "problem": agent.problem,
        "model": agent.model,
        "adds": bool(agent.repo),
        "file": agent.file,
        "draft": drafts.shown(found.draft) if found.draft else None,
        "writing": found.writing,
        "failed": found.failed,
    }


async def form(owner: str, entry_id: str) -> dict[str, Any]:
    """The form of one post: what the ADR agent wrote, whether it is writing, and why it can't when it can't."""
    agent = await _agent(owner, entry_id)
    with db.session() as conn:
        return _shown(conn, owner, entry_id, agent)


def _open(conn: Connection, owner: str, entry_id: str, seen: int | None) -> dict[str, Any]:
    """The post, which its owner may accept a decision from now. It can be a decision of the room itself, while the
    repo's ADR doesn't have it. The caller holds the room's lock."""
    entry = store.get(conn, owner, entry_id)
    if entry["decision_id"]:
        raise errors.NotNow(IN_ADR)
    store.links(conn, owner, entry_id, "accept", seen, again=True)
    return entry


def _records(conn: Connection, owner: str, entry_id: str, repo: str, note: str) -> adr.Records:
    """What this ask gives the ADR agent, with its last answer when the owner asks it to change that."""
    entry = store.get(conn, owner, entry_id)
    before = drafts.form(conn, owner, entry_id).draft
    return adr.Records(
        repo=repo,
        thread=store.thread(conn, owner, entry["root_id"]),
        post=entry_id,
        speakers={seat["seat"]: seat["name"] for seat in voices.seats(conn, owner)},
        standing=repo_decisions.standing(repo),
        note=note,
        changes=drafts.decision_of(conn, owner, entry["replaces_id"]) if entry["replaces_id"] else None,
        before=before["answer"] if before else None,
    )


def _begin(
    conn: Connection,
    owner: str,
    role: str,
    entry_id: str,
    agent: Agent,
    note: str,
    request_id: str,
    *,
    settles: bool = True,
) -> Callable[[], Coroutine[Any, Any, None]]:
    """Keeps an ask about a post and returns the work that writes its answer, for the caller to run once it let go of
    the room's lock. settles: whether the answer may be a question for the owner."""
    _open(conn, owner, entry_id, None)
    records = _records(conn, owner, entry_id, agent.repo, note)
    draft_id = drafts.begin(conn, owner, entry_id, request_id, note)
    store.bump(conn, owner)
    return partial(_write, owner, role, draft_id, agent.model, records, settles)


async def ask(
    owner: str, role: str, entry_id: str, note: outbound.Checked | None, shown_model: str, request_id: str
) -> dict[str, Any]:
    """Asks the ADR agent to write the decision, or to change what it wrote, and answers with the form while it does.
    The same ask sent again makes no second call. shown_model: the models the owner was told the ask would use."""
    agent = await _agent(owner, entry_id)
    words = store.prose({"text": note}, "text")
    with db.session() as conn:
        store.lock(conn, owner)
        if drafts.asked(conn, owner, request_id):
            return _shown(conn, owner, entry_id, agent)
        if agent.problem:
            raise errors.YoursToFix(agent.problem)
        if agent.model != shown_model:
            raise errors.YoursToFix(model.ADR_CHANGED)
        write = _begin(conn, owner, role, entry_id, agent, words, request_id)
        answer = _shown(conn, owner, entry_id, agent)
    passes.once("write a decision", write())
    return answer


async def offer(owner: str, role: str) -> None:
    """Asks the ADR agent to write up each thread the architects are done with, so its owner only has to approve. What
    can't be written now, because of a limit, a setting or a repo it can't reach, waits for a later pass."""
    asked: set[str] = set()
    lost: set[str] = set()
    while len(asked) < ASKS:
        # Read again for each one: a call takes minutes, and the owner may decide or delete a thread meanwhile.
        with db.session() as conn:
            due = drafts.due(conn, owner)
        waiting = [one for one in due if one["id"] not in asked and one["repo_id"] not in lost]
        if not waiting or (await asyncio.to_thread(_settings, owner))[1]:
            return
        root_id, repo_id = waiting[0]["id"], waiting[0]["repo_id"]
        agent = await _agent(owner, root_id)
        if agent.problem:
            lost.add(repo_id)
            continue
        with db.session() as conn:
            store.lock(conn, owner)
            thread = next((one for one in drafts.due(conn, owner) if one["id"] == root_id), None)
            if not thread:
                continue
            request_id = f"{drafts.AUTO}{root_id}:{thread['tries'] + 1}"
            write = _begin(conn, owner, role, root_id, agent, "", request_id, settles=False)
        asked.add(root_id)
        await write()


async def offers(owner: str, repo_id: str | None) -> dict[str, Any]:
    """The decisions ready for this owner to approve and the ones being written, newest thread first. Each is a thread
    an architect opened, and `thread` is what cleanup takes to delete it."""
    with db.session() as conn:
        # Read first, so the answer is never older than the revision it gives.
        revision = store.overview(conn, owner)["revision"]
        threads = {
            row["root_id"]: row
            for row in cleanup.candidates(conn, owner, repo_id)
            if row["draft"] and not row["decision"]
        }
        written = {
            root_id: (asks.writing, asks.draft if asks.draft and asks.draft["answer"]["view"] == adr.READY else None)
            for root_id, asks in drafts.forms(conn, owner, list(threads)).items()
        }
        ready = [root_id for root_id, (writing, draft) in written.items() if writing or draft]
        entries = [entry for entry in store.several(conn, owner, ready) if entry["seat"]][:OFFERS]
        scopes = [store.scope(conn, owner, entry["id"]) for entry in entries]
    # Each repo is asked for once, however many threads it has.
    reached = {key: await _reach(dict(key)) for key in dict.fromkeys(tuple(scope.items()) for scope in scopes)}
    found = []
    for entry, scope in zip(entries, scopes, strict=True):
        repo, file, _ = reached[tuple(scope.items())]
        writing, draft = written[entry["id"]]
        thread = threads[entry["id"]]
        found.append(
            {
                "entry": entry,
                "posts": thread["posts"],
                "writing": writing,
                "draft": drafts.shown(draft) if draft else None,
                "adds": bool(repo),
                "file": file,
                "seen": thread["seen"],
                "thread": {key: thread[key] for key in cleanup.Thread.model_fields},
            }
        )
    return {"offers": found, "revision": revision}


def _why(err: Exception) -> str:
    """What the owner reads of an ask that gave nothing. Only these two kinds have words meant for them: a provider or
    a check can repeat part of the request."""
    return (str(err) if isinstance(err, errors.YoursToFix | errors.SettingError) else "") or UNWRITABLE


async def _write(owner: str, role: str, draft_id: str, shown_model: str, records: adr.Records, settles: bool) -> None:
    """The work behind an ask. It always ends the draft, so the form never waits for one that will not come."""
    try:
        draft, made_by = await adr.write(owner, role, shown_model, records, settles=settles)
        end = partial(drafts.finish, answer=draft, made_by=made_by)
    except Exception as err:  # noqa: BLE001 - the owner is told, and the log keeps no word of a private thread
        code = err.reason if isinstance(err, tools.Rejected) else err.finish if isinstance(err, ai.AiError) else ""
        log.warning("The ADR agent failed: %s", f"{type(err).__name__} {code}".strip(), extra={"problem": "work"})
        end = partial(drafts.fail, problem=_why(err))
    with db.session() as conn:
        store.lock(conn, owner)
        end(conn, owner, draft_id)
        store.bump(conn, owner)
    await changes.announce(owner)


async def recover(owner: str) -> None:
    """Ends each ask a restart cut off, so the form says so and the owner can ask again."""
    with db.session() as conn:
        store.lock(conn, owner)
        if drafts.end_cut_off(conn, owner):
            store.bump(conn, owner)


def _done(conn: Connection, owner: str, entry_id: str, new: Save) -> dict[str, Any] | None:
    """What this same save made before, when it is sent again after its answer was lost. Takes the room's lock."""
    store.lock(conn, owner)
    return store.decided(conn, owner, entry_id, new.verdict, new.request_id)


def _to_planner(draft: dict[str, Any], entry_id: str, new: Save) -> dict[str, Any]:
    """The decision as the planner takes it (planner/decisions_api.DecisionIn), all of it from the draft."""
    answer = draft["answer"]
    against = {one["id"]: one["replaced"] for one in answer["decisions"]}
    lines = {one["number"]: one["text"] for one in answer["lines"]}
    if not (against.keys() >= set(new.replaces) and lines.keys() >= set(new.lines)):
        raise errors.YoursToFix(NOT_NAMED)
    return {
        "key": draft["id"],
        **{key: answer[key] for key in ("title", "stands", "why", "rule", "heading")},
        "said_by": (answer["said_by"] or {}).get("line", ""),
        "replaces": [key for key, replaced in against.items() if replaced or key in new.replaces],
        "lines": [text for number, text in lines.items() if number in new.lines],
        "post": entry_id,
        "made_by": draft["made_by"],
    }


async def _add(owner: str, scope: dict, decision: dict[str, Any]) -> str:
    """Has the planner keep the decision, and returns its id there. The same draft sent again makes no second one."""
    try:
        repo = (await repos.check(scope))["repo_name"]
        return await asyncio.to_thread(partial(clients.planner().decide_for_repo, owner, repo=repo, **decision))
    except errors.NotNow as err:
        # The console takes a 409 to mean that the thread changed, and this is about the repo.
        raise errors.YoursToFix(str(err)) from None
    except TaskApiError as err:
        if err.status >= 500 or not err.detail:
            raise
        raise errors.YoursToFix(err.detail) from err


async def save(owner: str, entry_id: str, new: Save) -> dict[str, Any]:
    """Saves the owner's decision and returns it with the posts it changed."""
    with db.session() as conn:
        if made := _done(conn, owner, entry_id, new):
            return made
        if not new.draft:
            if new.add:
                raise errors.YoursToFix(drafts.UNWRITTEN)
            return store.decide(conn, owner, entry_id, new.verdict, new.text, new.why, new.seen, new.request_id)
        if new.verdict != "accept":
            raise errors.YoursToFix(OWN_WORDS)
        if _open(conn, owner, entry_id, new.seen)["kind"] == "decision" and not new.add:
            raise errors.YoursToFix(IN_ROOM)
        decision = _to_planner(drafts.to_save(conn, owner, new.draft, entry_id), entry_id, new)
        scope = store.scope(conn, owner, entry_id)
    decision_id = await _add(owner, scope, decision) if new.add else None
    with db.session() as conn:
        if made := _done(conn, owner, entry_id, new):
            return made
        try:
            draft = drafts.to_save(conn, owner, new.draft, entry_id)
        except inbound.Missing:
            # Cleanup may have committed while the planner was saving the ADR. Its link didn't exist yet.
            if not decision_id:
                raise
            repo_decisions.unlink_posts(conn, owner, [entry_id])
            conn.commit()
            raise errors.NotNow(
                "The repo saved the ADR, but the discussion is gone. See the ADR on the Repos page."
            ) from None
        # Once the repo's ADR has the decision, a reply that arrived meanwhile must not keep it out of the room.
        seen = None if decision_id else new.seen
        made = store.decide(conn, owner, entry_id, new.verdict, None, None, seen, new.request_id, draft)
        saved_as = made["decision"]["id"]
        drafts.save(conn, owner, new.draft, saved_as, decision_id)
        return store.result(conn, owner, saved_as)
