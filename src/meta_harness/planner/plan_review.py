"""Adversarial plan review: a second model tries to find what is wrong with a plan before it is approved.

One model writes a plan and misses its own mistakes: a step it never thought of, an order that cannot work, a
check that would pass with the work undone. Each pull request already gets a reviewer of another model than
its author's. A plan decides every pull request after it, and had none.

For a goal with `adversarial_review` on, once a plan is settled (no planning run in flight, and it can be
approved), a reviewer whose model family is not the planner's reads the goal, its specification, the code and
the plan, and records findings. Its instructions are the locked skill `adversarial-plan-review`, put in its
prompt: a pull request changes them, never a save. Every reviewer of another family is pinned, in list order,
so the run moves to the next when one cannot go on; the review records the first.

The run itself is the planner's one review run (review_run.py): a read-only planning task that records its
findings with `submit_review`, one row for each version, its rounds, and cancel. The plan is its subject (Plan):
this module says what only a plan has, which is its prompt, when a plan is due a review, and revising the plan
for the findings.

When a review has findings that block, the planner revises the plan for them, changing only what they name
(plans.merge), and the reviewer looks again, for Plan reviews Muxxy starts itself (on the Advanced settings)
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

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, prompts, said
from meta_harness.planner import plan_pass, planning, planning_spend, plans, review_run, specs
from meta_harness.planner.tracker import task_text
from meta_harness.tasks import kinds

log = logging.getLogger("meta_harness.planner")

SKILL = "adversarial-plan-review"
KINDS = ("missing_step", "order", "size", "repo", "check", "risk", "scope")
# The review run's words, under the names this module's callers use.
PLANNER = review_run.PLANNER
ReviewError = review_run.ReviewError
# How a plan review task's external ref starts: plan-review[-asked]:<goal id>:<version>.
REF = "plan-review"
# The line of a finding that says what would settle it.
_CHANGE = re.compile(r"\n?\s*Change:\s*", re.IGNORECASE)
# How long a saved version waits for its review to start. Past that the review reads as not started: a review
# that cannot start holds nothing without saying why.
DUE_SECONDS = 180


def tasks_of(conn: psycopg.Connection, goal_id: str) -> dict[int, str]:
    """The review task of each version of the goal's plan that has one, by version, with none of its findings. A
    version reviewed again has its newest review's. A review that could not start has no task (not_started)."""
    rows = conn.execute(
        "SELECT version, task_id FROM planner.plan_review WHERE goal_id = %s AND task_id IS NOT NULL", (goal_id,)
    ).fetchall()
    return dict(rows)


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
    return review_run.policy_reviewers()


def pick(planner_candidate: str, candidates: list[str]) -> list[str]:
    """Every reviewer whose model family is not the planner's, in list order; empty when there is none. The
    review task pins them all, so the run moves to the next when one cannot go on."""
    family = engine_of(planner_candidate)
    return [c for c in candidates if engine_of(c) and engine_of(c) != family]


def max_rounds() -> int:
    """How many reviews one plan gets unasked: Plan reviews Muxxy starts itself, on the Advanced settings, read
    now."""
    from meta_harness.config import advanced

    return int(advanced.value("plan_review_rounds"))


def _block(text: str) -> str:
    """A block of the prompt with the blank line that ends it, or nothing."""
    return f"{text}\n\n" if text else ""


def prompt(goal: dict, plan: dict, spec: dict | None, earlier: list[dict[str, Any]], skill: str | None = None) -> str:
    """What the reviewer is asked (config/prompts/review-plan.txt): its instructions, the goal, its specification,
    the plan in full with the planner's own summary and gaps, and on a later round its earlier findings. skill:
    the instructions' text, when the caller has read it (review_run.skill_text)."""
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
        skill=review_run.skill_text(PLAN) if skill is None else skill,
        **review_run.goal_fields(goal),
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

    lines = [said(f) for f in findings if f["severity"] == review_run.BLOCKING]
    advice = [said(f) for f in findings if f["severity"] == review_run.ADVICE]
    if advice:
        lines.append(prompts.render("revise-plan-advice", advice="\n".join(advice)).text)
    return prompts.render("revise-plan", findings="\n".join(lines)).text


def cancel(goal_id: str, tasks: Any, events: Any, who: str, reason: str) -> dict | None:
    """Ends the goal's running review, keeping the findings it recorded (review_run.cancel). Returns the review's
    row, or None when no review runs."""
    return review_run.cancel(PLAN, goal_id, tasks, events, who, reason)


def owed(goal: dict, plan: dict | None, found: list[dict], config: dict[str, Any] | None = None) -> bool:
    """Whether the planner starts a review of the plan's newest version by itself: its goal has reviews on,
    the version is settled and has no review yet, and this run of reviews has rounds left. `maybe_start` and
    `standing` both ask this, so the page never says a review is coming that the planner will not start.
    config: the planning configuration, when the caller has read it."""
    return bool(
        plan
        and goal.get("adversarial_review")
        and _settled(goal, plan)
        and review_run.row_of(found, plan["version"]) is None
        and len(found) < max_rounds()
    )


def standing(goal: dict, plan: dict | None, now: datetime | None = None) -> str:
    """Where the review of the plan's newest version stands (review_run.standing), and DUE while the review it is
    owed waits to start, for DUE_SECONDS after the version was saved; past that it reads UNFINISHED. The plan's
    decision, the planner's pass and YOLO read this one answer."""
    if not plan:
        return review_run.NONE
    found = review_run.this_run(PLAN, goal["id"])
    stands = review_run.standing(found, plan["version"])
    if stands != review_run.NONE or not owed(goal, plan, found):
        return stands
    try:
        saved = datetime.fromisoformat(str(plan.get("created_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return review_run.UNFINISHED
    waited = ((now or datetime.now(UTC)) - saved).total_seconds()
    return review_run.DUE if waited < DUE_SECONDS else review_run.UNFINISHED


def due(goal: dict, plan: dict | None, now: datetime | None = None) -> bool:
    """Whether the plan's newest version is about to be reviewed (standing). A review starts at the sweep after
    a version is saved, so for that moment the plan read as ready, asked its open question and offered Approve,
    and then took all of it back when the review began."""
    return standing(goal, plan, now) == review_run.DUE


def not_started(goal: dict, plan: dict, reason: str, events: Any) -> bool:
    """Records that the review the version is owed could not start, with why, as a review that failed
    (review_run.not_started). The plan's page then says the plan was not reviewed and offers the review again,
    and the planner stops trying at each pass. Returns False when the version already has a review."""
    return review_run.not_started(PLAN, goal, plan, reason, events)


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
        found = review_run.rows(PLAN, goal_id)
        latest = found[-1] if found else None
        running = bool(latest and latest["state"] == "running" and latest["version"] == plan.get("version"))
        stands = review_run.RUNNING if running else review_run.NONE
    # And while an approval is creating its tasks: Approve is not asked for a second time.
    with db.session(autocommit=True) as conn:
        approving = plans.approval(conn, goal_id)["approving"]
    return {
        **plan,
        "reviewing": stands in (review_run.RUNNING, review_run.DUE),
        "review_due": stands == review_run.DUE,
        "review_unfinished": stands == review_run.UNFINISHED,
        "approving": approving,
    }


def current(goal_id: str) -> dict | None:
    """The plan's review as its page shows it: who reviewed, how many rounds, whether one is running, and
    every finding of this run of reviews with its status, merged across rounds (review_run.current), said against
    the plan's newest version. None when there is none."""
    with db.session(autocommit=True) as conn:
        latest = plans.latest(conn, goal_id)
    return review_run.current(PLAN, goal_id, latest["version"] if latest else None)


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


class Plan:
    """The plan as a review run's subject (review_run.Subject): an item is a plan version as saved. `reviewers` and
    `owed` call this module's functions at call time, so code or a test that replaces one replaces it for the review
    run too."""

    noun = "plan"
    skill = SKILL
    table = "plan_review"
    # A plan's versions are numbered in the order they were made.
    order: tuple[str, ...] = ("version",)
    ref = REF
    kind = kinds.PLAN_REVIEW
    no_reviewer = said.NO_PLAN_REVIEWER
    restarts = planning_spend.PLAN_AGAIN

    def this_run(self, goal_id: str, found: list[dict]) -> list[dict]:
        """The reviews of the plan as the planner has made it since an operator last made a version: a version an
        operator made starts another run of reviews and revisions."""
        with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT coalesce(max(version), 0) AS v FROM planner.plan WHERE goal_id = %s AND source = 'edited' "
                "AND created_by <> 'planner'",
                (goal_id,),
            )
            edited = cur.fetchone()["v"]
        return [r for r in found if r["version"] >= edited]

    def may_review(self, goal: dict, item: dict, asked_by: str | None, row: dict | None) -> bool:
        """A goal with reviews on has a settled plan reviewed. A person may ask for a review of any version that
        can be approved and has nothing writing another, whatever the goal's setting. A version's finished review
        is its last: an operator's edit makes the version that is reviewed next."""
        if row is not None and row["state"] not in (*review_run.NOT_READ, "running"):
            return False
        if not goal.get("adversarial_review") and not asked_by:
            return False
        return _settled(goal, item) or bool(asked_by and not item.get("invalid") and not goal.get("plan_task_id"))

    def owed(self, goal: dict, item: dict, found: list[dict], config: dict[str, Any] | None) -> bool:
        return owed(goal, item, found, config)

    def reviewers(self, goal: dict, config: dict[str, Any]) -> list[str]:
        """Every reviewer whose model family is not the planner's, in list order (pick). The planner is the first
        model the goal's planning task is pinned to, which its owner may have picked (planning.planners)."""
        return pick(planning.planners(goal, config)[0], reviewers())

    def reads(self, goal: dict) -> Any:
        """The goal's specification, which the prompt shows."""
        return specs.of(goal["id"])

    def prompt(self, goal: dict, item: dict, read: Any, earlier: list[dict[str, Any]], skill: str) -> str:
        return prompt(goal, item, read, earlier, skill)

    def parse(self, review: dict[str, Any], round_no: int) -> list[dict[str, Any]]:
        """A review's findings as the plan keeps them, each with an id that stays its own: r<round>-<n>. The
        reviewer records with `submit_review`: `path` is the task a finding is about, and `body` is the kind in square
        brackets, what is wrong, and a line starting "Change:" with what would settle it."""
        return review_run.parse_findings(review, round_no, "r", KINDS, _CHANGE)

    def passages(self, goal_id: str, version: Any, findings: list[dict[str, Any]]) -> list[str]:
        """None: a finding is about whole planned tasks, which its evidence names."""
        return [""] * len(findings)

    def extra(self, item: dict, person: str) -> dict[str, Any]:
        # A plan's table keeps only what every review has.
        return {}

    # The plan's own log lines, in this file and with these words: System health knows each problem by them
    # (problems.signature).
    def log_runaway(self, goal_id: str, why: str) -> None:
        log.error("goal %s: no plan review was started: %s", goal_id, why, extra={"problem": "defect"})

    def log_unread_task(self, goal_id: str, task_id: str, err: Exception) -> None:
        log.warning(
            "goal %s: could not read its plan review's task %s: %s",
            goal_id,
            task_id,
            err,
            extra={"problem": "outside"},
        )


PLAN = review_run.register(Plan())


async def maybe_start(
    goal: dict, plan: dict | None, tasks: Any, events: Any, asked_by: str | None = None
) -> dict | None:
    """Starts a review of the goal's plan when it is due one (review_run.start). Returns the review's task, or None.

    A plan is due one when its goal has reviews on, it is settled, it has not been reviewed, and this run of
    reviews has rounds left (owed). asked_by: who asked for this review ("Review again"), so it is started for
    a version they edited too, whatever the rounds so far, and for a version whose review did not start,
    failed or was canceled. A person's asking is theirs to pay for. The planner's own asking, for a yolo
    goal, is held to what planning may spend without asking, as every run it starts is.

    Raises:
        ReviewError: No reviewer of another model family is configured, or the task could not be started.
    """
    return await review_run.start(PLAN, goal, plan, tasks, events, asked_by)


async def collect(goal: dict, tasks: Any, events: Any, issues_of: Any) -> dict | None:
    """Reads an ended review's findings into the plan's record (review_run.collect), and sends the planner back
    for those that block when this run of reviews has a round left. Returns the review collected, or None when
    none ended."""

    async def revise(collected: dict) -> None:
        await _revise(goal, collected, tasks, events, issues_of)

    return await review_run.collect(PLAN, goal, tasks, events, revise)


async def _revise(goal: dict, collected: dict, tasks: Any, events: Any, issues_of: Any) -> None:
    """The obvious next step, taken without asking: the planner revises its own plan for what blocks, while the
    reviewed version is still the newest and this run of reviews has a round left. What blocks may be an earlier
    round's finding this review raised again (review_run.once), so each is settled by its id, wherever it is held."""
    findings = [f for f in collected["findings"] if f["status"] == review_run.OPEN]
    blocking = review_run.blocking(findings)
    if not blocking or collected["state"] == "canceled" or collected["round"] >= max_rounds():
        return
    version = collected["version"]

    def untouched() -> bool:
        with db.session(autocommit=True) as conn:
            latest = plans.latest(conn, goal["id"])
        return bool(latest and latest["version"] == version) and not goal.get("plan_task_id")

    if not await asyncio.to_thread(untouched):
        return
    try:
        await planning.start(
            goal,
            tasks,
            events,
            "planner",
            note=revision_note(findings),
            issues=await issues_of(goal),
            external_ref=f"plan:{goal['id']}:{version}:review{collected['round']}",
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
        return
    await asyncio.to_thread(settle, goal["id"], [f["id"] for f in blocking], review_run.REVISED)


def open_blocking(goal_id: str) -> list[dict]:
    """The findings that block and are still open, across this run of reviews (review_run.open_blocking)."""
    return review_run.open_blocking(PLAN, goal_id)


def settle(goal_id: str, finding_ids: list[str], status: str) -> int:
    """Gives each named finding the status (review_run.settle). Returns how many changed."""
    return review_run.settle(PLAN, goal_id, finding_ids, status)
