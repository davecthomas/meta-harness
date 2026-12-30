"""What a person reads from the planner: plain words, in the planner's voice, with no step offered that Muxxy
takes itself.

The owner read "jira:VL-14696: is replaced by withown-skipped-callers, which is no draft of the plan" on the
Plan page, the decision bar and Needs you: a reason written for the planning model, with its draft ids. No test
here touches a database or calls a model.
"""

import contextlib
import json
import re
from dataclasses import replace

import httpx

from meta_harness import prompts, spend
from meta_harness import said as plain_words
from meta_harness.supervisor import failures
from meta_harness.planner import (
    actions,
    narratives,
    needs,
    next_steps,
    overview,
    planning,
    plans,
    updates,
    yolo,
)

REPOS = ["o/r"]
CHECKS = "Do it.\n\n## Acceptance checks\n\n- it works"
ISSUES = [
    {"ref": "jira:VL-14696", "repo": "o/r", "title": "Skip the callers"},
    {"ref": "jira:VL-2", "repo": "o/r", "title": "Second"},
    {"ref": "mh:i-0123456789ab", "repo": "o/r", "title": "Kept in Muxxy"},
]


def _draft(draft_id: str, title: str = "", body: str = CHECKS, repo: str = "o/r", depends_on=()) -> dict:
    return plans.clean(
        {
            "draft_id": draft_id,
            "title": title or f"Build {draft_id.replace('-', ' ').replace('_', ' ')}",
            "body": body,
            "repo": repo,
            "depends_on": list(depends_on),
        }
    )


def _item(ref: str, decision: str = "keep", depends_on=(), replaced_by=()) -> dict:
    return plans.clean_item(
        {"ref": ref, "decision": decision, "depends_on": list(depends_on), "replaced_by": list(replaced_by)}
    )


# One plan for each reason `problems` can give, with the draft ids a person must never read.
CASES: list[tuple[str, list[dict], list[dict], list[dict]]] = [
    ("no drafts", [], [], []),
    ("runs nothing", [], [_item("jira:VL-14696", "leave_out")], ISSUES[:1]),
    ("duplicate id", [_draft("dup-id"), _draft("dup-id", "Another")], [], []),
    ("bad id", [_draft("Bad_ID!")], [], []),
    ("no title", [plans.clean({"draft_id": "untitled-x", "body": CHECKS, "repo": "o/r"})], [], []),
    ("no checks", [_draft("nochecks-1", body="Just do it.")], [], []),
    ("wrong repo", [_draft("other-repo", repo="x/y")], [], []),
    ("no repo", [_draft("no-repo-x", repo="")], [], []),
    ("self", [_draft("selfish-1", depends_on=["selfish-1"])], [], []),
    ("unknown dep", [_draft("waits-x", depends_on=["ghost-draft"])], [], []),
    (
        "waits on left out",
        [_draft("waits-y", depends_on=["jira:VL-14696"])],
        [_item("jira:VL-14696", "leave_out")],
        ISSUES[:1],
    ),
    (
        "waits on split",
        [_draft("part-one"), _draft("waits-z", depends_on=["jira:VL-14696"])],
        [_item("jira:VL-14696", "split", replaced_by=["part-one"])],
        ISSUES[:1],
    ),
    ("not the goal's", [_draft("fine-one")], [_item("jira:VL-99")], ISSUES[:1]),
    ("two decisions", [_draft("fine-two")], [_item("jira:VL-14696"), _item("jira:VL-14696")], ISSUES[:1]),
    ("odd decision", [_draft("fine-three")], [_item("jira:VL-14696", "maybe")], ISSUES[:1]),
    ("split, no parts", [_draft("fine-four")], [_item("jira:VL-14696", "split")], ISSUES[:1]),
    (
        "split into drafts never written",
        [_draft("fine-five")],
        [_item("jira:VL-14696", "split", replaced_by=["withown-skipped-callers", "withown-other"])],
        ISSUES[:1],
    ),
    ("issue waits on itself", [_draft("fine-six")], [_item("jira:VL-14696", depends_on=["jira:VL-14696"])], ISSUES[:1]),
    (
        "issue waits on unknown",
        [_draft("fine-seven")],
        [_item("jira:VL-14696", depends_on=["nowhere-draft"])],
        ISSUES[:1],
    ),
    (
        "cycle",
        [_draft("cyc-a", depends_on=["cyc-b"]), _draft("cyc-b", depends_on=["mh:i-0123456789ab"])],
        [_item("mh:i-0123456789ab", depends_on=["cyc-a"])],
        ISSUES[2:],
    ),
]

# What only the planning model is told: its form, its ids and its quoting.
NEVER = re.compile(
    r"'## |'[\w/:#.!-]+'|->|\(no id\)|\(no ref\)|owner/repo#number|\bjira:|\bmh:|draft id|i-0123456789ab"
)


def test_every_reason_a_plan_cannot_be_approved_has_a_plain_form_with_no_draft_id():
    """Each case gives at least one reason; each reason has a person's form naming tasks by title, issues by
    key, and no draft id, '## heading', quoted value or arrow."""
    seen: set[str] = set()
    for name, drafts, items, issues in CASES:
        found = plans.problems(drafts, REPOS, items, issues)
        assert found, name
        assert [p.model for p in found] == plans.validate(drafts, REPOS, items, issues), name
        ids = {d["draft_id"] for d in drafts} | {dep for d in drafts for dep in d["depends_on"]}
        ids |= {r for i in items for r in i["replaced_by"] + i["depends_on"]}
        for _, model, plain in found:
            seen.add(model.split(":")[1] if ":" in model else model)
            assert plain[0].isupper() or plain[0] == '"', (name, plain)
            assert plain.endswith("."), (name, plain)
            assert not NEVER.search(plain), (name, plain)
            for draft_id in ids:
                if not draft_id.startswith(("jira:", "mh:")):
                    assert draft_id not in plain, (name, draft_id, plain)
    assert len(CASES) >= 19


def test_a_split_into_tasks_never_written_is_said_once_by_the_issues_key():
    _, drafts, items, issues = next(case for case in CASES if case[0] == "split into drafts never written")
    plan = {"invalid": plans.validate(drafts, REPOS, items, issues), "drafts": drafts, "items": items, "issues": issues}

    assert len(plan["invalid"]) == 2, "the model is told of each draft it did not write"
    assert plans.said(plan, REPOS) == ["The plan splits VL-14696 into tasks it doesn't have. Plan again to fix it."]


def test_a_cycle_names_its_tasks_by_title_and_a_muxxy_task_by_its_title():
    _, drafts, items, issues = CASES[-1]
    [(_, _, plain)] = plans.problems(drafts, REPOS, items, issues)
    assert (
        plain
        == '"Build cyc a", "Build cyc b" and "Kept in Muxxy" wait on each other in a loop, so none of them can start.'
    )


def test_reasons_saved_from_elsewhere_are_said_plainly_too():
    drafts = [_draft("big-one", "Rework the importer")]
    reasons = [
        "planning stopped at its turns limit with 3 tasks drafted, so the plan is not finished. Plan again",
        "the planning task ended failed: harness:pi-review/claude:claude-opus-5-5 at /repos/o/r/pulls/3 {}",
        "the task big-one is too large for one pull request: four areas and lacks a Paths: line. Split it "
        "into smaller tasks, or ask for a new plan",
        "something an older planner wrote: abc1234def",
    ]
    # Each is said from the kind and facts saved beside it, never from its words.
    facts = [
        {"kind": "stopped", "limit": "turns", "tasks": 3},
        {"kind": "ended", "status": "failed"},
        {"kind": "sized", "draft_id": "big-one", "large": True, "missing": ["paths"]},
    ]
    plan = {"drafts": drafts, "invalid": reasons, "invalid_facts": dict(zip(reasons, facts))}

    said = plans.said(plan, REPOS)

    assert said == [
        "Planning hit its turns limit after writing 3 tasks, so the plan isn't finished.",
        "The planning run failed before it finished the plan.",
        '"Rework the importer" is too big for one pull request and doesn\'t name the files it changes.',
        plans.UNKNOWN,
    ]
    assert plans.said({**plan, "invalid": []}, REPOS) == []
    # A plan saved before reasons had facts still says the limit its run stopped at, from its own record of it.
    older = {"drafts": drafts, "invalid": reasons[:1], "stopped_at": "turns"}
    assert plans.said(older, REPOS) == [
        "Planning hit its turns limit after writing 1 task, so the plan isn't finished."
    ]


def test_the_decision_bar_and_needs_you_read_the_plain_reasons():
    goal = {"id": "g-1", "status": "planning", "plan_task_id": None, "repos": REPOS}
    _, drafts, items, issues = next(case for case in CASES if case[0] == "split into drafts never written")
    plan = {
        "version": 2,
        "drafts": drafts,
        "items": items,
        "issues": issues,
        "invalid": plans.validate(drafts, REPOS, items, issues),
    }

    decision = actions.plan_decision(goal, plan)
    [need] = actions.for_goal(goal, [], [], plan)

    plain = "The plan splits VL-14696 into tasks it doesn't have. Plan again to fix it."
    assert decision["says"] == f"This plan can't be approved yet. {plain}"
    assert need["action"] == "fix_plan"
    assert need["what"] == f"The plan can't be approved yet. {plain} Plan again to fix it."
    for text in (decision["says"], need["what"]):
        assert "withown" not in text and "jira:" not in text


def test_a_running_review_is_said_with_no_model_id():
    plan = {"version": 2, "drafts": [{}]}
    review = {"state": "running", "version": 2, "model": "claude-opus-5-5"}

    found = actions.plan_decision({"id": "g-1", "status": "planning"}, plan, review=review)

    assert found["says"] == "A second model is checking the plan for problems."


RAW = re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b|/repos/|[{}]|mergeable_state|harness:")


def test_a_tasks_sentence_is_written_from_its_facts_not_its_recorded_reason():
    """status_reason holds API paths, commit ids, JSON and model ids; a person reads none of them."""
    raw = (
        'merge refused: GET /repos/o/r/pulls/12 {"mergeable_state": "dirty"} at 3f9a2c1d8e7b on '
        "harness:pi-review/claude:claude-opus-5-5"
    )
    links = [
        {"ref": "jira:VL-1", "state": "open", "task_id": "t-1", "title": "Export"},
        {"ref": "jira:VL-2", "state": "open", "task_id": None, "title": "Search", "held_reason": f"oops {raw}"},
        {"ref": "jira:VL-3", "state": "open", "task_id": "t-3", "title": "Import"},
        {"ref": "jira:VL-4", "state": "open", "task_id": "t-4", "title": "Billing"},
    ]
    tasks = [
        {"id": "t-1", "status": "failed", "pr_url": "https://github.com/o/r/pull/12", "status_reason": raw},
        {"id": "t-3", "status": "running", "waiting_on": "budget", "status_reason": raw},
        {"id": "t-4", "status": "running", "standing": {"owner": "operator", "reason": raw, "ask": raw}},
    ]
    goal = {"id": "g-1", "status": "active", "auto_merge": False}

    said = [n["what"] for n in actions.for_goal(goal, links, tasks, most=10)]

    # A failed task is said as its card says it (said.failure): a record no rule reads names its line, cleaned.
    assert "Export failed after opening PR #12. Muxxy recorded: merge refused. Retry runs it again." in said
    assert "Import reached its spend limit." in said
    assert "Billing: merge refused. Merge refused." in said
    assert "Search has not started: it waits for you to decide." in said
    for text in said:
        assert not RAW.search(text), text


def test_a_held_issue_is_said_in_the_sentence_its_card_shows():
    """The needs list says a hold in its card's words (said.HELD, by the kind the hold recorded), not its own."""

    def said_for(reason: str) -> tuple[str, str]:
        link = {"ref": "jira:VL-5", "state": "open", "task_id": None, "title": "Search", "held_reason": reason}
        [need] = actions.for_goal({"id": "g-1", "status": "active"}, [link], [])
        return need["what"], plain_words.held_text(failures.hold_of(link), None, reason)

    for reason in (
        "it changes .github/workflows/ci.yml, and Muxxy may not change a workflow file: ...",
        "opened by mallory, who has no write access to o/r: read the issue",
        "it is the same work as VL-3, which this goal already has",
    ):
        what, card = said_for(reason)
        assert card and what == f"Search has not started. {card}", reason


class _Tasks:
    def list(self, *args: object) -> list[dict]:
        return []


def _goal_world(monkeypatch, acting: str) -> dict:
    """A planning goal whose plan is ready to approve, read with no database; Muxxy takes `acting` itself."""
    goal = {"id": "g-1", "status": "planning", "plan_task_id": None, "autonomy": "yolo", "budget_state": "ok"}
    plan = {"version": 1, "drafts": [_draft("one")], "invalid": []}
    from meta_harness.planner import base_fix, plan_review, store, suggestions

    monkeypatch.setattr(needs.db, "session", lambda *_a, **_k: contextlib.nullcontext(None))
    monkeypatch.setattr(store, "links", lambda conn, goal_id: [])
    monkeypatch.setattr(store, "removed_links", lambda conn, goal_id: [])
    monkeypatch.setattr(store, "get", lambda conn, goal_id: goal)
    monkeypatch.setattr(plans, "latest", lambda conn, goal_id: plan)
    monkeypatch.setattr(suggestions, "current", lambda goal_id: None)
    monkeypatch.setattr(plan_review, "marked", lambda goal_id, found, goal: found)
    monkeypatch.setattr(base_fix, "needs_asking", lambda goal: [])
    monkeypatch.setattr(yolo, "acting", lambda goal: acting)
    return goal


def test_at_yolo_the_overview_offers_no_button_for_a_step_muxxy_takes(monkeypatch):
    goal = _goal_world(monkeypatch, "approve_plan")
    report = {"needs_you": [{"goal_id": goal["id"], "what": "Approve its plan.", "why": "x"}]}

    assert overview.Overview(None, _Tasks()).actions(report) == {goal["id"]: []}
    monkeypatch.setattr(yolo, "acting", lambda goal: "")
    [asked] = overview.Overview(None, _Tasks()).actions(report)[goal["id"]]
    assert asked["action"] == "approve_plan", "the owner is asked when Muxxy is not taking the step"


async def test_at_yolo_an_update_keeps_no_need_for_a_step_muxxy_takes(monkeypatch):
    goal = _goal_world(monkeypatch, "approve_plan")
    plan = plans.latest(None, goal["id"])
    saved: list[updates.Written] = []
    monkeypatch.setattr(updates, "settings", lambda: {"enabled": True, "max_per_goal": 60, "min_seconds": 0})

    async def now(*_):
        return goal, [], plan, None, [], None, {"goal": {"open_issues": 0}, "issues": []}, "digest"

    async def checked(written, found):
        return None

    def save(goal_id, state, written, version=None):
        saved.append(written)
        return {"number": 1}

    async def writer(found, before):
        need = {"what": "Approve the plan.", "ref": "", "action": "approve_plan"}
        return updates.Written(headline="The plan is ready.", body="It has one task.", needs_you=[need])

    class Events:
        def emit(self, *args, **kwargs) -> None:
            return None

    monkeypatch.setattr(updates, "_now", now)
    monkeypatch.setattr(updates, "_checked", checked)
    monkeypatch.setattr(updates, "_save", save)

    await updates.write(goal, _Tasks(), Events(), writer, asked=True)
    assert saved[-1].needs_you == [], "Muxxy approves it itself: nobody is asked"

    monkeypatch.setattr(yolo, "acting", lambda goal: "")
    await updates.write(goal, _Tasks(), Events(), writer, asked=True)
    assert [n["action"] for n in saved[-1].needs_you] == ["approve_plan"]


def test_an_updates_facts_say_the_plan_plainly_with_no_model_id():
    goal = {"id": "g-1", "status": "planning", "planned": True, "repos": REPOS, "plan_task_id": None}
    _, drafts, items, issues = next(case for case in CASES if case[0] == "split into drafts never written")
    plan = {"version": 1, "drafts": drafts, "items": items, "issues": issues}
    plan["invalid"] = plans.validate(drafts, REPOS, items, issues)
    review = {"state": "done", "model": "claude-opus-5-5", "counts": {"found": 1, "open": 0}}

    found = updates.facts(goal, [], [], plan, review=review, acting="replan")

    assert found["plan"]["cannot_be_approved_because"] == [
        "The plan splits VL-14696 into tasks it doesn't have. Plan again to fix it."
    ]
    assert "model" not in found["plan"]["review"]
    assert found["plan"]["muxxy_is_taking"] == "Muxxy is planning again."


def _voice(monkeypatch, tone: str, detail: str) -> None:
    shipped = planning.settings()
    monkeypatch.setattr(planning, "settings", lambda: {**shipped, "voice": {"tone": tone, "detail": detail}})


def test_the_overview_report_and_answers_are_in_the_whole_voice(monkeypatch):
    low = overview.voiced("report").text
    assert "friendly and casual" in low and "Do not name files" in low and "under ten words" in low
    assert "one or two short sentences" in overview.voiced("answer").text

    _voice(monkeypatch, "formal", "high")
    report = overview.voiced("report").text
    assert "formal and precise" in report and "under fifteen words" in report
    assert "up to five sentences" in overview.voiced("answer").text


async def test_the_overview_sends_its_voice_to_the_model(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    sent = []

    def gateway(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        data = {"answer": "It's moving.", "in_record": True, "suggests": []}
        return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_cost": "0"})

    await overview.answer_question({}, "How is it going?", httpx.MockTransport(gateway))

    assert (
        "friendly and casual" in sent[0]["system_prompt"] and "one or two short sentences" in sent[0]["system_prompt"]
    )


async def test_narratives_and_next_steps_are_in_the_planners_voice(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    sent = []

    def gateway(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        data = {"steps": [], "narrative": "Exports are half done."}
        return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_cost": "0"})

    async def as_written(text, where):
        return text

    monkeypatch.setattr(narratives.outbound, "prepare", as_written)
    # What the day had spent before the one ledger is read from a table (narratives._before).
    monkeypatch.setitem(spend._limits, "narratives", replace(spend._limits["narratives"], before=None))
    system = prompts.render("narrative-goal", voice=narratives.voiced())
    facts = prompts.render("goal-facts", facts="{}")
    await narratives.write(system, facts, "The reader: A product manager.", httpx.MockTransport(gateway))
    told = sent.pop()["system_prompt"]
    assert "friendly and casual" in told and "Do not name files" in told
    assert told.rstrip().endswith("A product manager."), "the reader still comes last"

    await next_steps.write(
        next_steps.system("build", "build"), prompts.render("goal-facts", facts="{}"), httpx.MockTransport(gateway)
    )
    assert "friendly and casual" in sent[0]["system_prompt"]


async def test_a_narrative_that_could_not_be_written_says_so_without_the_error(monkeypatch):
    async def broken(system, prompt, reader):
        raise RuntimeError("the HTTP Gateway answered 502: {'detail': 'claude:claude-opus-5-5 overloaded'}")

    class Events:
        def emit(self, *args, **kwargs) -> None:
            return None

    made = narratives.Narratives(None, Events(), broken)
    await made._write(("g-1", "product"), "d", "s", "p", "r")
    steps = next_steps.NextSteps(None, Events(), broken)
    await steps._write("g-1", "d", "p", [], "s")

    for why in (made._failed.why(("g-1", "product"), "d"), steps._failed.why("g-1", "d")):
        assert why and "502" not in why and "claude" not in why and "{" not in why
        assert why.endswith("Open this again in a minute")
