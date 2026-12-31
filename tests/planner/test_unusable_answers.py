"""What each planner feature does with a finished answer it cannot use: its check goes with its model call (ai.ask), so
the model is asked again with what was wrong, and the feature fails only once the asks run out.

The model is a mock HTTP Gateway. What `ai.ask` does with a check is in tests/test_ai.py. Two features go on with the
last answer when the asks run out, so their checks are tested with them: an update in tests/planner/test_updates.py, and
the pick of a repo in tests/planner/test_repo_pick.py.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from meta_harness import ai, errors, prompts, remote, spend, work
from meta_harness.planner import (
    completing,
    drafting,
    enrich,
    first_changes,
    naming,
    narratives,
    overview,
    sizing,
    spec_draft,
    splits,
    updates,
)
from meta_harness.planner.tracker import Issue
from meta_harness.run_service import writing
from meta_harness.supervisor import diagnose

ISSUE = Issue(ref="github:o/r#1", repo="o/r", number=1, title="Save both", body="Save both.", labels=[], state="open")
GOAL_DRAFT = {"title": "Fix the bugs", "statement": "Close every bug.", "theme": "All bugs.", "modality": "fix"}
PROPOSAL = {"statement": "Close every bug.", "added": [], "questions": []}
SIZED = {"size": "small", "reasons": [], "missing": [], "split": []}
REPORT = {"headline": "All is well.", "moving": [], "not_moving": [], "needs_you": [], "spend": "", "finished": ""}
PART = {
    "title": "Save it",
    "what": "Save it once.",
    "outcome": "It is saved.",
    "paths": ["src"],
    "checks": ["make test"],
    "needs": [],
    "stands_alone": True,
}
CHANGE = {"made_by": "", **{name: PART[name] for name in splits.ISSUE_FIELDS}}
OTHERS = [{"ref": "github:o/r#2", "title": "Read it"}]
PROMPT = prompts.render("hello-v1")


async def _first_change(_: httpx.MockTransport | None = None) -> Any:
    events = SimpleNamespace(emit=lambda *args, **more: None)
    task = {"id": "t-1", "reason_kind": "needs_work", "reason_facts": {"round": 1, "change": "a reader"}}
    return await first_changes._answer({"id": "g-1"}, task, ISSUE, OTHERS, events)


# Each feature: its call, the error it fails with, an answer it cannot use, what the model is told of it, and one it can.
CALLERS: dict[str, tuple[Callable[[httpx.MockTransport], Awaitable[Any]], type[errors.MuxxyError], dict, str, dict]] = {
    "a goal's title": (
        lambda to: drafting.title_goal("Fix it.", to),
        drafting.DraftError,
        {"title": " . "},
        "It has no title.",
        {"title": "Fix it"},
    ),
    "a goal from issues": (
        lambda to: drafting.draft_goal("bug", [ISSUE], to),
        drafting.DraftError,
        {**GOAL_DRAFT, "modality": "rewrite"},
        "Its modality is 'rewrite', which is not one of fix, feature.",
        GOAL_DRAFT,
    ),
    "a goal from a specification": (
        lambda to: spec_draft.draft("prd.md", "Export CSV.", to),
        drafting.DraftError,
        {"title": "", "statement": " "},
        "It has no title and no statement.",
        {"title": "Export", "statement": "Users export CSV."},
    ),
    "a better statement": (
        lambda to: enrich.propose(enrich.Known(statement="Fix it."), to),
        enrich.EnrichError,
        {**PROPOSAL, "statement": ""},
        "It has no statement.",
        PROPOSAL,
    ),
    "a better statement's lists": (
        lambda to: enrich.propose(enrich.Known(statement="Fix it."), to),
        enrich.EnrichError,
        {**PROPOSAL, "added": "text", "questions": 5},
        "Each of these must be a list: added, questions.",
        PROPOSAL,
    ),
    "a part an issue lacks": (
        lambda to: completing.draft_fix(ISSUE, {"testable_outcome": ""}, [], [], to),
        completing.FixError,
        {"testable_outcome": " "},
        "The model left the testable outcome empty.",
        {"testable_outcome": "The board shows both."},
    ),
    "the paths an issue lacks": (
        lambda to: completing.draft_fix(ISSUE, {"paths": ""}, [], [], to, ["src/board.py"]),
        completing.FixError,
        {"paths": ["src/made_up.py"]},
        "The repo has none of the paths the model named.",
        {"paths": ["src/board.py"]},
    ),
    "an issue's size": (
        lambda to: sizing.size_issue(ISSUE, to),
        sizing.SizingError,
        {**SIZED, "size": "huge"},
        "Its size is 'huge', which is not one of small, medium, large.",
        SIZED,
    ),
    "a split with no part": (
        lambda to: splits.draft(ISSUE, [], to, "Split from a draft."),
        splits.SplitError,
        {"parts": [{**PART, "title": " "}]},
        "It has no part with a title.",
        {"parts": [PART]},
    ),
    "a split with too many parts": (
        lambda to: splits.draft(ISSUE, [], to, "Split from a draft."),
        splits.SplitError,
        {"parts": [PART] * 4},
        "It has 4 parts, and one issue can become at most 3.",
        {"parts": [PART] * 3},
    ),
    "an issue it was not shown": (
        _first_change,
        splits.SplitError,
        {**CHANGE, "made_by": "github:o/r#9"},
        "It says github:o/r#9 makes the change. That is not one of the open issues it was given.",
        {**CHANGE, "made_by": "github:o/r#2"},
    ),
    "half a first change": (
        _first_change,
        splits.SplitError,
        {**CHANGE, "what": ""},
        "It has a title and no description of what to change. An issue needs both.",
        CHANGE,
    ),
    "a task's name": (
        lambda to: naming.write([{"id": "t-1", "title": "Help text is too dim"}], [], to),
        naming.NamingError,
        {"names": [{"id": "t-1", "name": "Make the help text a good deal less dim for"}]},
        "No name in it fits.",
        {"names": [{"id": "t-1", "name": "Hint text contrast"}]},
    ),
    "another task's name": (
        lambda to: naming.write([{"id": "t-1", "title": "Help text is too dim"}], [], to),
        naming.NamingError,
        {"names": [{"id": "t-9", "name": "Hint text contrast"}]},
        "It names none of the tasks it was given, by their ids.",
        {"names": [{"id": "t-1", "name": "Hint text contrast"}]},
    ),
    "the Overview's report": (
        lambda to: overview.write_report({"goals": []}, None, to),
        overview.OverviewError,
        {**REPORT, "headline": ""},
        "It has no headline.",
        REPORT,
    ),
    "a narrative": (
        lambda to: narratives.write(PROMPT, PROMPT, PROMPT, to),
        overview.OverviewError,
        {"narrative": " "},
        "It has no narrative.",
        {"narrative": "The goal is on course."},
    ),
    "whose failure it was": (
        lambda to: diagnose.diagnose("connection reset", to),
        diagnose.DiagnoseError,
        {"kind": "both", "why": "It broke."},
        f"Its kind is 'both', which is not one of {diagnose.TRANSIENT}, {diagnose.PERMANENT}.",
        {"kind": diagnose.TRANSIENT, "why": "It broke."},
    ),
}


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[list[dict], httpx.MockTransport]]:
    """Starts a gateway that gives these answers one after another, with the writing pass off. Returns what each
    request asks, as they come, and the transport that reaches it. A call that takes no transport reaches it too."""
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    monkeypatch.setattr(writing, "enabled", lambda: False)
    monkeypatch.setattr(updates, "settings", lambda: {"model": "claude:test-model"})
    monkeypatch.setattr(splits.split_rule, "max_parts", lambda: 3)
    # What the day had spent before the one ledger is read from a table (narratives._before).
    monkeypatch.setitem(spend._limits, "narratives", replace(spend._limits["narratives"], before=None))

    def start(*answers: dict) -> tuple[list[dict], httpx.MockTransport]:
        left, asked = iter(answers), []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(json.loads(request.content))
            done = {"data": next(left), "finish_reason": "complete", "usd_total": "0.01"}
            return httpx.Response(200, json=done)

        reached = httpx.MockTransport(answer)
        monkeypatch.setattr(remote, "_Upgrades", lambda proxy=None: reached)
        return asked, reached

    return start


@pytest.mark.parametrize(("call", "fails", "bad", "wrong", "good"), CALLERS.values(), ids=CALLERS)
async def test_an_answer_a_feature_cannot_use_is_asked_for_again_and_fails_only_when_the_asks_run_out(
    gateway: Callable[..., tuple[list[dict], httpx.MockTransport]],
    call: Callable[[httpx.MockTransport], Awaitable[Any]],
    fails: type[errors.MuxxyError],
    bad: dict,
    wrong: str,
    good: dict,
) -> None:
    with work.Work.for_deployment("a test").run():
        asked, to = gateway(bad, good)
        assert await call(to)
        assert len(asked) == 2 and wrong not in asked[0]["prompt"] and f"- {wrong}" in asked[1]["prompt"]

        asked, to = gateway(*[bad] * ai.ASKS)
        with pytest.raises(fails) as raised:
            await call(to)
    assert len(asked) == ai.ASKS and wrong.rstrip(".") in str(raised.value)
    assert errors.meaning(raised.value).kind == errors.FAULT, "Muxxy's own request is at fault, and no system is down"


async def test_a_change_no_code_makes_is_an_answer(
    gateway: Callable[..., tuple[list[dict], httpx.MockTransport]],
) -> None:
    """The prompt tells the model to leave every field empty for one, so it is not asked again."""
    asked, _ = gateway({**dict.fromkeys(CHANGE, ""), "paths": [], "checks": []})
    with work.Work.for_deployment("a test").run(), pytest.raises(first_changes.NotAnIssue):
        await _first_change()
    assert len(asked) == 1


async def test_a_task_left_without_a_name_does_not_cost_the_others_theirs(
    gateway: Callable[..., tuple[list[dict], httpx.MockTransport]],
) -> None:
    """The next pass asks about it alone, beside the names now taken, which is another request."""
    batch = [{"id": "t-1", "title": "Help text is too dim"}, {"id": "t-2", "title": "Save both"}]
    asked, to = gateway({"names": [{"id": "t-1", "name": "Hint text contrast"}, {"id": "t-2", "name": ""}]})
    with work.Work.for_deployment("a test").run():
        names, _, _ = await naming.write(batch, [], to)
    assert names["t-1"] == "Hint text contrast" and len(asked) == 1
