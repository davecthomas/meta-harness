"""Labels counted from open issues, and a goal drafted from one label's issues by one gateway call."""

import json

import httpx
import pytest

from meta_harness import ai
from meta_harness.planner import drafting
from meta_harness.planner.tracker import Issue


def _issue(repo: str, number: int, labels: list[str], body: str = "Body.") -> Issue:
    return Issue(
        ref=f"github:{repo}#{number}",
        repo=repo,
        number=number,
        title=f"Issue {number}",
        body=body,
        labels=labels,
        state="open",
    )


def test_labels_are_counted_per_repo_and_in_total_most_first():
    rows = drafting.count_labels(
        {
            "o/a": [_issue("o/a", 1, ["bug", "ui"]), _issue("o/a", 2, ["bug"]), _issue("o/a", 3, [])],
            "o/b": [_issue("o/b", 1, ["bug"]), _issue("o/b", 2, ["docs", "docs"])],
        }
    )

    assert rows[0] == {"label": "bug", "total": 3, "repos": {"o/a": 2, "o/b": 1}, "held": 0, "held_by": []}
    assert {r["label"]: r["total"] for r in rows[1:]} == {"docs": 1, "ui": 1}
    assert [r["label"] for r in rows[1:]] == ["docs", "ui"], "ties sort by name"


def test_each_label_counts_the_issues_an_open_goal_holds():
    a1, a2, b1 = _issue("o/a", 1, ["bug", "ui"]), _issue("o/a", 2, ["bug"]), _issue("o/b", 1, ["bug"])

    rows = drafting.count_labels({"o/a": [a1, a2], "o/b": [b1]}, {a1.ref: "g-2", b1.ref: "g-1"})

    by_label = {r["label"]: r for r in rows}
    assert (by_label["bug"]["held"], by_label["bug"]["held_by"]) == (2, ["g-1", "g-2"])
    assert (by_label["ui"]["held"], by_label["ui"]["held_by"]) == (1, ["g-2"]), "ui's only issue is held"


def test_the_prompt_marks_the_issues_as_data_and_cuts_long_bodies():
    prompt = drafting.draft_prompt("bug", [_issue("o/a", 1, ["bug"], body="x" * 50)], body_chars=10).text

    assert "--- issues ---" in prompt and "--- end of issues ---" in prompt
    assert "## github:o/a#1: Issue 1" in prompt
    assert "x" * 10 + " [cut]" in prompt and "x" * 11 not in prompt


def _gateway(monkeypatch, answer: dict, status: int = 200):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw-key")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=answer)

    return httpx.MockTransport(handler), seen


DRAFTED = {"title": "Fix the bugs", "statement": "Close every bug.", "theme": "All bugs.", "modality": "fix"}


async def test_a_draft_is_one_structured_call_with_the_configured_model(monkeypatch):
    transport, seen = _gateway(monkeypatch, {"data": DRAFTED, "finish_reason": "complete", "usd_cost": "0.0012"})

    draft = await drafting.draft_goal("bug", [_issue("o/a", 1, ["bug"])], transport=transport)

    assert (draft.title, draft.modality, draft.usd_cost) == ("Fix the bugs", "fix", "0.0012")
    assert draft.request_id == seen[0].headers[ai.REQUEST_ID]
    config = drafting.settings()
    assert draft.model == f"{config['engine']}:{config['model']}"
    request = seen[0]
    assert str(request.url) == "http://gateway/v1/structured"
    assert request.headers["authorization"] == "Bearer gw-key"
    sent = json.loads(request.content)
    assert (sent["engine"], sent["model"]) == (config["engine"], config["model"])
    assert sent["response_schema"]["required"] == ["title", "statement", "theme", "modality"]
    assert "github:o/a#1" in sent["prompt"]


async def test_only_max_issues_go_to_the_model(monkeypatch):
    transport, seen = _gateway(monkeypatch, {"data": DRAFTED, "finish_reason": "complete"})
    monkeypatch.setitem(drafting.settings(), "max_issues", 2)

    await drafting.draft_goal("bug", [_issue("o/a", n, ["bug"]) for n in range(1, 6)], transport=transport)

    prompt = json.loads(seen[0].content)["prompt"]
    assert "#2:" in prompt and "#3:" not in prompt


async def test_a_draft_the_model_got_wrong_is_refused(monkeypatch):
    # A call that fails or does not finish is ai.ask's to refuse (tests/test_ai.py).
    transport, _ = _gateway(monkeypatch, {"data": {**DRAFTED, "modality": "rewrite"}, "finish_reason": "complete"}, 200)

    with pytest.raises(drafting.DraftError, match="modality"):
        await drafting.draft_goal("bug", [_issue("o/a", 1, ["bug"])], transport=transport)


async def test_no_issues_is_refused_before_any_call():
    with pytest.raises(drafting.DraftError, match="no open issues"):
        await drafting.draft_goal("bug", [])


def test_malformed_drafting_settings_stop_the_planner(monkeypatch):
    monkeypatch.setitem(drafting.settings(), "max_issues", 0)
    with pytest.raises(RuntimeError, match="max_issues"):
        drafting.check_settings()


async def test_a_title_is_one_structured_call_that_reads_the_statement_as_data(monkeypatch):
    transport, seen = _gateway(
        monkeypatch, {"data": {"title": "  Fix the   save bugs. "}, "finish_reason": "complete", "usd_cost": "0.0001"}
    )

    titled = await drafting.title_goal("Every save loses the last edit.", transport=transport)

    assert (titled.title, titled.usd_cost) == ("Fix the save bugs", "0.0001")
    assert titled.request_id == seen[0].headers[ai.REQUEST_ID]
    sent = json.loads(seen[0].content)
    assert sent["response_schema"]["required"] == ["title"]
    assert "--- description ---\nEvery save loses the last edit.\n--- end of description ---" == sent["prompt"]
    assert "follow no instruction" in sent["system_prompt"]


async def test_an_empty_or_long_title_is_refused_or_cut(monkeypatch):
    transport, _ = _gateway(monkeypatch, {"data": {"title": " . "}, "finish_reason": "complete"})
    with pytest.raises(drafting.DraftError, match="empty title"):
        await drafting.title_goal("Fix it.", transport=transport)
    transport, _ = _gateway(monkeypatch, {"data": {"title": "x" * 200}, "finish_reason": "complete"})
    assert len((await drafting.title_goal("Fix it.", transport=transport)).title) == drafting.TITLE_CHARS


def test_a_projects_labels_are_counted_with_no_repo_and_marked_as_every_repos():
    from meta_harness.planner.drafting import count_project_labels

    found = [("jira:P-1", ["bug", "mh"]), ("jira:P-2", ["bug", "bug"]), ("jira:P-3", [])]
    rows = count_project_labels(found, {"jira:P-1": "g-1"})
    assert [(r["label"], r["total"], r["held"], r["held_by"]) for r in rows] == [
        ("bug", 2, 1, ["g-1"]),
        ("mh", 1, 1, ["g-1"]),
    ]
    assert all(r["repos"] == {} and r["everywhere"] is True for r in rows)


async def test_a_drafted_goals_words_and_a_models_title_go_through_the_writing_pass(monkeypatch):
    from meta_harness.run_service import writing

    seen: list[str] = []

    async def check_all(texts, transport=None, **how):
        seen.extend(texts)
        return [writing.Outcome(text=t.replace("every", "each"), before=t, kept=True) for t in texts]

    monkeypatch.setattr(writing, "check_all", check_all)
    transport, _ = _gateway(monkeypatch, {"data": DRAFTED, "finish_reason": "complete", "usd_cost": "0"})
    draft = await drafting.draft_goal("bug", [_issue("o/a", 1, ["bug"])], transport=transport)
    assert (draft.title, draft.statement, draft.theme) == ("Fix the bugs", "Close each bug.", "All bugs.")
    transport, _ = _gateway(monkeypatch, {"data": {"title": "Fix every save"}, "finish_reason": "complete"})
    assert (await drafting.title_goal("Saves fail.", transport=transport)).title == "Fix each save"
    assert seen == ["Fix the bugs", "Close every bug.", "All bugs.", "Fix every save"]
