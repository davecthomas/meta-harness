"""Rules Muxxy learns about a repo from its work, written into the repo's AGENTS.md (docs/technical-design.md, "Repository guidance",
Learning rules).

Once a day for each repo, a planner pass reads what the day's work said about it: each review's findings and each
message a person sent a running task. A small model turns that evidence into candidate rules, or says which kept
candidate new evidence supports. A candidate seen in 3 events across 2 tasks becomes a rule. The next coding run in
the repo whose task holds the repo's claim (run_service/guidance.py) is asked to add it to AGENTS.md, and the rule
is proposed with that task.

The file is the person's. When the repo's AGENTS.md changes, or a task that proposed rules has merged, the same
pass asks the model which rules the file still says. A rule it says is kept, reworded or not. A kept rule it no longer
says is removed: it never goes to a run again, and the model sees it as removed so it is never learned again. A
rule a merged pull request lacks goes back to waiting, and is removed when a second merged pull request in a row
lacks it. A task that ended without merging gives its rules back, for the next coding run.

The run service tells the planner the repo's AGENTS.md as each coding run read it, at its base commit, so this
module reads no file from the code host.

Every repo is also offered Muxxy's standard design and scope rules once (config/skills/design-and-scope/rules.md,
origin `standard`). They wait as rules from the first time a coding run there tells the planner its AGENTS.md, and
then go the way a learned rule goes: proposed with the task that holds the repo's claim, kept while the file says
them, and never offered again once a person takes one out.

planner/repo_rules.py holds every change of a rule.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

from meta_harness import code_hosts
from meta_harness import prompts
from meta_harness import acting, ai, db, errors, work
from meta_harness import outbound
from meta_harness.outbound import rules as writing_rules
from meta_harness.config import skills
from meta_harness.planner import repo_rules, sizing, store
from meta_harness.tasks import reviews

log = logging.getLogger("meta_harness.planner")

# How often the pass looks, and how often a repo's evidence is learned from.
EVERY_SECONDS = 60 * 60.0
LEARN_EVERY = timedelta(hours=24)
# How long the rules a cut answer left unjudged wait before the model is asked about them again, while the file's
# blob stays the same: the same request would be cut the same way next hour.
CUT_WAIT = timedelta(hours=24)
# A candidate becomes a rule once seen in this many events across this many tasks.
MIN_EVENTS = 3
MIN_TASKS = 2
# The most new candidates one pass takes for a repo, and the most evidence items it sends.
MAX_NEW = 3
MAX_ITEMS = 60
# The most item numbers the model is asked to cite under one candidate, and the most kept candidates it is asked to
# cite new evidence under. They keep its answer inside max_response_tokens.
MAX_CITED = 6
MAX_SUPPORTS = 10
# How many events one read returns; the reads go on until one returns fewer.
READ_PAGE = 1000
# What the day's work said: a finding judged or dismissed, a pull request's checks, and a person's message.
EVIDENCE_TYPES = "finding_resolved,finding_dismissed,pull_request_checks,operator_message"
# A task in one of these has ended without its pull request merging: the rules it proposed go back.
UNMERGED = ("failed", "canceled")

# The answer's bounds are in the descriptions: the model provider refuses a schema with maxItems
# (planner/next_steps.py). _apply keeps no more than MAX_NEW new candidates.
_CITED: dict[str, Any] = {
    "type": "array",
    "description": f"The evidence item numbers that support it, at most {MAX_CITED}.",
    "items": {"type": "integer"},
}
LEARN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "supports": {
            "type": "array",
            "description": f"Kept candidates the new evidence supports, at most {MAX_SUPPORTS}.",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "items": _CITED},
                "required": ["id", "items"],
            },
        },
        "new": {
            "type": "array",
            "description": f"New candidate rules, at most {MAX_NEW}.",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "items": _CITED},
                "required": ["text", "items"],
            },
        },
    },
    "required": ["supports", "new"],
}
KEEP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"said": {"type": "array", "items": {"type": "integer"}}},
    "required": ["said"],
}

# One structured model call: (work, system, prompt, schema) -> the answer's data.
Ask = Callable[[work.Work, prompts.Prompt, prompts.Prompt, dict[str, Any]], Awaitable[dict[str, Any]]]


@cache
def _filed() -> dict[str, Any]:
    return json.loads(sizing.PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))["lessons"]


def settings() -> dict[str, Any]:
    """config/planner.json's lessons, with the model the AI models configuration names for the write job."""
    from meta_harness.config import ai_models

    return ai_models.with_model("write", _filed())


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's lessons."""
    name = sizing.PLANNER_CONFIG_PATH.name
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{name}: no lessons settings ({err})") from err
    for key in ("engine", "model"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise RuntimeError(f"{name}: lessons.{key} must name one")
    for key in ("max_response_tokens", "item_chars"):
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{name}: lessons.{key} must be a positive whole number")
    where = f"config/skills/{skills.RULES_SKILL}/{skills.RULES_FILE}"
    try:
        standard = skills.standard_rules()
    except OSError as err:
        raise RuntimeError(f"{where}: cannot be read ({err}). It holds the rules Muxxy offers each repo") from err
    except ValueError as err:
        raise RuntimeError(f"{where}: {err}") from err
    if not standard:
        raise RuntimeError(f"{where}: holds no rules. Each is a line that starts with '- ' and ends with its key")


async def _ask(
    asking: work.Work, system: prompts.Prompt, prompt: prompts.Prompt, schema: dict[str, Any]
) -> dict[str, Any]:
    config = settings()
    answer = await ai.ask(
        asking,
        "write",
        f"{config['engine']}:{config['model']}",
        # A rule's words go into the repo's AGENTS.md, so they follow the writing rules.
        writing_rules.after(system),
        prompt,
        schema,
        max_tokens=int(config["max_response_tokens"]),
        purpose="lessons",
    )
    data = answer.raw.get("data")
    if answer.raw.get("finish_reason") != "complete" or not isinstance(data, dict):
        raise RuntimeError(f"the model did not finish ({answer.raw.get('finish_reason')})")
    return data


def _session() -> Any:
    return db.session(work.Work.for_deployment("the rules Muxxy learns for a repo's AGENTS.md"), autocommit=True)


def seen(repo: str, blob: str, text: str, task_id: str = "") -> list[dict[str, Any]]:
    """Keeps the repo's AGENTS.md as a coding run read it, and returns the rules waiting to go into it, with the
    ones already proposed with the run's task, since a later run of that task may start again from the base.

    A repo is offered each standard rule once (repo_rules.offer). A standard rule rules.md no longer holds is not
    offered."""
    standard = skills.standard_rules()
    with _session() as conn:
        conn.execute(
            "INSERT INTO planner.repo_guidance (repo, blob, text) VALUES (%s, %s, %s) ON CONFLICT (repo) DO UPDATE "
            "SET blob = EXCLUDED.blob, text = EXCLUDED.text, seen_at = now()",
            (repo, blob, text),
        )
        repo_rules.offer(conn, repo, standard)
        return repo_rules.waiting(conn, repo, task_id, [key for key, _ in standard])


def take(repo: str, task_id: str, ids: list[int]) -> list[dict[str, Any]]:
    """Proposes these waiting rules with the task whose run adds them to AGENTS.md (repo_rules.take)."""
    with _session() as conn:
        return repo_rules.take(conn, repo, task_id, ids)


def _read(events: Any, **filters: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    position = 0
    while True:
        page = events.read(position, READ_PAGE, **filters).get("events") or []
        found.extend(page)
        if len(page) < READ_PAGE:
            return found
        position = int(page[-1]["position"])


def _evidence(events: Any, since: datetime) -> list[dict[str, Any]]:
    """What the work since then said about its repos, each item {task_id, kind, text, at}: a review finding the next
    round judged fixed, a finding a person dismissed (which the repo does not want), checks that failed and then
    passed after a fix, and a person's message to a running task. A finding unjudged, or judged not fixed, says
    nothing yet. The items are in the order of the events that made them (`at`, the event's position), oldest
    first, so a cut that keeps the end keeps the newest evidence whatever task it came from."""
    window = _read(events, event_type=EVIDENCE_TYPES, since=since.isoformat())
    by_task: dict[str, list[dict[str, Any]]] = {}
    for event in window:
        if event.get("task_id"):
            by_task.setdefault(str(event["task_id"]), []).append(event)
    found: list[dict[str, Any]] = []
    for task_id, mine in by_task.items():
        mine.sort(key=lambda e: int(e.get("position") or 0))
        for event in mine:
            text = str((event.get("payload") or {}).get("text") or "").strip()
            if event.get("event_type") == "operator_message" and text:
                kind = "a person's message to the running task"
                found.append({"task_id": task_id, "kind": kind, "text": text, "at": _position(event)})
        found += _judged_findings(events, task_id, mine)
        found += _repaired_checks(task_id, mine)
    found.sort(key=lambda item: item["at"])
    return found


def _position(event: dict[str, Any]) -> int:
    """Where the event sits in the event log, which orders events by when they happened."""
    return int(event.get("position") or 0)


def _judged_findings(events: Any, task_id: str, mine: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The task's findings that were judged fixed or dismissed in the window, with their text."""
    judged = {
        (p.get("round"), p.get("finding")): _position(e)
        for e in mine
        if (p := e.get("payload") or {}) and (e.get("event_type") == "finding_dismissed" or p.get("outcome") == "fixed")
    }
    if not judged:
        return []
    history = _read(events, task_id=task_id, event_type=",".join(reviews.REVIEW_EVENT_TYPES))
    found: list[dict[str, Any]] = []
    for shown in reviews.rounds({"status": ""}, history):
        for finding in shown["findings"]:
            if (shown["round"], finding["n"]) not in judged or not str(finding["body"]).strip():
                continue
            text = f"{finding['path']}: {finding['body']}" if finding.get("path") else str(finding["body"])
            at = judged[(shown["round"], finding["n"])]
            if finding["outcome"] == "dismissed":
                why = str((finding.get("dismissed") or {}).get("reason") or "").strip()
                kind = "a review finding a person dismissed: the repository does not want this"
                text = f"{text} (why: {why})" if why else text
                found.append({"task_id": task_id, "kind": kind, "text": text, "at": at})
            elif finding["outcome"] == "fixed":
                kind = "a review finding the next round judged fixed"
                found.append({"task_id": task_id, "kind": kind, "text": text, "at": at})
    return found


def _repaired_checks(task_id: str, mine: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Checks of the task's pull request that failed and then passed after a fix, in the window, each with the
    commit it failed on, so its job's log can be read (`_with_logs`)."""
    found: list[dict[str, Any]] = []
    failed: dict[str, str] = {}
    for event in mine:
        if event.get("event_type") != "pull_request_checks":
            continue
        payload = event.get("payload") or {}
        if payload.get("state") == "failed":
            failed |= {str(name): str(payload.get("head_sha") or "") for name in payload.get("failed") or []}
        elif payload.get("state") == "passed" and failed:
            kind = "a check that failed, then passed after a fix run"
            found += [
                {"task_id": task_id, "kind": kind, "text": name, "check": (name, sha), "at": _position(event)}
                for name, sha in failed.items()
            ]
            failed = {}
    return found


async def _with_logs(
    host: code_hosts.CodeHost, repo: str, goal_id: str, items: list[dict[str, Any]], chars: int
) -> None:
    """Adds each repaired check's failed job log to its item, so a rule can say what failed. The code host is read
    as the goal's operator. A log that cannot be read leaves the check's name alone."""
    for item in items:
        if "check" not in item:
            continue
        name, sha = item.pop("check")
        if not sha:
            continue
        try:
            with work.current().acting(await asyncio.to_thread(acting.of_goal, goal_id or None)).run():
                runs = await host.check_runs(repo, sha)
                run = next((r for r in runs if r.name == name and r.actions_run and r.ended == code_hosts.FAILED), None)
                log_text = await host.failed_job_log(repo, run.actions_run, name) if run and run.actions_run else ""
        except errors.MuxxyError as err:
            log.warning(
                "lessons: the log of %s in %s could not be read: %s", name, repo, err, extra={"problem": "work"}
            )
            continue
        if log_text.strip():
            # The log's end is where it says why it failed.
            item["text"] = f"{name}, whose log ended:\n{log_text.strip()[-chars:]}"


def payer(items: list[dict[str, Any]]) -> str:
    """The goal that pays for a call about these items: the one whose tasks gave most of them (each item's goal_id),
    and of two that gave as many, the one whose evidence is newest, so the same goal pays whenever it is asked. ""
    when the items name no goal, or most of them name none."""
    goals = [str(item.get("goal_id") or "") for item in items]
    # The items are oldest first (_evidence), and max keeps the first of equals: the newest goes first.
    return max(dict.fromkeys(reversed(goals)), key=goals.count, default="")


def _learn_prompt(
    guidance: str, rules: list[dict[str, Any]], items: list[dict[str, Any]], chars: int
) -> prompts.Prompt:
    """What the model reads to learn rules (config/prompts/learn-rules-input.txt): the repository's AGENTS.md,
    the rules kept and removed so far, and the numbered evidence."""
    kept = [{"id": r["id"], "rule": r["text"]} for r in rules if r["status"] != "removed"]
    removed = [r["text"] for r in rules if r["status"] == "removed"]
    listed = [
        {"item": n, "task": item["task_id"], "kind": item["kind"], "text": item["text"][:chars]}
        for n, item in enumerate(items, start=1)
    ]
    return prompts.render(
        "learn-rules-input",
        guidance=guidance.strip() or prompts.render("no-agents-md"),
        kept=json.dumps(kept, indent=1),
        removed=json.dumps(removed, indent=1),
        evidence=json.dumps(listed, indent=1),
    )


def _keep_prompt(guidance: str, judged: list[dict[str, Any]]) -> prompts.Prompt:
    """What the model reads to say which rules the AGENTS.md still says (config/prompts/keep-rules-input.txt)."""
    listed = json.dumps([{"id": r["id"], "rule": r["text"]} for r in judged], indent=1)
    return prompts.render("keep-rules-input", guidance=guidance.strip() or prompts.render("no-agents-md"), rules=listed)


def _apply(conn: Any, repo: str, goal_id: str, answer: dict[str, Any], items: list[dict], rules: list[dict]) -> None:
    """Counts the evidence the model cited under each candidate, adds its new ones, and makes a rule of each
    candidate seen often enough. Item numbers it made up are ignored, and a removed rule never comes back."""

    def cited(numbers: Any) -> list[dict[str, Any]]:
        return [items[n - 1] for n in dict.fromkeys(numbers or []) if isinstance(n, int) and 1 <= n <= len(items)]

    removed = {r["text"].strip().lower() for r in rules if r["status"] == "removed"}
    known = {r["id"] for r in rules if r["status"] != "removed"}
    for support in answer.get("supports") or []:
        found = cited(support.get("items"))
        if support.get("id") in known and found:
            repo_rules.support(conn, support["id"], [i["task_id"] for i in found])
    for new in (answer.get("new") or [])[:MAX_NEW]:
        text = " ".join(str(new.get("text") or "").split())[:500]
        found = cited(new.get("items"))
        if not text or not found or text.lower() in removed:
            continue
        repo_rules.add_candidate(conn, repo, text, {i["task_id"] for i in found}, len(found), goal_id)
    repo_rules.promote(conn, repo, MIN_EVENTS, MIN_TASKS)


async def learn(
    events: Any, tasks: Any, host: code_hosts.CodeHost, ask: Ask = _ask, now: datetime | None = None
) -> None:
    """Learns from the day's work in each repo a coding run has read, once a day per repo. Each call is paid by the
    goal whose tasks gave most of the evidence it sends (`payer`)."""
    now = now or datetime.now(UTC)
    with _session() as conn:
        due = conn.execute(
            "SELECT repo, text, learned_at FROM planner.repo_guidance WHERE learned_at IS NULL OR learned_at < %s",
            (now - LEARN_EVERY,),
        ).fetchall()
    if not due:
        return
    oldest = min((row[2] or now - LEARN_EVERY) for row in due)
    items = await asyncio.to_thread(_evidence, events, oldest)
    owners: dict[str, dict[str, Any]] = {}
    for item in items:
        if item["task_id"] not in owners:
            try:
                owners[item["task_id"]] = await asyncio.to_thread(tasks.get, item["task_id"])
            except Exception as err:  # noqa: BLE001 - a task that cannot be read gives no evidence
                log.warning("lessons: task %s could not be read: %s", item["task_id"], err, extra={"problem": "work"})
                owners[item["task_id"]] = {}
    config = settings()
    for repo, guidance, learned_at in due:
        mine = [i for i in items if str(owners[i["task_id"]].get("repo") or "").lower() == repo.lower()][-MAX_ITEMS:]
        if len({i["task_id"] for i in mine}) >= MIN_TASKS:
            mine = [{**i, "goal_id": str(owners[i["task_id"]].get("goal_id") or "")} for i in mine]
            try:
                await _with_logs(host, repo, payer(mine), mine, int(config["item_chars"]))
                await _learn_repo(repo, guidance, mine, ask, int(config["item_chars"]))
            except Exception as err:  # noqa: BLE001 - the repo is tried again next pass; the others go on
                log.warning("lessons: could not learn from %s's work: %s", repo, err, extra={"problem": "work"})
                continue
        with _session() as conn:
            conn.execute("UPDATE planner.repo_guidance SET learned_at = %s WHERE repo = %s", (now, repo))


async def _learn_repo(repo: str, guidance: str, items: list[dict], ask: Ask, chars: int) -> None:
    """Asks the model what these items teach about the repo, and keeps what it answers. An answer that ran past its
    length limit is asked for once more, of the newest half of the items, which asks for a shorter one: they are
    oldest first (_evidence), so the newest half is the end.

    Each of the two calls is paid by the goal whose tasks gave most of the items it sends (`payer`), and a rule is the
    goal's that paid for the call that found it. The second call's items can be mostly another goal's, with another
    owner: paying for it as the first call's goal billed that owner's work to someone else."""
    with _session() as conn:
        rules = repo_rules.every(conn, repo)
    for sent in (items, items[len(items) // 2 :]):
        goal_id = payer(sent)
        with _session() as conn:
            goal = store.get(conn, goal_id) if goal_id else None
        if goal is None:
            log.warning("lessons: %s's evidence names no goal to pay for it", repo, extra={"problem": "work"})
            return
        with work.Work.for_goal(goal).run():
            try:
                answer = await ask(
                    work.current(),
                    prompts.render("learn-rules"),
                    _learn_prompt(guidance, rules, sent, chars),
                    LEARN_SCHEMA,
                )
            except ai.AiError as err:
                if err.finish != "length":
                    raise
                continue
            # A new rule's words go into the repo's AGENTS.md, where people and agents read them.
            # A rule a person removed is matched by the words the model gave, so that check comes first.
            removed = {r["text"].strip().lower() for r in rules if r["status"] == "removed"}
            new = [
                {**n, "text": " ".join(str(n.get("text") or "").split())[:500]}
                for n in (answer.get("new") or [])[:MAX_NEW]
                if isinstance(n, dict)
            ]
            new = [n for n in new if n["text"] and n["text"].lower() not in removed]
            plain = await outbound.plain([n["text"] for n in new], reader=outbound.ENGINEER)
            answer["new"] = [{**n, "text": str(p).strip() or n["text"]} for n, p in zip(new, plain, strict=True)]
        with _session() as conn:
            _apply(conn, repo, goal_id, answer, sent, rules)
        return
    # The same evidence would be cut the same way next hour, so the repo waits a day (learn).
    log.warning(
        "lessons: the answer about %s's work was cut at its length limit twice; trying again in a day",
        repo,
        extra={"problem": "work"},
    )


async def check_kept(tasks: Any, ask: Ask = _ask) -> None:
    """Marks each rule Muxxy added kept or removed, by what the repo's AGENTS.md says now. Asked when the file
    changed since the last check, or when a task that proposed rules has merged."""
    with _session() as conn:
        repos = conn.execute(
            "SELECT g.repo, g.blob, g.text, g.checked_blob, g.seen_at, g.cut_rules, g.cut_at FROM planner.repo_guidance g "
            "WHERE EXISTS (SELECT 1 FROM planner.repo_rule r WHERE r.repo = g.repo AND r.status IN ('proposed', 'kept'))"
        ).fetchall()
    for repo, blob, text, checked, seen_at, cut_rules, cut_at in repos:
        # The rules the last check could not judge wait a day, unless the file changed since.
        waits = blob == checked and cut_at is not None and datetime.now(UTC) - cut_at < CUT_WAIT
        held = {int(n) for n in cut_rules or []} if waits else set()
        try:
            await _check_repo(repo, blob, text, checked, seen_at, held, tasks, ask)
        except Exception as err:  # noqa: BLE001 - checked again next pass
            log.warning("lessons: could not check %s's AGENTS.md: %s", repo, err, extra={"problem": "work"})


async def _check_repo(
    repo: str, blob: str, text: str, checked: str | None, seen_at: datetime, held: set[int], tasks: Any, ask: Ask
) -> None:
    """Judges the repo's kept rules, and the rules of each merged task once a coding run has read the file since
    that merge: a copy read before it cannot hold the task's lines yet.

    A rule the model could not judge, since its answer was cut at its length limit, stays as it is: it is not
    missed or removed. It is saved with the check, and `held` (the ones still waiting) leaves it out of the next
    checks for a day, so the same request is not sent again each hour."""
    with _session() as conn:
        rules = [r for r in repo_rules.every(conn, repo) if r["status"] in ("proposed", "kept")]
    merged: list[dict[str, Any]] = []
    for rule in [r for r in rules if r["status"] == "proposed"]:
        task = await asyncio.to_thread(tasks.get, rule["proposed_task"]) or {}
        status = str(task.get("status") or "")
        if status in UNMERGED:
            with _session() as conn:
                repo_rules.give_back(conn, rule["id"])
        elif status == "closed" and _after(seen_at, task.get("updated_at")):
            merged.append(rule)
            if task.get("goal_id"):
                # A standard rule names no goal until a task adds it: that task's goal pays for checking it.
                with _session() as conn:
                    repo_rules.paid_by(conn, rule["id"], str(task["goal_id"]))
    merged = [r for r in merged if r["id"] not in held]
    judged = [r for r in rules if r["status"] == "kept" and r["id"] not in held] + merged
    if not judged or (blob == checked and not merged):
        return
    # A rule the file says word for word needs no model to find it, and no model's miss takes it back.
    said = {r["id"] for r in judged if repo_rules.says(text, r["text"])}
    unjudged: set[int] = set()
    if unclear := [r for r in judged if r["id"] not in said]:
        found, unjudged = await _said_otherwise(repo, text, unclear, ask)
        said |= found
    waiting = {r["id"] for r in merged}
    with _session() as conn:
        repo_rules.keep(conn, [r["id"] for r in judged if r["id"] in said])
        for rule in judged:
            if rule["id"] in said or rule["id"] in unjudged:
                continue
            if rule["id"] in waiting:
                repo_rules.miss(conn, rule["id"])
            else:
                repo_rules.remove(conn, [rule["id"]])
        # A new cut starts a new day's wait for every rule still unjudged; the rules held from before keep theirs.
        conn.execute(
            "UPDATE planner.repo_guidance SET checked_blob = %s, cut_rules = %s, "
            "cut_at = CASE WHEN %s THEN now() WHEN %s THEN cut_at END WHERE repo = %s",
            (blob, sorted(unjudged | held) or None, bool(unjudged), bool(held), repo),
        )


async def _said_otherwise(repo: str, text: str, rules: list[dict[str, Any]], ask: Ask) -> tuple[set[int], set[int]]:
    """The rules the file says in other words, by the model's reading, and the rules it could not judge. The goal
    whose work taught or added the newest rule pays.

    An answer cut at its length limit is asked for once more, in two calls of half the rules each, since a shorter
    list asks for a shorter answer. The rules of a half still cut, or a lone rule, come back unjudged."""
    goal_id = next((r for r in _goal_rows(repo) if r), "")
    with _session() as conn:
        goal = store.get(conn, goal_id) if goal_id else None
    asking = work.Work.for_goal(goal) if goal else work.Work.for_deployment("checking the rules in a repo's AGENTS.md")
    said: set[int] = set()
    # A lone rule cannot be split, so a cut answer leaves it unjudged.
    unjudged: set[int] = set() if len(rules) > 1 else {r["id"] for r in rules}
    with asking.run():
        try:
            return await _said_of(text, rules, ask), set()
        except ai.AiError as err:
            if err.finish != "length":
                raise
        halves = [rules[: len(rules) // 2], rules[len(rules) // 2 :]] if len(rules) > 1 else []
        for half in halves:
            try:
                said |= await _said_of(text, half, ask)
            except ai.AiError as err:
                if err.finish != "length":
                    raise
                unjudged |= {r["id"] for r in half}
    if unjudged:
        log.warning(
            "lessons: the answer about %s's AGENTS.md was cut at its length limit; %d rules wait a day",
            repo,
            len(unjudged),
            extra={"problem": "work"},
        )
    return said, unjudged


async def _said_of(text: str, rules: list[dict[str, Any]], ask: Ask) -> set[int]:
    """One call: the rules of these the model reads the file to say. A number it made up is ignored."""
    answer = await ask(work.current(), prompts.render("keep-rules"), _keep_prompt(text, rules), KEEP_SCHEMA)
    asked = {r["id"] for r in rules}
    return {n for n in answer.get("said") or [] if isinstance(n, int) and n in asked}


def _after(seen_at: datetime, ended: Any) -> bool:
    """Whether the file was read after the task ended."""
    try:
        at = datetime.fromisoformat(str(ended))
    except ValueError:
        return False
    return seen_at > (at if at.tzinfo else at.replace(tzinfo=UTC))


def _goal_rows(repo: str) -> list[str]:
    """The goals whose work taught the repo's rules, newest rule first: the first pays for the check."""
    with _session() as conn:
        rows = conn.execute(
            "SELECT goal_id FROM planner.repo_rule WHERE repo = %s AND goal_id IS NOT NULL ORDER BY updated_at DESC",
            (repo,),
        ).fetchall()
    return [str(row[0]) for row in rows]


async def turn(events: Any, tasks: Any, host: code_hosts.CodeHost) -> None:
    """One pass: learn from each repo's day of work, then check the rules Muxxy added."""
    try:
        await learn(events, tasks, host)
    except errors.MuxxyError as err:
        log.warning("lessons: the day's evidence could not be read: %s", err, extra={"problem": "work"})
    await check_kept(tasks)
