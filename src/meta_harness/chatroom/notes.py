"""The worker can send words, not an address. Only a verified live start can open a place for them."""

import asyncio
import re
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

from psycopg import Connection

from meta_harness import call_provenance, clients, code_hosts, db, errors, owners, shown
from meta_harness.chatroom import reports, repos, store, tools, turns
from meta_harness.events import pages
from meta_harness.events.client import stable_event_id
from meta_harness.outbound import credentials
from meta_harness.planner import store as goal_store
from meta_harness.planner import users
from meta_harness.run_service import run_provenance
from meta_harness.tasks import kinds, performance
from meta_harness.tasks import store as tasks
from meta_harness.work import Work, current

START = (*performance.RUN_EVENT_TYPES, run_provenance.EVENT_TYPE)
SOURCES = (
    *reports.LIVE,
    reports.ASKED,
    "file_changed",
    "review_submitted",
    "pull_request_summary",
    "plan_summarized",
)
# Evidence also reads the run's model calls, to say which one is behind each record. No call is a record itself.
COLLECTED = (*SOURCES, call_provenance.MODEL_CALL)
# The last tool can finish before its private frame arrives. Use the same window as agents._later.
GRACE = timedelta(minutes=2)
# A security review and an already-done check both use kind "review" too.
TEMPLATES = {"task": ("repo-task-v", "document-improve-v"), "fix": ("fix-v",), "review": ("review-v",)}
# All three are "task" runs of type "plan". Only the kind and matching prompt distinguish their work.
PLANNING = {
    "": ("plan-v1", "planner"),
    kinds.PLAN_REVIEW: ("plan-review-v1", "plan reviewer"),
    kinds.DOCUMENT_REVIEW: ("document-review-v1", "document reviewer"),
}


def _role(task: dict, run_kind: str, template: str) -> str | None:
    """Only a matching task and recorded prompt can say who sent the note."""
    kind = kinds.of(task)
    if task["task_type"] == "plan":
        expected = PLANNING.get(kind)
        return expected[1] if run_kind == "task" and expected and template == expected[0] else None
    if kind in (kinds.PLAN_REVIEW, kinds.DOCUMENT_REVIEW) or not template.startswith(TEMPLATES.get(run_kind, ())):
        return None
    return "reviewer" if run_kind == "review" else "worker"


def _active_user(conn: Connection, owner: str) -> bool:
    """A role alone is not proof of membership: role_of defaults to user for a missing account."""
    return bool(
        owner
        and not owners.is_system(owner)
        and not owners.is_service_actor(owner)
        and users.active_among(conn, [owner])
    )


def _destination(task_id: str) -> Work | None:
    """A service handoff may switch to the goal owner, never the task's caller or the goal operator."""
    caller = current()
    if not caller.named or not caller.payer_named or caller.for_user or caller.payer or caller.acts_as:
        return None
    with db.session() as conn:
        goals, _ = tasks.goals_of(conn, [task_id])
        goal, _ = owners.goal_access(conn, goals.get(task_id))
        if not goal or owners.for_sysadmin(goal) or goal["owner"] == "":
            return None
        owner = owners.owner_of(goal)
        if not _active_user(conn, owner):
            return None
        return Work.as_user(owner, users.role_of(conn, owner))


def _owned(conn: Connection, owner: str, ids: list[str]) -> dict[str, dict]:
    """Recheck consent and task scope in batches. A task can be remade for a different goal."""
    if not ids or owner != owners.asking() or not _active_user(conn, owner):
        return {}
    rooms = turns.rows(
        conn,
        "SELECT owner, generation, enabled_at FROM chatroom.chat_room WHERE owner = %s "
        "AND enabled AND enabled_at IS NOT NULL AND confirmed_model <> '' "
        "AND (SELECT count(*) FROM chatroom.chat_seat WHERE owner = %s) = 4",
        owner,
        owner,
    )
    if not rooms:
        return {}
    rows, _ = tasks.list_tasks(conn, None, None, None, limit=len(ids), ids=ids)
    # The planner's list cannot filter by ID. Only the owner's single-repo goals can supply a note.
    goals = goal_store.repos_of_own(conn, [row["goal_id"] for row in rows], owner)
    return {
        row["id"]: {**row, **rooms[0]}
        for row in rows
        if row["reads"] == [] and goals.get(row["goal_id"]) == [row["repo"]] and row["task_type"] != "smoke"
    }


def _binding(task: dict) -> dict:
    """Keep the fields that must not change across a host check. Finishing is not a change of identity."""
    keys = (
        "owner",
        "generation",
        "enabled_at",
        "goal_id",
        "retries",
        "task_type",
        "parent_task_id",
        "external_ref",
        "kind",
    )
    return {**{key: task[key] for key in keys}, "repo_name": task["repo"]}


def _recent(start: datetime, end: datetime) -> bool:
    now = datetime.now(UTC)
    return start <= end <= now and now - end <= GRACE


def _may_send(task: dict, start: datetime | None = None) -> bool:
    """Only a live task gets an offer. A final delivery also needs the end to be recent."""
    if task["cancel_requested"] or task["status"] == "canceled":
        return False
    if task["status"] == "running":
        return True
    if not start or task["status"] not in shown.RUN_ENDED:
        return False
    ended = performance.time_of(task["status_changed_at"])
    return bool(ended and ended.tzinfo and _recent(start, ended))


def _eligible(conn: Connection, owner: str, task_id: str) -> dict | None:
    task = _owned(conn, owner, [task_id]).get(task_id)
    return _binding(task) if task and _may_send(task) else None


def _history(task_ids: list[str], types: tuple[str, ...], **filters: str) -> dict[tuple[str, str], list[dict]]:
    """Read complete histories, discarding prompt text before any record leaves this reader."""
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    with closing(clients.events("chatroom")) as events:
        history = pages.for_tasks(events.read, task_ids, event_type=",".join(types), source="run", **filters)
    for event in history:
        if event.get("source") != "run" or not event.get("event_id") or not event.get("run_id"):
            continue
        if event["event_type"] == "run_prompt":
            event = {**event, "payload": {k: event["payload"][k] for k in ("run_id", "kind", "template")}}
        grouped[event["task_id"], event["run_id"]].append(event)
    return grouped


def _spans(history: list[dict]) -> dict[str, performance.RunSpan]:
    """For one task and run ID, span order is opening order. Two starts without an end are ambiguous."""
    starts = [e for e in history if e["event_type"] == "run_prompt"]
    spans = performance.run_spans(history)
    if len(starts) != len(spans) or len({e["event_id"] for e in starts}) != len(starts):
        return {}
    result = {}
    for start, span in zip(starts, spans, strict=True):
        if (
            start["run_id"] != span.run_id
            or start["time_utc"] != span.started_utc
            or not span.started
            or not span.started.tzinfo
            or (span.ended and (not span.ended_at or not span.ended_at.tzinfo or span.ended_at < span.started))
        ):
            return {}
        result[start["event_id"]] = span
    return result


@dataclass(frozen=True)
class Attempt:
    task: dict
    goal: dict
    start: str
    started: datetime
    ended: datetime | None
    role: str
    provenance: dict
    sources: list[dict]


def _attempt(task_id: str, run_id: str, target: dict, *, collect: bool = False) -> Attempt | None:
    """Pair the provenance written just before the prompt with this opening, even across retries."""
    task = clients.tasks(strict=True).get(task_id)
    if (
        task.get("id") != task_id
        or task.get("goal_id") != target["goal_id"]
        or task.get("repo") != target["repo_name"]
        or task.get("reads") != []
        or any(task[k] != target[k] for k in ("task_type", "parent_task_id", "external_ref", "kind", "retries"))
        or (not collect and not _may_send(task, target.get("started_at")))
    ):
        return None
    goal = clients.planner(strict=True).get(task["goal_id"])
    if (
        goal.get("id") != task["goal_id"]
        or owners.owner_of(goal) != owners.asking()
        or owners.for_sysadmin(goal)
        or goal.get("repos") != [task["repo"]]
    ):
        return None
    events = _history([task_id], START + COLLECTED if collect else START, run_id=run_id)[task_id, run_id]
    spans = _spans(events)
    latest = next(reversed(spans), "")
    start = target.get("start_event_id", latest)
    span = spans.get(start)
    if not span or not span.started or (not collect and start != latest):
        return None
    opening = next(event for event in events if event["event_id"] == start)
    prompt = opening["payload"]
    # The opening ID includes the workflow number (prompt_activities.record_prompt). An outbox event
    # from an earlier attempt can land between the two appends, so adjacency is not enough.
    origins = [
        e
        for e in events
        if e["event_type"] == run_provenance.EVENT_TYPE
        and e["position"] < opening["position"]
        and stable_event_id(run_id, "run_prompt", e["payload"]["workflow"]) == start
    ]
    if prompt["run_id"] != run_id or not isinstance(prompt["template"], str) or len(origins) != 1:
        return None
    role = _role(task, span.kind, prompt["template"])
    if not role:
        return None
    origin = origins[0]["payload"]
    run_provenance.check(origin, task_id)
    if (
        origins[0]["event_id"] != stable_event_id(run_id, run_provenance.EVENT_TYPE, origin["workflow"])
        or any(origin.get(k) != prompt[k] for k in ("run_id", "kind", "template"))
        or any(origin.get(k) != task.get(k) for k in ("goal_id", "repo", "task_type", "parent_task_id"))
        or origin.get("issue") != (task.get("external_ref") or None)
        or (not collect and origin["workflow"] != task["retries"] + 1)
        or (span.ended and any(span.ended["payload"].get(k) != origin[k] for k in ("attempt", "candidate")))
    ):
        return None
    sources = list(_sources(events, opening, span, len(spans) == 1)) if collect else []
    return Attempt(task, goal, start, span.started, span.ended_at, role, origin, sources)


def _sources(events: list[dict], opening: dict, span: performance.RunSpan, unique: bool) -> Iterator[dict]:
    """An outbox event can arrive after the end. Its recorded time must fall inside this attempt."""
    for event in events:
        if event["position"] <= opening["position"]:
            continue
        if event["event_type"] in ("run_prompt", run_provenance.EVENT_TYPE):
            break
        at = performance.time_of(event["time_utc"])
        if not at or not at.tzinfo or not span.started or at < span.started:
            continue
        if event["event_type"] == "pull_request_summary":
            # A publish follows the end and names no workflow. Never guess which retry published it.
            if unique and span.ended_at and at >= span.ended_at:
                yield event
        elif event["event_type"] in COLLECTED and (not span.ended_at or at <= span.ended_at):
            yield event


async def offer(task_id: str, run_id: str, repo: str) -> dict:
    """Bind the start once. A retry cannot replace the repo, role, or consent of a previous offer."""
    work = _destination(task_id)
    if not work or not (owner := work.for_user):
        return {}
    with work.run():
        with db.session() as conn:
            target = _eligible(conn, owner, task_id)
        if not target or not run_id or repo != target["repo_name"]:
            return {}
        try:
            run = await asyncio.to_thread(_attempt, task_id, run_id, target)
            if not run or run.ended or run.started < target["enabled_at"]:
                return {}
            scope = await repos.resolve(repo)
            with Work.for_goal(run.goal).run() as operator:
                original = await code_hosts.of(operator).about(repo)
            if scope != repos.scope_of(original):
                return {}
        except (errors.MuxxyError, KeyError, TypeError, ValueError):
            return {}
        generation = target["generation"]
        with db.session() as conn:
            store.lock(conn, owner)
            if _eligible(conn, owner, task_id) != target:
                return {}
            values = (
                task_id,
                run_id,
                scope["repo_id"],
                scope["account_id"],
                scope["visibility"],
                run.role,
                generation,
                run.started,
            )
            added = conn.execute(
                "INSERT INTO chatroom.chat_run (owner,start_event_id,task_id,run_id,repo_id,account_id,visibility,"
                "role,generation,started_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (owner, run.start, *values),
            )
            if added.rowcount:
                store.bump(conn, owner)
            elif (
                conn.execute(
                    "SELECT task_id,run_id,repo_id,account_id,visibility,role,generation,started_at "
                    "FROM chatroom.chat_run WHERE owner = %s AND start_event_id = %s AND ended_at IS NULL",
                    (owner, run.start),
                ).fetchone()
                != values
            ):
                return {}
        return {"start_event_id": run.start, "generation": generation}


def _saved(conn: Connection, owner: str, start: str, *, delivery: bool = False, report: bool = False) -> dict | None:
    """A binding is valid only in its original generation, for the same task and the same owner."""
    rows = turns.rows(
        conn,
        "SELECT r.*, n.state FROM chatroom.chat_run r LEFT JOIN chatroom.chat_note n USING (owner, start_event_id) "
        "WHERE r.owner = %s AND r.start_event_id = %s",
        owner,
        start,
    )
    if not rows:
        return None
    saved = rows[0]
    if not report and saved["state"] != (None if delivery else "pending"):
        return None
    task_id = saved["task_id"]
    task = _owned(conn, owner, [task_id]).get(task_id)
    if not task or task["generation"] != saved["generation"] or task["enabled_at"] > saved["started_at"]:
        return None
    if report and (
        task["cancel_requested"]
        or task["status"] == "canceled"
        or start != stable_event_id(saved["run_id"], "run_prompt", task["retries"] + 1)
    ):
        return None
    # A concurrent refresh may record the end during verification. Recheck its age under the lock,
    # but don't compare that changing timestamp as part of the binding.
    ended = saved.pop("ended_at")
    if delivery and (not _may_send(task, saved["started_at"]) or (ended and not _recent(saved["started_at"], ended))):
        return None
    return {**saved, **_binding(task)}


async def _verify(saved: dict, *, collect: bool = False) -> Attempt | None:
    """Recheck the host and the source outside any transaction."""
    try:
        await repos.check({k: saved[k] for k in store.SCOPE})
        run = await asyncio.to_thread(_attempt, saved["task_id"], saved["run_id"], saved, collect=collect)
        if run and run.started == saved["started_at"] and run.role == saved["role"]:
            return run
    except (errors.MuxxyError, KeyError, TypeError, ValueError):
        return None
    return None


async def receive(task_id: str, run_id: str, start_event_id: str, generation: int, text: str) -> str | None:
    """Queue only the first valid delivery. The room's normal claim reserves its single turn."""
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text) > 300
        or "\0" in text
        or any("\ud800" <= char <= "\udfff" for char in text)
        or type(generation) is not int
    ):
        return None
    try:
        clean = credentials.redact(text)[0]
    except Exception:  # noqa: BLE001 - a scanner error may include the private words
        return None
    if not clean.strip() or len(clean) > 300:
        return None
    work = _destination(task_id)
    if not work or not (owner := work.for_user):
        return None
    with work.run():
        with db.session() as conn:
            saved = _saved(conn, owner, start_event_id, delivery=True)
        if (
            not saved
            or (saved["task_id"], saved["run_id"], saved["generation"]) != (task_id, run_id, generation)
            or not (run := await _verify(saved))
        ):
            return None
        with db.session() as conn:
            store.lock(conn, owner)
            if _saved(conn, owner, start_event_id, delivery=True) != saved:
                return None
            # The run's own summary or finding can win the race with its private frame.
            # A queued turn can still take the note, but a claimed one already chose its input.
            if conn.execute(
                "SELECT 1 FROM chatroom.chat_turn WHERE owner = %s AND source_key = %s AND state <> 'queued'",
                (owner, start_event_id),
            ).fetchone():
                return None
            if run.ended:
                if not _recent(run.started, run.ended):
                    return None
                conn.execute(
                    "UPDATE chatroom.chat_run SET ended_at = least(ended_at, %s) WHERE owner = %s AND start_event_id = %s",
                    (run.ended, owner, start_event_id),
                )
            if conn.execute(
                "INSERT INTO chatroom.chat_note (owner,start_event_id,text) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (owner, start_event_id, clean),
            ).rowcount:
                store.bump(conn, owner)
                return owner
    return None


def _plan_items(events: list[dict]) -> Iterator[tuple[dict, str, str]]:
    """Each plan_summary replaces the previous one. Keep the plan distinct from its open questions."""
    latest = next((e for e in reversed(events) if e["event_type"] == "plan_summarized"), None)
    if not latest:
        return
    summary = latest["payload"].get("summary")
    if isinstance(summary, str) and summary.strip():
        yield latest, "", summary
    gaps = latest["payload"].get("gaps")
    if isinstance(gaps, list):
        for gap in gaps:
            if isinstance(gap, str) and gap.strip():
                yield latest, "", f"Open gap: {gap}"


def _summaries(sources: list[dict], pr_url: str | None) -> Iterator[dict]:
    """The worker's own words on the task's pull request. A fallback summary says nothing beyond the file events."""
    for event in sources:
        data = event["payload"]
        if (
            event["event_type"] == "pull_request_summary"
            and data.get("source") == "run"
            and data.get("pr_url")
            and data["pr_url"] == pr_url
            and isinstance(data.get("text"), str)
            and data["text"].strip()
        ):
            yield event


def _items(role: str, sources: list[dict], pr_url: str | None) -> Iterator[reports.Item]:
    """Read only the records the verified sender produces. Never open a path or read a draft."""
    if role == "planner":
        yield from _plan_items(sources)
        return
    paths = {}
    for event in sources:
        data = event["payload"]
        if role in ("reviewer", "plan reviewer", "document reviewer") and event["event_type"] == "review_submitted":
            for finding in data.get("findings") or []:
                if not isinstance(finding, dict):
                    continue
                path, body = finding.get("path") or "", finding.get("body")
                if isinstance(path, str) and isinstance(body, str) and body.strip():
                    yield event, path, body
        elif role == "worker" and (path := reports.changed_path(event)) and path not in paths:
            paths[path] = event
            yield reports.changed_item(event, path)
    if role != "worker":
        return
    # A delayed file event can follow the publish. Check the whole path, not a filename
    # shared by two directories. An edit made through the shell leaves no file event, so a
    # summary counts without a path.
    for event in _summaries(sources, pr_url):
        text = event["payload"]["text"]
        named = [path for path in paths if re.search(rf"(?<![\w./-]){re.escape(path)}(?![\w/-]|\.\w)", text)]
        for path in named or [""]:
            yield event, path, text


def _reports(start: str, role: str, sources: list[dict], pr_url: str | None) -> dict[str, list[reports.Item]]:
    """A run's result shares the private note's slot. A new plan or a change to the repository's rules has its own."""
    found = {}
    if role == "worker":
        summary = next(reversed([*_summaries(sources, pr_url)]), None)
        found = reports.work(start, sources) | reports.rules(start, sources, summary)
    elif role == "planner":
        found = reports.planning(start, sources)
    result = [item for item in _items(role, sources, pr_url) if item[0]["event_type"] != "file_changed"]
    if result:
        found[start] = result
    return found


def _calls(sources: list[dict]) -> dict[str, dict]:
    """The model call behind each record, by the record's event. A review and a plan summary name the call that made
    them. Any other record comes from the last call answered before it. A run from before the calls had names has none."""
    found: dict[str, dict] = {}
    last = None
    for event in sorted(sources, key=lambda e: datetime.fromisoformat(e["time_utc"])):
        kind, data = event["event_type"], event["payload"]
        if kind == call_provenance.MODEL_CALL:
            if data.get("error") is None:
                last = call_provenance.read(data)
            continue
        call = call_provenance.read(data.get("call")) if kind in call_provenance.MADE_BY_A_CALL else last
        if call:
            found[event["event_id"]] = asdict(call)
    return found


async def evidence(owner: str, start_event_id: str, *, report_key: str = "") -> list[dict]:
    """Numbered by the invitation in this order. A note or a run prompt is never its own evidence."""
    if not owner or owner != owners.asking():
        return []
    with db.session() as conn:
        saved = _saved(conn, owner, start_event_id, report=bool(report_key))
    if not saved or not (run := await _verify(saved, collect=True)):
        return []
    facts = {
        **{k: saved[k] for k in (*store.SCOPE, "start_event_id", "task_id", "run_id", "role")},
        "task": tools.excerpt(shown.task_name(run.task), 120),
        "goal_id": run.provenance["goal_id"],
        "issue": tools.excerpt(run.provenance.get("issue") or "", 300),
        "model": tools.excerpt(run.provenance["candidate"], 300),
    }
    found: list[dict] = []
    seen: set[tuple[str, str]] = set()
    pr_url = run.task.get("pr_url")
    calls = _calls(run.sources)
    items = (
        _reports(run.start, run.role, run.sources, pr_url).get(report_key, [])
        if report_key
        else _items(run.role, run.sources, pr_url)
    )
    for event, path, text in items:
        pair = tools.excerpt(path, 300), tools.excerpt(text, 300)
        if pair not in seen:
            seen.add(pair)
            found.append(
                {**facts, "path": pair[0], "text": pair[1], "event_id": event["event_id"], "at": event["time_utc"]}
            )
            if event["event_id"] in calls:
                found[-1]["call"] = calls[event["event_id"]]
    return found


def _runs(owner: str, *, recent: bool = False, changed: frozenset[str] = frozenset()) -> list[dict]:
    if not owner or owner != owners.asking():
        return []
    with db.session() as conn:
        rows = turns.rows(
            conn,
            "SELECT start_event_id, run_id, task_id AS id, role, generation, started_at, ended_at "
            "FROM chatroom.chat_run WHERE owner = %s AND (ended_at IS NULL OR (%s AND ended_at >= now() - %s)) "
            "AND (%s OR task_id = ANY(%s)) "
            "ORDER BY task_id, started_at",
            owner,
            recent,
            GRACE,
            not changed,
            list(changed),
        )
        owned = _owned(conn, owner, [row["id"] for row in rows])
    # A retry can be running already when we first see that the earlier workflow stopped.
    for row in rows:
        task = owned.get(row["id"])
        if task is None:
            row["eligible"] = row["current"] = False
            continue
        row["eligible"] = (
            task["generation"] == row["generation"]
            and row["started_at"] >= task["enabled_at"]
            and _may_send(task, row["started_at"])
            and row["start_event_id"] == stable_event_id(row["run_id"], "run_prompt", task["retries"] + 1)
        )
        row["current"] = row["eligible"] and not row["ended_at"] and task["status"] == "running"
        row.update({k: task[k] for k in ("title", "name", "repo", "status_changed_at", "pr_url")})
    return rows


def active(owner: str) -> list[dict]:
    """Show a task once even when several candidates are working on it."""
    tasks = {
        row["id"]: {"id": row["id"], "repo": row["repo"], "title": credentials.redact(shown.task_name(row))[0]}
        for row in _runs(owner)
        if row["current"]
    }
    return sorted(tasks.values(), key=lambda task: (task["repo"], task["id"]))


async def refresh(owner: str, changed: frozenset[str] = frozenset()) -> None:
    """Follow live work. A summary can follow the end, but no event can register a missed start."""
    runs = _runs(owner, recent=True, changed=changed)
    task_ids = list({row["id"] for row in runs if row["eligible"]})
    histories = await asyncio.to_thread(_history, task_ids, START + SOURCES) if task_ids else {}
    ended, due = {}, []
    for row in runs:
        start = row["start_event_id"]
        events = histories.get((row["id"], row["run_id"]), [])
        spans = _spans(events)
        span = spans.get(start)
        if not row["ended_at"] and (not row["current"] or not span or span.ended):
            ended[start] = span.ended_at if span else performance.time_of(row.get("status_changed_at"))
        if not row["eligible"] or not span or (span.ended_at and not _recent(row["started_at"], span.ended_at)):
            continue
        opening = next(event for event in events if event["event_id"] == start)
        sources = list(_sources(events, opening, span, len(spans) == 1))
        due.extend((start, key) for key in _reports(start, row["role"], sources, row["pr_url"]))
    if not ended and not due:
        return
    with db.session() as conn:
        room = store.lock(conn, owner)
        count = turns.queue_notes(conn, room, due)
        if ended:
            count += conn.execute(
                "UPDATE chatroom.chat_run r SET ended_at = CASE WHEN e.at >= r.started_at THEN e.at ELSE now() END "
                "FROM unnest(%s::text[], %s::timestamptz[]) e(id, at) "
                "WHERE r.owner = %s AND r.start_event_id = e.id AND r.ended_at IS NULL",
                (list(ended), list(ended.values()), owner),
            ).rowcount
        if count:
            store.bump(conn, owner)
