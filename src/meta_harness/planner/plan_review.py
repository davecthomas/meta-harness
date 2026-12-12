"""Adversarial plan review: a second model tries to find what is wrong with a plan before it is approved.

One model writes a plan and misses its own mistakes: a step it never thought of, an order that cannot work, a
check that would pass with the work undone. Each pull request already gets a reviewer of another model than
its author's. A plan decides every pull request after it, and had none.

For a goal with `adversarial_review` on, once a plan is settled (no planning run in flight, and it can be
approved), a reviewer whose model family is not the planner's reads the goal, its specification, the code and
the plan, and records findings. Its instructions are the locked skill `adversarial-plan-review`, put in its
prompt: a pull request changes them, never a save. Every reviewer of another family is pinned, in list order, so the run moves to the next when one cannot go on;
the review records the first. Its run is a planning task like any other (type `plan`, a
read-only run that opens no pull request), told apart by its external ref, and it records its findings with
the review tool every review run has, `submit_review`.

When a review has findings that block, the planner revises the plan for them, changing only what they name
(plans.merge), and the reviewer looks again, for the planning configuration's `adversarial_review.max_rounds`
reviews at most. All of that is the planner's own work, done before the operator is asked anything, inside
what planning may spend unasked (planning_spend.py). What is still open after it is the operator's: have the
planner fix it, approve anyway, or dismiss it.

A review is of one plan version. An operator's edit makes another version, which is reviewed only when asked.
Approving or editing the plan ends a review that is running (cancel): its task is canceled and the review
keeps the findings it recorded, with state "canceled". After an edit that review still shows, with its
findings, until a review of a later version starts, and its findings do not block approving the edited version.
"""

import asyncio
from datetime import UTC, datetime
import logging
import re
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, goal_repos, outbound, prompts, said
from meta_harness.config import skills as shipped_skills
from meta_harness.config import store as config_store
from meta_harness.planner import plan_pass, planning, plans, specs
from meta_harness.planner.tracker import task_text
from meta_harness import errors

log = logging.getLogger("meta_harness.planner")

SKILL = "adversarial-plan-review"
# How many reviews one plan gets, unless the planning configuration says: a review, a revision, a second look.
DEFAULT_ROUNDS = 2
KINDS = ("missing_step", "order", "size", "repo", "check", "risk", "scope")
BLOCKING, ADVICE = "blocking", "advice"
# A finding's status. open: nothing has settled it. fixed: the reviewer said a revision fixed it. revised: the
# planner was sent back for it and nobody has looked again. dismissed: an operator said it is not a problem.
OPEN, FIXED, REVISED, DISMISSED = "open", "fixed", "revised", "dismissed"
COLUMNS = "goal_id, version, round, task_id, reviewer, state, summary, findings, created_at, updated_at"
_REF = re.compile(r"^plan-review(-asked)?:")
_KIND = re.compile(r"^\s*\[(\w+)\]\s*")
_CHANGE = re.compile(r"\n?\s*Change:\s*", re.IGNORECASE)


class ReviewError(errors.NotNow, RuntimeError):
    """The review cannot be done as asked. The message says why and what to do, for the operator."""


def is_review(task: dict) -> bool:
    """Whether a planning task is a plan's review, by its external ref."""
    return bool(_REF.search(str(task.get("external_ref") or "")))


def set_enabled(goal_id: str, on: bool) -> None:
    """Sets whether the goal's plans are reviewed."""
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET adversarial_review = %s, updated_at = now() WHERE id = %s", (on, goal_id))


def engine_of(candidate: str) -> str:
    """A candidate's model family: the engine in harness:<profile>/<engine>:<model>."""
    return str(candidate).partition("/")[2].partition(":")[0]


def reviewers() -> list[str]:
    """The candidates that may review a plan: the planning configuration's `adversarial_review.reviewers`, else
    the task policy's pull request reviewers, which are read-only runs with the review tool."""
    named = (planning.settings().get("adversarial_review") or {}).get("reviewers")
    if named:
        return [str(r) for r in named]
    try:
        return [
            str(r) for r in (config_store.current_document("task_policy").get("review") or {}).get("reviewers") or []
        ]
    except Exception:  # noqa: BLE001 - with no policy to read there is no reviewer, and the plan says so
        return []


def pick(planner_candidate: str, candidates: list[str]) -> list[str]:
    """Every reviewer whose model family is not the planner's, in list order; empty when there is none. The
    review task pins them all, so the run moves to the next when one cannot go on."""
    family = engine_of(planner_candidate)
    return [c for c in candidates if engine_of(c) and engine_of(c) != family]


def review_limit(config: dict[str, Any]) -> Any:
    """The spend limit of one plan review: the planning configuration's `adversarial_review.max_usd`, else its
    `max_usd`."""
    return (config.get("adversarial_review") or {}).get("max_usd") or config["max_usd"]


def max_rounds() -> int:
    try:
        found = int((planning.settings().get("adversarial_review") or {}).get("max_rounds", DEFAULT_ROUNDS))
    except (TypeError, ValueError):
        return DEFAULT_ROUNDS
    return found if found > 0 else DEFAULT_ROUNDS


def skill_text() -> str:
    """The reviewer's instructions: the shipped skill's text, without its frontmatter. Never the stored copy:
    the control plane puts this in a prompt, so a pull request decides what it says."""
    text = (shipped_skills.skills_dir() / SKILL / "SKILL.md").read_text(encoding="utf-8")
    return re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.DOTALL).strip()


def check_settings() -> None:
    """Raises RuntimeError when the reviewer's skill is missing or not locked."""
    shipped_skills.check_locked([SKILL])


def parse(review: dict[str, Any], round_no: int) -> list[dict[str, Any]]:
    """A review's findings as the plan keeps them, each with an id that stays its own: r<round>-<n>.

    The reviewer records with `submit_review`: `path` is the task a finding is about, and `body` is the kind
    in square brackets, what is wrong, and a line starting "Change:" with what would settle it. A finding that
    does not keep to that is still kept, with what it said."""
    found = []
    for n, raw in enumerate(review.get("findings") or [], start=1):
        body = str(raw.get("body") or "").strip()
        kind = _KIND.match(body)
        rest = body[kind.end() :] if kind else body
        says, change = (part.strip() for part in (_CHANGE.split(rest, maxsplit=1) + [""])[:2])
        task = str(raw.get("path") or "").strip()
        found.append(
            {
                "id": f"r{round_no}-{n}",
                "kind": kind.group(1).lower() if kind and kind.group(1).lower() in KINDS else "",
                "severity": BLOCKING if raw.get("blocking", True) else ADVICE,
                "says": says,
                "change": change,
                "tasks": [task] if task else [],
                "status": OPEN,
            }
        )
    return found


def _block(text: str) -> str:
    """A block of the prompt with the blank line that ends it, or nothing."""
    return f"{text}\n\n" if text else ""


def prompt(goal: dict, plan: dict, spec: dict | None, earlier: list[dict[str, Any]]) -> str:
    """What the reviewer is asked (config/prompts/review-plan.txt): its instructions, the goal, its specification,
    the plan in full with the planner's own summary and gaps, and on a later round its earlier findings."""
    shown = (
        prompts.render(
            "review-plan-spec", name=spec["name"], body=task_text(spec["text"]).strip()[: specs.PROMPT_CHARS]
        ).text
        if spec
        else ""
    )
    drafts = "".join(
        f"{planning.draft_heading(draft)}\n{draft['body'].strip()}\n\n" for draft in plan.get("drafts") or []
    )
    none_given = prompts.render("review-plan-no-change").text
    findings = "\n".join(
        prompts.render("review-plan-finding", id=f["id"], says=f["says"], change=f["change"] or none_given).text
        for f in earlier
    )
    return prompts.render(
        "review-plan",
        skill=skill_text(),
        title=goal.get("title") or "",
        statement=goal["statement"],
        repo=goal_repos.run_repos(goal["repos"])[0],
        repos=", ".join(goal["repos"]),
        others=goal_repos.where_others(goal["repos"]),
        spec=_block(shown),
        version=str(plan["version"]),
        drafts=drafts,
        summary=_block(prompts.render("review-plan-summary", summary=str(plan["summary"])).text)
        if plan.get("summary")
        else "",
        gaps=(
            _block(prompts.render("review-plan-gaps", gaps="\n".join(f"- {gap}" for gap in plan["gaps"])).text)
            if plan.get("gaps")
            else ""
        )
        # The work the plan leaves for a later plan (later_work.py): a requirement named there is no missing step.
        + (
            _block(prompts.render("review-plan-later", later="\n".join(f"- {line}" for line in plan["later"])).text)
            if plan.get("later")
            else ""
        ),
        earlier=prompts.render("review-plan-earlier", findings=findings).text if earlier else "",
    ).text


def revision_note(findings: list[dict[str, Any]]) -> str:
    """What the planner is told when it is sent back for a review's findings (config/prompts/revise-plan.txt)."""

    def said(f: dict[str, Any]) -> str:
        tasks = prompts.render("revise-plan-finding-tasks", tasks=", ".join(f["tasks"])).text if f["tasks"] else ""
        change = prompts.render("revise-plan-finding-change", change=f["change"]).text if f["change"] else ""
        return prompts.render(
            "revise-plan-finding",
            id=f["id"],
            tasks=f" {tasks}" if tasks else "",
            says=f["says"],
            change=f" {change}" if change else "",
        ).text

    lines = [said(f) for f in findings if f["severity"] == BLOCKING]
    advice = [said(f) for f in findings if f["severity"] == ADVICE]
    if advice:
        lines.append(prompts.render("revise-plan-advice", advice="\n".join(advice)).text)
    return prompts.render("revise-plan", findings="\n".join(lines)).text


def _row(row: dict) -> dict:
    for key in ("created_at", "updated_at"):
        row[key] = row[key].isoformat()
    return row


def rows(goal_id: str) -> list[dict]:
    """The goal's reviews, oldest first."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM planner.plan_review WHERE goal_id = %s ORDER BY version", (goal_id,))
        return [_row(r) for r in cur.fetchall()]


def _since_operator(goal_id: str, found: list[dict]) -> list[dict]:
    """The reviews of the plan as the planner has made it since an operator last made a version: one run of
    reviews and revisions. A version an operator made starts another."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT coalesce(max(version), 0) AS v FROM planner.plan WHERE goal_id = %s AND source = 'edited' "
            "AND created_by <> 'planner'",
            (goal_id,),
        )
        edited = cur.fetchone()["v"]
    return [r for r in found if r["version"] >= edited]


def _submitted(events: Any, task_id: str) -> dict | None:
    """What the task's reviewer last recorded with the review tool, or None."""
    page = events.read(0, 5000, task_id=task_id, event_type="review_submitted")
    last = max(page["events"], key=lambda e: e["position"], default=None)
    return (last or {}).get("payload")


def cancel(goal_id: str, tasks: Any, events: Any, who: str, reason: str) -> dict | None:
    """Ends the goal's running review: cancels its task and keeps the findings it recorded, with state
    "canceled". Returns the review's row, or None when no review runs. A task that already ended is no error."""
    running = next((r for r in rows(goal_id) if r["state"] == "running"), None)
    if running is None:
        return None
    try:
        tasks.cancel(running["task_id"], reason, who)
    except Exception as err:  # noqa: BLE001 - a task that already ended cannot be canceled, and the review ends
        log.info("goal %s: plan review task %s was not canceled: %s", goal_id, running["task_id"], err)
    review = _submitted(events, running["task_id"])
    findings = parse(review, running["round"]) if review else []
    summary = str((review or {}).get("summary") or "").strip()
    _set(goal_id, running["version"], state="canceled", findings=findings, summary=summary)
    events.emit(
        "plan_review_finished",
        {
            "goal_id": goal_id,
            "version": running["version"],
            "round": running["round"],
            "state": "canceled",
            "findings": len(findings),
            "blocking": sum(1 for f in findings if f["severity"] == BLOCKING),
        },
        actor=who,
        tags={"goal_id": goal_id},
    )
    return {**running, "state": "canceled", "findings": findings, "summary": summary}


def _set(goal_id: str, version: int, **fields: Any) -> None:
    sets = ", ".join(f"{name} = %s" for name in fields)
    values = [Jsonb(v) if name == "findings" else v for name, v in fields.items()]
    with db.session(autocommit=True) as conn:
        conn.execute(
            f"UPDATE planner.plan_review SET {sets}, updated_at = now() WHERE goal_id = %s AND version = %s",
            (*values, goal_id, version),
        )


# How long a saved plan version waits for its review to start. Past that the review reads as not started, and
# the plan's decision says so: a review that cannot start holds no plan without saying why.
DUE_SECONDS = 180
# Where the newest version's review stands (standing). NONE: it is owed none. DUE: the planner starts one at
# its next pass. RUNNING. UNFINISHED: one it is owed did not start, failed or was canceled, so the version has
# not been reviewed. DONE: a review of it ended with what it found.
NONE, DUE, RUNNING, UNFINISHED, DONE = "", "due", "running", "unfinished", "done"
# The states of a review that ended without reading the plan through.
NOT_READ = ("failed", "canceled")
# Who a run is recorded as when the planner starts it itself.
PLANNER = "planner"


def _row_of(found: list[dict], plan: dict) -> dict | None:
    """This run of reviews' row for the plan's version, or None."""
    return next((r for r in found if r["version"] == plan["version"]), None)


def owed(goal: dict, plan: dict | None, found: list[dict]) -> bool:
    """Whether the planner starts a review of the plan's newest version by itself: its goal has reviews on,
    the version is settled and has no review yet, and this run of reviews has rounds left. `maybe_start` and
    `standing` both ask this, so the page never says a review is coming that the planner will not start."""
    return bool(
        plan
        and goal.get("adversarial_review")
        and _settled(goal, plan)
        and _row_of(found, plan) is None
        and len(found) < max_rounds()
    )


def standing(goal: dict, plan: dict | None, now: datetime | None = None) -> str:
    """Where the review of the plan's newest version stands, from its records: NONE, DUE, RUNNING, UNFINISHED
    or DONE. The plan's decision, the planner's pass and YOLO read this one answer."""
    if not plan:
        return NONE
    found = _since_operator(goal["id"], rows(goal["id"]))
    row = _row_of(found, plan)
    if row is not None:
        if row["state"] == "running":
            return RUNNING
        return UNFINISHED if row["state"] in NOT_READ else DONE
    if not owed(goal, plan, found):
        return NONE
    try:
        saved = datetime.fromisoformat(str(plan.get("created_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return UNFINISHED
    return DUE if ((now or datetime.now(UTC)) - saved).total_seconds() < DUE_SECONDS else UNFINISHED


def due(goal: dict, plan: dict | None, now: datetime | None = None) -> bool:
    """Whether the plan's newest version is about to be reviewed (standing). A review starts at the sweep after
    a version is saved, so for that moment the plan read as ready, asked its open question and offered Approve,
    and then took all of it back when the review began."""
    return standing(goal, plan, now) == DUE


def not_started(goal: dict, plan: dict, reason: str, events: Any) -> bool:
    """Records that the review the version is owed could not start, with why, as a review that failed. The
    plan's page then says the plan was not reviewed and offers the review again, and the planner stops trying
    at each pass. Returns False when the version already has a review."""
    found = _since_operator(goal["id"], rows(goal["id"]))
    if _row_of(found, plan) is not None:
        return False
    round_no = len(found) + 1
    with db.session(autocommit=True) as conn:
        made = conn.execute(
            "INSERT INTO planner.plan_review (goal_id, version, round, task_id, reviewer, state, summary) "
            "VALUES (%s, %s, %s, NULL, '', 'failed', %s) ON CONFLICT DO NOTHING",
            (goal["id"], plan["version"], round_no, reason),
        )
    if made.rowcount != 1:
        return False
    events.emit(
        "plan_review_finished",
        {
            "goal_id": goal["id"],
            "version": plan["version"],
            "round": round_no,
            "state": "failed",
            "findings": 0,
            "blocking": 0,
        },
        actor=PLANNER,
        tags={"goal_id": goal["id"]},
    )
    return True


def marked(goal_id: str, plan: dict | None, goal: dict | None = None) -> dict | None:
    """The plan, with where its newest version's review stands (standing, which needs the goal): `reviewing`
    while one is running or is about to, `review_due` for about to, and `review_unfinished` for one the
    version is owed that did not start or did not read it through. Nothing about a plan is asked of the
    operator while a reviewer reads it or is about to (actions.actionable): the review may change it."""
    if plan is None:
        return None
    if goal:
        stands = standing(goal, plan)
    else:
        found = rows(goal_id)
        latest = found[-1] if found else None
        running = bool(latest and latest["state"] == "running" and latest["version"] == plan.get("version"))
        stands = RUNNING if running else NONE
    # And while an approval is creating its tasks: Approve is not asked for a second time.
    with db.session(autocommit=True) as conn:
        approving = plans.approval(conn, goal_id)["approving"]
    return {
        **plan,
        "reviewing": stands in (RUNNING, DUE),
        "review_due": stands == DUE,
        "review_unfinished": stands == UNFINISHED,
        "approving": approving,
    }


def current(goal_id: str) -> dict | None:
    """The plan's review as its page shows it: who reviewed, how many rounds, whether one is running, and
    every finding of this run of reviews with its status, merged across rounds. None when there is none."""
    every = rows(goal_id)
    found = _since_operator(goal_id, every)
    # A review canceled by an operator's edit is of the version before it: it stays, as it was, until a
    # review of a later version starts, and what it found is not asked of the edited version.
    stale = not found and bool(every) and every[-1]["state"] == "canceled"
    if stale:
        found = [every[-1]]
    if not found:
        return None
    findings = [f for r in found for f in r["findings"]]
    count = lambda *statuses: sum(1 for f in findings if f["status"] in statuses)  # noqa: E731
    open_blocking = [f for f in findings if f["status"] == OPEN and f["severity"] == BLOCKING]
    latest = found[-1]
    return {
        "reviewer": latest["reviewer"],
        "model": latest["reviewer"].rpartition(":")[2],
        "rounds": len(found),
        "state": latest["state"],
        "version": latest["version"],
        "task_id": latest["task_id"],
        # False for a review that could not start: its summary says why.
        "started": bool(latest["task_id"]),
        "summary": said.checked(latest["summary"] or ""),
        "findings": [_served(f) for f in findings],
        "counts": {
            "found": len(findings),
            "fixed": count(FIXED, REVISED),
            "open": 0 if stale else len(open_blocking),
            "advice": 0 if stale else sum(1 for f in findings if f["status"] == OPEN and f["severity"] == ADVICE),
            "dismissed": count(DISMISSED),
        },
    }


def _settled(goal: dict, plan: dict | None) -> bool:
    """Whether the plan is one to review now: the planner's own, finished, approvable, with nothing writing
    another."""
    return bool(
        plan
        and plan_pass.planning(goal)
        and not goal.get("plan_task_id")
        and not plan.get("invalid")
        and not plan.get("stopped_at")
        and plan.get("drafts")
        and plan["source"] in ("planned", "suggested")
    )


async def maybe_start(
    goal: dict, plan: dict | None, tasks: Any, events: Any, asked_by: str | None = None
) -> dict | None:
    """Starts a review of the goal's plan when it is due one. Returns the review's task, or None.

    A plan is due one when its goal has reviews on, it is settled, it has not been reviewed, and this run of
    reviews has rounds left (owed). asked_by: who asked for this review ("Review again"), so it is started for
    a version they edited too, whatever the rounds so far, and for a version whose review did not start,
    failed or was canceled. A person's asking is theirs to pay for. The planner's own asking, for a yolo
    goal, is held to what planning may spend without asking, as every run it starts is.

    Raises:
        ReviewError: No reviewer of another model family is configured, or the task could not be started.
    """
    person = bool(asked_by) and asked_by != PLANNER
    if plan is None or (not goal.get("adversarial_review") and not asked_by):
        return None
    if not _settled(goal, plan) and not (
        asked_by and plan and not plan.get("invalid") and not goal.get("plan_task_id")
    ):
        return None
    found = _since_operator(goal["id"], await asyncio.to_thread(rows, goal["id"]))
    row = _row_of(found, plan)
    if row is not None and not (asked_by and row["state"] in NOT_READ):
        return None
    if not asked_by and not owed(goal, plan, found):
        return None
    config = planning.settings()
    others = pick(str(config["candidate"]), reviewers())
    if not others:
        raise ReviewError(
            "no reviewer of another model family than the planner's is configured, so the plan was not reviewed. "
            "Add one to the task policy's review.reviewers, or to the planning configuration's "
            "adversarial_review.reviewers"
        )
    reviewer = others[0]
    round_no = row["round"] if row else len(found) + 1
    earlier = [f for r in found if r is not row for f in r["findings"] if f["status"] in (OPEN, REVISED)]
    limit = review_limit(config)
    from meta_harness.planner import planning_spend

    if why := await asyncio.to_thread(planning_spend.runaway, goal["id"], tasks):
        log.error("goal %s: no plan review was started: %s", goal["id"], why, extra={"problem": "defect"})
        raise ReviewError(f"the plan was not reviewed: {why}")
    if not person:
        why = await asyncio.to_thread(planning_spend.refusal, goal, config, tasks, events)
        if why:
            raise ReviewError(f"the plan was not reviewed: {why}")
    spec = await asyncio.to_thread(specs.of, goal["id"])
    try:
        task = await asyncio.to_thread(
            tasks.create,
            # One an operator asked for is theirs, and is not counted as planning done unasked. One that
            # follows a review of this version that did not finish is a task of its own, named for that one.
            external_ref=f"plan-review{'-asked' if person else ''}:{goal['id']}:{plan['version']}"
            + (f":after-{row['task_id']}" if row and row.get("task_id") else ""),
            repo=goal_repos.run_repos(goal["repos"])[0],
            reads=goal_repos.run_repos(goal["repos"])[1],
            task_type="plan",
            priority=goal["priority"],
            title=f"Review the plan: {goal.get('title') or goal['statement']}"[:300],
            description=prompt(goal, plan, spec, earlier),
            acceptance_checks=[],
            goal_id=goal["id"],
            pin=",".join(others),
            max_usd=str(limit),
        )
    except Exception as err:  # noqa: BLE001 - said to the operator, and tried again at the next pass
        raise ReviewError(f"could not start the plan's review: {err}") from err

    def record() -> None:
        with db.session(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO planner.plan_review AS r (goal_id, version, round, task_id, reviewer, state) "
                "VALUES (%s, %s, %s, %s, %s, 'running') ON CONFLICT (goal_id, version) DO UPDATE SET "
                "task_id = EXCLUDED.task_id, reviewer = EXCLUDED.reviewer, state = 'running', summary = '', "
                "findings = '[]', updated_at = now() WHERE r.state IN ('failed', 'canceled')",
                (goal["id"], plan["version"], round_no, task["id"], reviewer),
            )

    await asyncio.to_thread(record)
    events.emit(
        "plan_review_started",
        {
            "goal_id": goal["id"],
            "version": plan["version"],
            "round": round_no,
            "task_id": task["id"],
            "reviewer": reviewer,
        },
        actor=asked_by or "planner",
        tags={"goal_id": goal["id"]},
    )
    return task


async def _say(texts: list[str]) -> list[str]:
    """Each text through the writing pass, which ends with `said.checked`. A text the outbound pipeline stops
    comes back empty."""
    where = outbound.for_console()

    async def one(text: str) -> str:
        try:
            return str(await outbound.prepare(text, where)).strip()
        except outbound.Blocked:
            return ""

    return list(await asyncio.gather(*(one(t) for t in texts)))


async def _written(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The findings as the reviewer wrote them, each with what it says and the change it asks for run through
    the writing pass beside them (`shown_says`, `shown_change`). The planner's note and the next review read
    the reviewer's own text, and the console serves the checked one."""
    texts = await _say([t for f in findings for t in (f["says"], f["change"])])
    return [{**f, "shown_says": texts[2 * n], "shown_change": texts[2 * n + 1]} for n, f in enumerate(findings)]


def _served(finding: dict[str, Any]) -> dict[str, Any]:
    """A finding as the console shows it: the checked text where the pass stored one."""
    shown = {k: finding[f"shown_{k}"] for k in ("says", "change") if f"shown_{k}" in finding}
    return {**{k: v for k, v in finding.items() if not k.startswith("shown_")}, **shown}


async def collect(goal: dict, tasks: Any, events: Any, issues_of: Any) -> dict | None:
    """Reads an ended review's findings into the plan's record, and sends the planner back for those that
    block when this run of reviews has a round left. Returns the review collected, or None when none ended."""
    found = await asyncio.to_thread(rows, goal["id"])
    running = next((r for r in found if r["state"] == "running"), None)
    if running is None:
        return None
    try:
        task = await asyncio.to_thread(tasks.get, running["task_id"])
    except Exception as err:  # noqa: BLE001 - read again at the next pass
        log.warning(
            "goal %s: could not read its plan review's task %s: %s",
            goal["id"],
            running["task_id"],
            err,
            extra={"problem": "outside"},
        )
        return None
    if task["status"] not in planning.ENDED:
        return None

    review = await asyncio.to_thread(_submitted, events, task["id"])
    this_run = _since_operator(goal["id"], found)
    if review is None:
        # Its run ended with nothing recorded: said as it is, never as a clean review.
        state = "canceled" if task["status"] == "canceled" else "failed"
        await asyncio.to_thread(_set, goal["id"], running["version"], state=state)
        events.emit(
            "plan_review_finished",
            {
                "goal_id": goal["id"],
                "version": running["version"],
                "round": running["round"],
                "state": state,
                "findings": 0,
                "blocking": 0,
            },
            actor="planner",
            tags={"goal_id": goal["id"]},
        )
        return {**running, "state": state}
    findings = await _written(parse(review, running["round"]))
    # What the reviewer says of its earlier findings, on the rows that hold them.
    fixed = {str(p.get("id") or "").strip(): bool(p.get("fixed")) for p in review.get("previous") or []}
    for row in this_run:
        if row["version"] == running["version"] or not row["findings"]:
            continue
        changed = [
            {**f, "status": FIXED if fixed.get(f["id"]) else OPEN}
            if f["id"] in fixed and f["status"] in (OPEN, REVISED)
            else f
            for f in row["findings"]
        ]
        if changed != row["findings"]:
            await asyncio.to_thread(_set, goal["id"], row["version"], findings=changed)
    state = "done" if task["status"] == "closed" else "canceled" if task["status"] == "canceled" else "partial"
    summary = str(review.get("summary") or "").strip()
    # The summary is the reviewer's own words, shown with its findings: through the writing pass like them.
    [summary] = [str(s).strip() or summary for s in await outbound.plain([summary])] if summary else [summary]
    await asyncio.to_thread(_set, goal["id"], running["version"], state=state, findings=findings, summary=summary)
    blocking = [f for f in findings if f["severity"] == BLOCKING]
    events.emit(
        "plan_review_finished",
        {
            "goal_id": goal["id"],
            "version": running["version"],
            "round": running["round"],
            "state": state,
            "findings": len(findings),
            "blocking": len(blocking),
        },
        actor="planner",
        tags={"goal_id": goal["id"]},
    )
    collected = {**running, "state": state, "findings": findings, "summary": summary}
    if not blocking or state == "canceled" or running["round"] >= max_rounds():
        return collected

    def untouched() -> bool:
        with db.session(autocommit=True) as conn:
            latest = plans.latest(conn, goal["id"])
        return bool(latest and latest["version"] == running["version"]) and not goal.get("plan_task_id")

    if not await asyncio.to_thread(untouched):
        return collected
    # The obvious next step, taken without asking: the planner revises its own plan for what blocks.
    try:
        await planning.start(
            goal,
            tasks,
            events,
            "planner",
            note=revision_note(findings),
            issues=await issues_of(goal),
            external_ref=f"plan:{goal['id']}:{running['version']}:review{running['round']}",
            unasked=True,
        )
    except Exception as err:  # noqa: BLE001 - the findings stay open, and the operator can have them fixed
        # Most often planning_spend refused another unasked run on this goal; a task service failure is rarer.
        log.error(
            "goal %s: the planner could not be sent back for its plan's review: %s. The findings are on the "
            "plan's page, where Fix it sends it back",
            goal["id"],
            err,
            extra={"problem": "work"},
        )
        return collected
    await asyncio.to_thread(
        _set,
        goal["id"],
        running["version"],
        findings=[{**f, "status": REVISED} if f["severity"] == BLOCKING else f for f in findings],
    )
    return collected


def open_blocking(goal_id: str) -> list[dict]:
    """The findings that block and are still open, across this run of reviews."""
    review = current(goal_id)
    if not review or not review["counts"]["open"]:
        return []
    return [f for f in review["findings"] if f["status"] == OPEN and f["severity"] == BLOCKING]


def settle(goal_id: str, finding_ids: list[str], status: str) -> int:
    """Gives each named finding the status. Returns how many changed."""
    changed = 0
    for row in rows(goal_id):
        new = [
            {**f, "status": status} if f["id"] in finding_ids and f["status"] != status else f for f in row["findings"]
        ]
        if new != row["findings"]:
            changed += sum(1 for a, b in zip(new, row["findings"], strict=True) if a != b)
            _set(goal_id, row["version"], findings=new)
    return changed
