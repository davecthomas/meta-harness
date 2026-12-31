"""Trace historical repairs without treating the work as permission to start it.

An issue is the unit of review: its filing, membership, splits and move attempts
travel together. A task may cover several issues. Neither a watch nor another
issue in the same goal proves which problem an issue belongs to.
"""

import json
import re
from collections import defaultdict, deque
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from itertools import batched
from typing import LiteralString
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from pydantic_core import to_jsonable_python

from meta_harness import errors
from meta_harness.events import store as events
from meta_harness.health import authorization, decisions, goals
from meta_harness.health.decisions import Record
from meta_harness.planner import filings, goal_types, plans, repair_history
from meta_harness.tasks import repair_history as task_history
from meta_harness.tasks import store as task_store

PAGE = 500
CHANGED = "The repair changed. Check a new preview before switching."
REVIEW = "Choose the problem this work belongs to or confirm it belongs outside System health."


def _digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _read(conn: psycopg.Connection, query: LiteralString) -> Iterator[dict]:
    with conn.cursor(name="repair_sources", row_factory=dict_row) as cur:
        cur.itersize = PAGE
        for row in cur.execute(query):
            yield to_jsonable_python(row)


def _events(conn: psycopg.Connection) -> Iterator[dict]:
    """Restart at the beginning on every preview. A late commit can have a lower position."""
    filters = {
        "event_type": f"health_issue_filed,health_goal_started,issue_split,issue_split_undone,{filings.PICKUP_EVENT}"
    }
    position = 0
    while page := events.read(conn, filters, position, PAGE):
        yield from page
        position = page[-1]["position"]


@dataclass
class _Trace:
    signatures: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    sources: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    parts: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    tasks: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    fixes: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    episodes: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    goals: dict[str, str] = field(default_factory=dict)
    receipts: dict[str, dict] = field(default_factory=dict)
    task_links: dict[str, list[str]] = field(default_factory=dict)

    def trace(self, ref: str, source: dict, signature: str = "") -> None:
        """An empty signature flags possible health work without identifying a problem."""
        if ref:
            self.sources[ref].append(source)
            self.signatures[ref].add(signature)

    def split(self, ref: str, parts: Iterable[str]) -> None:
        for part in parts:
            if ref and part:
                self.parts[ref].add(part)
                self.parts[part].add(ref)

    def families(self) -> None:
        """Follow splits in either direction, including nested splits and cycles."""
        pending = deque(self.signatures)
        while pending:
            ref = pending.popleft()
            for part in self.parts[ref]:
                if not self.signatures[ref] <= self.signatures[part]:
                    self.signatures[part].update(self.signatures[ref])
                    pending.append(part)


def _row(source: str, key: str, reason: str, *, blocked: bool = False, **facts: object) -> dict:
    return {
        "id": source,
        "key": key,
        "reason": reason,
        "blocked": blocked,
        "before": None,
        "after": "held" if blocked else "history",
        **facts,
    }


def _receipts(conn: psycopg.Connection, trace: _Trace) -> Iterator[dict]:
    """Pending writes need their original reply. A linkage choice cannot settle one."""
    for receipt in _read(conn, "SELECT * FROM planner.health_repair_issue ORDER BY ref"):
        trace.receipts[receipt["ref"]] = receipt
        trace.trace(receipt["ref"], {"receipt": receipt})
    for link in _read(conn, "SELECT task_id, refs, sent_attempt FROM planner.health_repair_task ORDER BY task_id"):
        trace.task_links[link["task_id"]] = link["refs"]
        trace.tasks[link["task_id"]].update(link["refs"])
        for ref in link["refs"]:
            trace.trace(ref, {"linked_task": link["task_id"], "sent_attempt": link["sent_attempt"]})
    for start in _read(conn, "SELECT * FROM planner.health_start ORDER BY claim"):
        pending = start["state"] in ("intent", "sending")
        keys = sorted({item["key"] for item in start["decisions"] if isinstance(item, dict) and item.get("key")})
        yield _row(
            f"start:{start['claim']}",
            keys[0] if len(keys) == 1 else "",
            "Wait for Temporal to confirm whether this repair started." if pending else "Keep the start record.",
            blocked=pending,
            before=start["state"],
            start=start,
        )
    for step in _read(
        conn,
        "SELECT generation, scoped_key, episode, revision, action, target, step, state, started_at, finished_at "
        "FROM planner.health_tracker_step ORDER BY generation, scoped_key, episode, target, step",
    ):
        identity = [step[k] for k in ("generation", "scoped_key", "episode", "target", "step")]
        pending = step["state"] == "pending"
        if step["step"] not in ("create", "ensure-label"):
            trace.trace(step["target"], {"tracker": identity})
            trace.episodes[step["target"]].add(step["episode"])
        yield _row(
            f"tracker:{_digest(identity)}",
            step["scoped_key"],
            "Wait for the tracker to confirm this request." if pending else "Keep the tracker response.",
            blocked=pending,
            before=step["state"],
            tracker=step,
        )


def _plans(conn: psycopg.Connection, trace: _Trace) -> dict[str, str]:
    """A plan can split a repair again under ordinary plan filing keys."""
    origins = {}
    for goal in repair_history.goals(conn, PAGE):
        signature = goals.signature_of(goal)
        if signature or goal_types.is_self_healing(goal) or goal["goal_type"] == goal_types.SELF_HEALING.name:
            trace.goals[goal["id"]] = signature or ""
            if goal["plan_task_id"]:
                trace.tasks[goal["plan_task_id"]].update(filter(None, goal["refs"]))
                for ref in goal["refs"]:
                    trace.trace(ref, {"plan": goal["plan_task_id"]}, signature or "")
    for plan in repair_history.plans(conn, PAGE):
        goal_id = plan["goal_id"]
        for split in plan["splits"]:
            for draft in split["drafts"] or []:
                origins[f"plan:{goal_id}:{plan['version']}:{draft}"] = split["ref"]
                trace.split(split["ref"], plans.made_of(plan["created"], draft))
        if goal_id not in trace.goals:
            continue
        for task in [plan["task_id"], *plan["reviews"]]:
            if task:
                trace.tasks[task].update(filter(None, plan["refs"]))
        for ref in sorted(set(filter(None, plan["refs"])) | set(plan["created"].values())):
            trace.trace(ref, {"goal": goal_id, "version": plan["version"]}, trace.goals[goal_id])
    return origins


def _origin(root: str, goal: str, origins: dict[str, str]) -> str:
    if root.startswith(f"taken-in:{goal}:"):
        return root.removeprefix(f"taken-in:{goal}:")
    if root.startswith(f"split:{goal}:"):
        return re.split(r":\d+:", root.removeprefix(f"split:{goal}:"), maxsplit=1)[0]
    return origins.get(root, "")


def _filings(conn: psycopg.Connection, trace: _Trace, origins: dict[str, str]) -> Iterator[dict]:
    """A split root has no issue of its own. Check every part, not just the last one."""
    roots = {}
    filed: dict[str, set[str]] = defaultdict(set)
    for filing in repair_history.filings(conn, PAGE):
        key, goal, ref = filing["key"], filing["goal_id"], filing["ref"]
        root, _, part = key.partition(":part ")
        parent = _origin(root, goal or "", origins)
        health = root.startswith(authorization.PREFIX)
        if parent and ref:
            trace.split(parent, [ref])
        if not health and goal not in trace.goals and not parent and ref not in trace.signatures:
            continue
        signature, episode = trace.goals.get(goal, ""), ""
        if health:
            signature, _, episode = root.removeprefix(authorization.PREFIX).partition(":")
        # A manual split key can contain the issue title. The preview needs only its identity.
        facts = to_jsonable_python({**filing, "key": key if health else _digest(key)})
        if ref:
            if episode:
                trace.episodes[ref].add(episode)
            if part:
                filed[root].add(part)
            if health or goal in trace.goals:
                trace.trace(ref, {"filing": facts}, signature)
            else:
                trace.sources[ref].append({"filing": facts})
        elif parent and not part and root.startswith("taken-in:"):
            trace.sources[parent].append({"intake": facts})
            if goal in trace.goals:
                trace.signatures[parent].add(signature)
        else:
            roots[key] = (facts, parent, signature)
    trace.families()
    for key, (facts, parent, signature) in roots.items():
        if parent and parent not in trace.signatures and facts["goal_id"] not in trace.goals:
            continue
        count = facts["parts"] or len(filed[key])
        complete = bool(count) and filed[key] == {str(i + 1) for i in range(count)}
        yield _row(
            f"filing:{facts['key']}",
            "",
            "Keep the split filing." if complete else "Check the tracker for the missing filing result.",
            blocked=not complete,
            filing=facts,
            signature=signature,
        )


def _sources(conn: psycopg.Connection, trace: _Trace, scopes: dict[str, set[str]]) -> Iterator[dict]:
    for problem in _read(
        conn,
        "SELECT signature, split_from, template_signature, issue_ref, fix_task_id, goal_id, goal_ended_id, "
        "filing_since, state, issue_closed_at, issue_missing_at, issue_labeled, fix_sha, "
        "comment_failed_at, verified_commented, fix_tries, sent_at, deployed_at "
        "FROM planner.health_problem ORDER BY signature",
    ):
        sig = problem["signature"]
        for alias in (problem["split_from"], problem["template_signature"]):
            if alias:
                scopes[alias].update(scopes[sig])
        if problem["filing_since"]:
            yield _row(f"claim:{sig}", "", "Wait for the filing to finish.", blocked=True, problem=problem)
        trace.trace(problem["issue_ref"], {"problem": problem}, sig)
        if task := problem["fix_task_id"]:
            if problem["issue_ref"]:
                trace.fixes[task].add(problem["issue_ref"])
            else:
                yield _row(f"missing:{sig}", "", "Check this repair's missing issue.", blocked=True, problem=problem)
    yield from _receipts(conn, trace)
    for event in _events(conn):
        payload, kind = event["payload"], event["event_type"]
        ref = payload["ref"]
        source = {"event": kind, "position": event["position"], "event_id": event["event_id"]}
        if kind in ("health_issue_filed", "health_goal_started"):
            trace.trace(ref, source, payload["signature"])
            if kind == "health_goal_started":
                trace.goals[payload["goal_id"]] = payload["signature"]
        elif kind == filings.PICKUP_EVENT:
            trace.sources[ref].append({**source, "state": payload["state"]})
        else:
            trace.split(ref, [*payload.get("issues", []), *payload.get("done", []), *payload.get("taken_back", [])])
            trace.sources[ref].append(source)
    origins = _plans(conn, trace)
    for link in repair_history.links(conn, PAGE):
        ref, goal = link["ref"], link["goal_id"]
        trace.split(ref, [*(link["split_into"] or []), *link["done"]])
        trace.sources[ref].append({"membership": link})
        if goal in trace.goals:
            trace.signatures[ref].add(trace.goals[goal])
    yield from _filings(conn, trace, origins)
    for ref in trace.signatures:
        for source in trace.sources[ref]:
            if task := source.get("membership", {}).get("task_id"):
                trace.tasks[task].add(ref)


def _review(row: dict, choices: dict, records: dict[str, Record]) -> dict:
    """Apply a choice only to the same work. A changed source needs another look."""
    evidence = _digest(row)
    row.update(evidence=evidence, reviewable=True)
    choice = choices.get((_digest(row["id"]), evidence))
    if not choice:
        return row
    key = choice["scoped_key"]
    if key is not None and key not in records:
        return row
    return {
        **row,
        "key": key or "",
        "reason": "A sysadmin linked this repair." if key else "A sysadmin ruled out a link to System health.",
        "after": "history" if key else "unrelated",
        "review": choice,
        "blocked": False,
    }


def _issues(trace: _Trace, scopes: dict, records: dict[str, Record], choices: dict) -> Iterator[dict]:
    by_episode = {str(record.episode): key for key, record in records.items()}
    for ref, signatures in sorted(trace.signatures.items()):
        keys = sorted({key for sig in signatures if sig for key in scopes[sig]})
        episodes = trace.episodes[ref]
        if episodes:
            keys = sorted(set(keys) | {by_episode[episode] for episode in episodes if episode in by_episode})
        receipt = trace.receipts.get(ref)
        key = receipt["scoped_key"] if receipt else keys[0] if len(keys) == 1 else ""
        conflict = bool(receipt and keys and key not in keys)
        row = _row(
            f"issue:{ref}",
            key,
            "Keep the repair link." if receipt else "Link this issue without starting work.",
            before="linked" if receipt else None,
            ref=ref,
            sources=trace.sources[ref],
            parts=sorted(trace.parts[ref]),
            signatures=sorted(signatures - {""}),
            candidates=keys,
        )
        if receipt:
            row.update(episode=receipt["episode"], revision=receipt["revision"], version=receipt["policy_version"])
        if conflict:
            row.update(blocked=True, after="held", reason="The issue and its repair record name different problems.")
        elif not receipt and (not key or records[key].ambiguous or episodes - {str(records[key].episode)}):
            row.update(blocked=True, after="held", reason=REVIEW)
            row = _review(row, choices, records)
        if row["key"] and not receipt:
            record = records[row["key"]]
            row.update(episode=str(record.episode), revision=record.revision, version=record.decision.version)
        yield row


def _task_sources(conn: psycopg.Connection, trace: _Trace) -> dict[str, dict]:
    """Recover the issue when a goal created its task before recording the membership."""
    ids = sorted(trace.tasks.keys() | trace.fixes.keys())
    tasks = {
        task["id"]: task for task in task_history.tasks(conn, sorted(trace.signatures), sorted(trace.goals), ids, PAGE)
    }
    for task in tasks.values():
        ref, goal = task["external_ref"], task["goal_id"]
        if ref in trace.signatures:
            trace.tasks[task["id"]].add(ref)
        elif goal in trace.goals and task["task_type"] not in ("plan", "review", "fix") and not task["parent_task_id"]:
            trace.trace(ref, {"task": task["id"], "goal": goal}, trace.goals[goal])
            trace.tasks[task["id"]].add(ref)
    # A card can name the first part's task and show the whole issue. Use the
    # card only when the task, its membership and the original receipt lack a ref.
    for task_id, refs in trace.fixes.items():
        if not trace.tasks[task_id]:
            trace.tasks[task_id].update(refs)
    return tasks


def _tasks(
    tasks: dict[str, dict], trace: _Trace, issues: dict[str, dict], records: dict[str, Record], choices: dict
) -> Iterator[dict]:
    for task_id in sorted(set(tasks) | set(trace.tasks)):
        task = tasks.get(task_id)
        refs = set(trace.tasks[task_id])
        parent = task and task["parent_task_id"]
        seen = {task_id}
        while parent in tasks and parent not in seen:
            seen.add(parent)
            refs.update(trace.tasks[parent])
            parent = tasks[parent]["parent_task_id"]
        known = sorted(ref for ref in refs if ref in issues and issues[ref]["after"] != "unrelated")
        keys = sorted({issues[ref]["key"] for ref in known})
        linked = trace.task_links.get(task_id)
        row = _row(
            f"task:{task_id}",
            keys[0] if len(keys) == 1 else "",
            "Keep the repair task." if linked else "Link this task without starting it.",
            before=task and task["status"],
            task_id=task_id,
            task=task,
            refs=known,
            keys=keys,
            linked=linked,
        )
        if not task:
            row.update(blocked=True, after="held", reason="Check the missing task before switching.")
        elif linked and sorted(linked) != known:
            row.update(blocked=True, after="held", reason="The task and its repair record name different issues.")
        elif not refs or not refs.issubset(issues):
            row.update(blocked=True, after="held", reason=REVIEW)
            row = _review(row, choices, records)
            if row["key"] and not row["blocked"]:
                ref = records[row["key"]].issue
                if ref in issues and issues[ref]["key"] == row["key"]:
                    row["refs"] = [ref]
                else:
                    row.update(blocked=True, after="held", reason="The selected problem has no matching issue.")
        elif not known:
            row.update(
                after="unrelated",
                reason="A sysadmin ruled out a link to System health.",
                reviews={ref: issues[ref]["evidence"] for ref in sorted(refs)},
            )
        elif any(issues[ref]["blocked"] for ref in known):
            row.update(blocked=True, after="held", reason="Check the issues this task covers.")
        if (
            task
            and task["status"] == "queued"
            and task["legacy_start_attempt"] == task["retries"]
            and row["after"] != "unrelated"
        ):
            row.update(blocked=True, after="held", reason="Wait for the queued repair to start or end.")
        yield row


def inventory(conn: psycopg.Connection, records: dict[str, Record], now: datetime) -> Iterable[dict]:
    """Read all local sources at the caller's cutoff, with no age filter or tracker request."""
    trace = _Trace()
    scopes: dict[str, set[str]] = defaultdict(set)
    for key, record in sorted(records.items()):
        if record.signature:
            scopes[record.signature].add(key)
        if record.issue:
            trace.trace(record.issue, {"decision": key}, record.signature)
    with conn.transaction():
        choices = {
            (row["source"], row["evidence"]): row
            for row in _read(
                conn, "SELECT source, evidence, scoped_key, actor, decided_at FROM planner.health_repair_review"
            )
        }
        yield from _sources(conn, trace, scopes)
        tasks = _task_sources(conn, trace)
        issues = {row["ref"]: row for row in _issues(trace, scopes, records, choices)}
        yield from issues.values()
        yield from _tasks(tasks, trace, issues, records, choices)


def resolve(conn: psycopg.Connection, row: dict, key: str | None, actor: str, now: datetime) -> None:
    """Record the sysadmin's choice for a saved preview row. Only a later switch can activate it."""
    if not row.get("reviewable") or not actor.strip() or key is not None and not key.strip():
        raise errors.NotNow(CHANGED)
    saved = conn.execute(
        "INSERT INTO planner.health_repair_review (source, evidence, scoped_key, actor, decided_at) "
        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (source,evidence) DO UPDATE "
        "SET scoped_key=EXCLUDED.scoped_key, actor=EXCLUDED.actor, decided_at=EXCLUDED.decided_at "
        "WHERE health_repair_review.applied_by IS NULL",
        (_digest(row["id"]), row["evidence"], key, actor, now),
    )
    if not saved.rowcount:
        raise errors.NotNow(CHANGED)


def _task_evidence(task: dict, reviews: dict[str, str]) -> str:
    """A retry is the same work. A different goal, parent or reviewed input is not."""
    return _digest([task["external_ref"], task["goal_id"], task["parent_task_id"], task["task_type"], reviews])


def _still_unrelated(conn: psycopg.Connection, task_id: str, evidence: str, run: UUID) -> bool:
    """Recheck just this task and the parents whose inputs it inherited."""
    family = {}
    current = task_id
    while current and current not in family:
        task = task_store.rows_of(conn, [current]).get(current)
        if not task:
            return False
        family[current] = task
        current = task["parent_task_id"]
    refs = {
        ref
        for (ref,) in conn.execute(
            "SELECT ref FROM planner.health_repair_inputs WHERE task_id=ANY(%s)", (list(family),)
        )
        if ref
    }
    external = {task["external_ref"] for task in family.values()}
    if conn.execute(
        "SELECT 1 FROM planner.health_repair_task WHERE task_id=ANY(%s) "
        "UNION ALL SELECT 1 FROM planner.health_repair_issue WHERE ref=ANY(%s) "
        "UNION ALL SELECT 1 FROM planner.health_problem WHERE fix_task_id=ANY(%s) OR issue_ref=ANY(%s) LIMIT 1",
        (list(family), list(refs | external), list(family), list(refs | external)),
    ).fetchone():
        return False
    inputs = {_digest(f"issue:{ref}") for ref in refs}
    sources = inputs | {_digest(f"issue:{ref}") for ref in external} | {_digest(f"task:{task_id}")}
    reviews = dict(
        conn.execute(
            "SELECT source, evidence FROM planner.health_repair_review "
            "WHERE source=ANY(%s) AND scoped_key IS NULL AND applied_by=%s",
            (list(sources), run),
        )
    )
    return inputs <= reviews.keys() and _task_evidence(family[task_id], reviews) == evidence


def unrelated(conn: psycopg.Connection, *, ref: str | None = None, task_id: str | None = None) -> bool:
    """Only an approved review can exempt a source from repair checks."""
    if task_id:
        saved = conn.execute(
            "SELECT evidence, applied_by FROM planner.health_repair_exemption WHERE source=%s",
            (_digest(f"task:{task_id}"),),
        ).fetchone()
        if saved:
            return _still_unrelated(conn, task_id, *saved)
    sources = [_digest(name) for name in (f"issue:{ref}" if ref else "", f"task:{task_id}" if task_id else "") if name]
    return bool(
        conn.execute(
            "SELECT 1 FROM planner.health_repair_review WHERE source=ANY(%s) AND applied_by IS NOT NULL "
            "AND scoped_key IS NULL AND NOT EXISTS (SELECT FROM planner.health_repair_issue WHERE ref=%s) "
            "AND NOT EXISTS (SELECT FROM planner.health_repair_task WHERE task_id=%s) LIMIT 1",
            (sources, ref, task_id),
        ).fetchone()
    )


def held(conn: psycopg.Connection, refs: Sequence[str]) -> bool:
    """Identify links that need fresh permission rather than an old filing receipt."""
    return bool(
        conn.execute(
            "SELECT 1 FROM planner.health_repair_issue WHERE ref=ANY(%s) AND inventory_run IS NOT NULL LIMIT 1",
            (list(refs),),
        ).fetchone()
    )


def _activate(conn: psycopg.Connection, run_id: UUID, choice: dict) -> None:
    """The new review takes effect only if no one revised it since approval."""
    conn.execute(
        "UPDATE planner.health_repair_review SET applied_by=NULL WHERE source=%s AND evidence<>%s "
        "AND applied_by IS NOT NULL",
        (choice["source"], choice["evidence"]),
    )
    changed = conn.execute(
        "UPDATE planner.health_repair_review SET applied_by=%(run)s WHERE source=%(source)s AND evidence=%(evidence)s "
        "AND scoped_key IS NOT DISTINCT FROM %(scoped_key)s AND actor=%(actor)s AND decided_at=%(decided_at)s",
        {**choice, "run": run_id},
    )
    if not changed.rowcount:
        raise errors.NotNow(CHANGED)


def _link(row: dict, records: dict[str, Record], run_id: UUID) -> tuple:
    record = records.get(row["key"])
    if not record or (str(record.episode), record.revision, record.decision.version) != (
        row["episode"],
        row["revision"],
        row["version"],
    ):
        raise errors.NotNow(CHANGED)
    return (
        row["ref"],
        decisions.GENERATION,
        record.key,
        record.episode,
        record.revision,
        record.decision.version,
        run_id,
    )


def apply(
    conn: psycopg.Connection,
    run_id: UUID,
    rows: Iterable[dict],
    records: dict[str, Record],
    now: datetime,
    *,
    rollback: bool,
) -> None:
    """Install the reviewed links under the generation lock. Rollback keeps this shared history."""
    for batch in batched(rows, PAGE):
        task_history.hold_queued(
            conn, [row["task_id"] for row in batch if row["before"] == "queued" and "task_id" in row]
        )
        issues, tasks, exemptions = [], [], []
        for row in batch:
            if row["blocked"]:
                raise errors.NotNow(CHANGED)
            if choice := row.get("review"):
                _activate(conn, run_id, choice)
            if row["after"] == "unrelated":
                if "task_id" in row:
                    reviews = {_digest(f"issue:{ref}"): value for ref, value in row.get("reviews", {}).items()}
                    if choice:
                        reviews[choice["source"]] = choice["evidence"]
                    if not reviews:
                        raise errors.NotNow(CHANGED)
                    exemptions.append((_digest(row["id"]), _task_evidence(row["task"], reviews), run_id))
                continue
            if row["id"].startswith("issue:") and not row["before"]:
                issues.append(_link(row, records, run_id))
            elif row["id"].startswith("task:") and not row["linked"]:
                tasks.append((row["task_id"], row["refs"]))
        with conn.cursor() as cur:
            if exemptions:
                cur.executemany(
                    "INSERT INTO planner.health_repair_exemption (source, evidence, applied_by) VALUES (%s,%s,%s) "
                    "ON CONFLICT (source) DO UPDATE SET evidence=EXCLUDED.evidence, applied_by=EXCLUDED.applied_by",
                    exemptions,
                )
            if issues:
                cur.executemany(
                    "INSERT INTO planner.health_repair_issue AS i "
                    "(ref, generation, scoped_key, episode, revision, policy_version, inventory_run) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (ref) DO UPDATE SET inventory_run=i.inventory_run "
                    "WHERE (i.inventory_run,i.generation,i.scoped_key,i.episode,i.revision,i.policy_version)="
                    "(EXCLUDED.inventory_run,EXCLUDED.generation,EXCLUDED.scoped_key,EXCLUDED.episode,"
                    "EXCLUDED.revision,EXCLUDED.policy_version)",
                    issues,
                )
                if cur.rowcount != len(issues):
                    raise errors.NotNow(CHANGED)
            if tasks:
                cur.executemany(
                    "INSERT INTO planner.health_repair_task AS t (task_id, refs) VALUES (%s,%s) "
                    "ON CONFLICT (task_id) DO UPDATE SET refs=t.refs WHERE t.refs=EXCLUDED.refs",
                    tasks,
                )
                if cur.rowcount != len(tasks):
                    raise errors.NotNow(CHANGED)
