"""The writing pass never takes meaning out of what an engineer reads.

The pass once ended every text with the rule for Muxxy's own pages (`said.checked`), which leaves out each sentence
that names code, an error class or a brace. So a review's follow-up lost its findings, a review comment its first
sentence, and a plan's issue its Paths: line, which is what keeps two tasks on the same files from running at once.
Here an engineer's text keeps every line Muxxy reads back, every code span and every name of code, whatever the
model answers, and an operator's text still gets the rule for Muxxy's own pages. The shipped scanner runs; the HTTP
Gateway is faked, and no test calls a model.
"""

import json
import re

import httpx
import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import ai, code_hosts, issue_text, outbound, skill_chain
from meta_harness.config import store as config_store
from meta_harness.outbound import credentials, stages
from meta_harness.run_service import activities, writing
from meta_harness.run_service.shared import PostReviewRequest
from meta_harness.trackers import github, jira

# A review's follow-ups, as `follow_ups.body` writes them. The first finding's issue once began "That pass keeps the
# code host data fresh": its file, its line and the function it named were gone.
FOLLOW_UPS = (
    "The review of https://github.com/o/r/pull/9 left these findings as follow-ups. They did not block its merge.\n\n"
    "- `src/meta_harness/planner/repo_health.py` line 302: No test runs renew_one. That pass keeps the code host "
    "data fresh, and nothing shows when it stops.\n"
    "- `src/meta_harness/planner/store.py` line 40: `latest` raises ValueError on an empty list.\n"
    "- `src/meta_harness/planner/store.py` line 88: The log line drops {err}, so the cause is lost."
)
# A plan's issue, with each line Muxxy reads back from it.
PLANNED = (
    "Keep each goal's rows apart in planner/store.py.\n\n"
    "## Acceptance checks\n\n"
    "- `uv run pytest -q tests/planner/test_store.py`\n"
    "- No row of one goal shows in another goal's plan_rows answer\n\n"
    "Paths: src/meta_harness/planner/store.py, tests/planner/test_store.py\n\n"
    "Depends on: #12, owner/repo#13\n\n"
    "Repo: acme/exports\n"
)
# A review's summary and a pull request's description: names of code, a path with its line, a block of code.
REVIEWED = (
    "## Summary\n\n"
    "The change moves `_checked` into writing.py. It calls said.checked from check_all, and a timeout raises "
    "asyncio.TimeoutError. See src/meta_harness/run_service/writing.py:486 for the last step.\n\n"
    "```python\nreturn _checked(outcome)\n```\n"
)
# A split's part, with the lines Muxxy reads back before its checks, so each is kept by its own rule.
PART = (
    "Read each goal's rows on their own.\n\n"
    "Paths: src/meta_harness/planner/store.py\n\n"
    "Depends on: #12\n\n"
    "Repo: acme/exports\n\n"
    "Split from github:o/r#4\n\n"
    "## More acceptance checks\n\n"
    "- A goal reads no other goal's rows\n"
)
TEXTS = (FOLLOW_UPS, PLANNED, REVIEWED, PART)
IDS = ["follow-ups", "plan issue", "review", "split part"]
# The names of code in those texts, outside code spans.
CODE_NAMES = (
    "renew_one",
    "ValueError",
    "{err}",
    "planner/store.py",
    "plan_rows",
    "writing.py",
    "said.checked",
    "check_all",
    "asyncio.TimeoutError",
    "src/meta_harness/run_service/writing.py:486",
)


def meaning(text: str) -> dict[str, list[str]]:
    """What Muxxy and an engineer read in a text, found with Muxxy's own readers and apart from the pass's list of
    what a rewrite keeps, so a part that list leaves out still fails here."""
    return {
        "paths": issue_text.issue_paths(text),
        "acceptance checks": issue_text.acceptance_checks(text),
        "depends on": [line.strip() for line in github.DEPENDS_LINE.findall(text)],
        "repo": jira.REPO_LINE.findall(text),
        "split from": re.findall(r"^Split from .*$", text, re.MULTILINE),
        "code spans": sorted(re.findall(r"`[^`\n]+`", text)),
        "code blocks": re.findall(r"^```.*?^```", text, re.MULTILINE | re.DOTALL),
        "code names": [name for name in CODE_NAMES if name in text],
    }


def answered(answers: list[str | None]) -> httpx.MockTransport:
    """A HTTP Gateway whose model answers each rewrite with the next of answers: None is a failed call."""

    def handler(request: httpx.Request) -> httpx.Response:
        answer = answers.pop(0) if answers else None
        if answer is None:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json={"finish_reason": "complete", "data": {"text": answer}, "usd_cost": "0.001"})

    return httpx.MockTransport(handler)


def echoed() -> httpx.MockTransport:
    """A HTTP Gateway whose model answers each rewrite with the text it was given."""

    def handler(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["prompt"]
        text = prompt.split("--- text ---\n", 1)[1].rsplit("\n--- end of text ---", 1)[0]
        return httpx.Response(200, json={"finish_reason": "complete", "data": {"text": text}, "usd_cost": "0.001"})

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def shipped_configuration(monkeypatch):
    """The shipped skills and task policy, whatever the machine's configuration source is."""
    monkeypatch.delenv(config_store.SOURCE_ENV, raising=False)
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "key")


@pytest.fixture
def always_rewritten(monkeypatch):
    """The scanner finds one thing in every text and nothing in a rewrite, so the model is always asked and any
    answer the pass does not refuse is kept: what reaches the text is decided by the pass's own checks alone."""
    hit = {"line": 1, "match": "robust", "category_name": "excess vocabulary", "decides": True}
    monkeypatch.setattr(writing, "scanned", lambda text, source=None: ([hit], []))
    monkeypatch.setattr(writing, "findings", lambda text, source=None: [])


def harmed(text: str) -> list[str]:
    """Answers a model could give that each take something out of text: each line left out, each sentence left
    out, each code span written without its backticks, each name of code written as "it", each Paths: line cut
    to its first path, and each line Muxxy reads back, or its checks heading, worded another way."""
    lines = text.split("\n")
    answers = ["\n".join(lines[:at] + lines[at + 1 :]) for at, line in enumerate(lines) if line.strip()]
    answers += [text.replace(sentence, "", 1) for sentence in re.split(r"(?<=[.:])\s+", text) if sentence.strip()]
    answers += [text.replace(span, span.strip("`"), 1) for span in set(re.findall(r"`[^`\n]+`", text))]
    answers += [text.replace(name, "it") for name in CODE_NAMES if name in text]
    answers += [re.sub(r"^(Paths: [^,\n]+),.*$", r"\1", text, flags=re.MULTILINE)]
    for lead, other in (("Paths:", "Files:"), ("Depends on:", "Waits on:"), ("Repo:", "Repository:")):
        answers += [text.replace(lead, other)]
    answers += [
        text.replace("Split from", "Came from"),
        text.replace("acceptance checks", "checks"),
        text.replace("Acceptance checks", "Checks"),
    ]
    return [answer for answer in dict.fromkeys(answers) if answer.strip() and answer.strip() != text.strip()]


def stripped(text: str) -> str:
    """The text with each line Muxxy reads back left out, its code spans unwrapped and its names of code gone."""
    text = re.sub(r"^(?:Paths|Depends on|Repo|Split from)\b.*$", "", text, flags=re.MULTILINE)
    text = text.replace("acceptance checks", "checks")
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    for name in CODE_NAMES:
        text = text.replace(name, "it")
    return text


# --- The failure as it was filed ---------------------------------------------------------------------------


async def test_a_follow_up_keeps_each_finding_whole_with_its_file_and_line():
    outcome = await writing.check(FOLLOW_UPS, echoed())

    assert outcome.text == FOLLOW_UPS
    assert "- `src/meta_harness/planner/repo_health.py` line 302: No test runs renew_one." in outcome.text
    assert not outcome.emptied


async def test_a_plans_issue_keeps_its_paths_line_on_the_plan_tab_and_in_the_tracker(monkeypatch):
    real = writing.check_all

    async def with_gateway(texts, transport=None, **how):
        return await real(texts, echoed(), **how)

    monkeypatch.setattr(writing, "check_all", with_gateway)

    [shown] = await outbound.plain([PLANNED], outbound.BODY, outbound.ENGINEER)
    filed = await outbound.for_tracker(PLANNED, "jira", outbound.BODY, outbound.GENERATED)

    for text in (shown, filed):
        assert issue_text.issue_paths(text) == ["src/meta_harness/planner/store.py", "tests/planner/test_store.py"]
        assert meaning(text) == meaning(PLANNED)


async def test_a_review_comment_keeps_its_findings_and_its_summary_keeps_its_sentences(monkeypatch):
    posted = []
    real = writing.check_all

    async def with_gateway(texts, transport=None, **how):
        return await real(texts, echoed(), **how)

    async def github_api(repo, permissions, method, path, **kwargs):
        posted.append(kwargs["json"])
        return {"html_url": "https://github.com/o/r/pull/7#pullrequestreview-1"}

    async def no_answer(*args, **how):
        raise ai.AiError("The HTTP Gateway did not answer, so the model was not asked.")

    monkeypatch.setattr(writing, "check_all", with_gateway)
    # With no plain lines to open with, a finding posts as its evidence alone.
    monkeypatch.setattr(skill_chain, "ask", no_answer)
    monkeypatch.setattr(activities.events, "emit", lambda *args, **fields: None)
    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github_api))
    finding = "No test runs renew_one. That pass keeps the code host data fresh, and nothing shows when it stops."
    summary = "It will fail on an empty list: `latest` raises ValueError. The log line drops {err}."
    request = PostReviewRequest(
        repo="o/r",
        pr_url="https://github.com/o/r/pull/7",
        head_sha="abc",
        round_no=1,
        reviewer="harness:pi-review/x:y",
        review={"verdict": "changes", "summary": summary, "findings": [{"path": "a.py", "line": 3, "body": finding}]},
        task_id="t-1",
    )

    await ActivityEnvironment().run(activities.post_review, request)

    [review] = posted
    assert summary in review["body"] and activities.WITHHELD not in review["body"]
    assert review["comments"][0]["body"].startswith(finding + "\n\nProvenance: meta-harness ")


# --- Who reads it decides the last step ---------------------------------------------------------------------


async def test_an_operators_text_still_leaves_out_a_sentence_that_names_a_field():
    outcome = await writing.check("The plan_task_id is set. The plan is ready.", echoed(), reader=writing.OPERATOR)

    assert outcome.text == "The plan is ready." and outcome.before == "The plan_task_id is set. The plan is ready."


async def test_the_audience_comes_from_where_a_text_goes_and_who_reads_it_there(monkeypatch):
    seen: list[str] = []

    async def check_all(texts, transport=None, *, reader=writing.ENGINEER, short=False):
        seen.append(reader)
        return [writing.Outcome(text=text) for text in texts]

    monkeypatch.setattr(writing, "check_all", check_all)
    contexts = [
        outbound.for_console(),
        outbound.Context(outbound.OWN, reader=outbound.ENGINEER),
        outbound.Context(outbound.JIRA),
        # A tracker's and a code host's text is an engineer's, whatever its context says of the reader.
        outbound.Context(outbound.GITHUB, reader=outbound.OPERATOR),
        outbound.Context(outbound.JIRA, outbound.TITLE, reader=outbound.OPERATOR),
    ]
    for context in contexts:
        await outbound.prepare("A text.", context)

    assert seen == [outbound.OPERATOR, *[outbound.ENGINEER] * 4]
    assert [context.audience for context in contexts] == seen


async def test_operator_text_left_with_nothing_is_withheld_and_engineer_text_never_is(monkeypatch):
    sent: list = []
    monkeypatch.setattr(writing, "findings", lambda text, source=None: [])
    monkeypatch.setattr(writing, "scanned", lambda text, source=None: ([], []))
    monkeypatch.setattr(stages.events, "emit", lambda kind, payload, **fields: sent.append(payload))
    breaking = "It will be fixed soon. The renew_one pass lands shortly."

    for destination in (outbound.GITHUB, outbound.JIRA):
        made = await outbound.prepare(breaking, outbound.Context(destination, source=outbound.GENERATED))
        assert made == breaking
    assert sent == []

    monkeypatch.setattr(writing, "_rewritten", lambda text, *args: _as_written(text))
    with pytest.raises(outbound.Blocked, match="withheld"):
        await outbound.prepare(breaking, outbound.for_console())
    assert [payload["destination"] for payload in sent] == [outbound.OWN]


async def _as_written(text: str) -> writing.Outcome:
    return writing.Outcome(text=text)


# --- Nothing the pass returns has lost what its input had ---------------------------------------------------


@pytest.mark.parametrize("text", TEXTS, ids=IDS)
async def test_no_answer_a_model_gives_takes_a_read_back_line_a_code_span_or_a_code_name_out(always_rewritten, text):
    for answer in harmed(text):
        outcome = await writing.check(text, answered([answer] * ai.ASKS))

        assert meaning(outcome.text) == meaning(text), f"the model answered:\n{answer}"


@pytest.mark.parametrize("text", TEXTS, ids=IDS)
async def test_nothing_the_pass_returns_for_an_engineer_has_lost_what_its_input_had(monkeypatch, text):
    """Each way the pass ends: no finding, a clean rewrite, a failed call, a rewrite that loses something, the daily
    limit spent, and out of time; at each destination and kind an engineer reads."""
    real = writing.check_all
    endings = {
        "no finding": (lambda t, s=None: ([], []), [text]),
        "a clean rewrite": (None, [text]),
        "a failed call": (None, [None, None]),
        "a rewrite that takes them out": (None, [stripped(text)] * ai.ASKS),
    }
    contexts = [
        outbound.Context(destination, kind, outbound.GENERATED)
        for destination in outbound.DESTINATIONS
        for kind in (outbound.BODY, outbound.COMMENT)
    ]
    monkeypatch.setattr(credentials, "enabled", lambda: False)
    monkeypatch.setattr(writing, "findings", lambda t, source=None: [])
    for ending, (scan, answers) in endings.items():
        hit = {"line": 1, "match": "robust", "category_name": "excess vocabulary", "decides": True}
        monkeypatch.setattr(writing, "scanned", scan or (lambda t, source=None: ([hit], [])))
        for context in contexts:

            async def with_gateway(texts, transport=None, answers=answers, **how):
                return await real(texts, answered(list(answers)), **how)

            monkeypatch.setattr(writing, "check_all", with_gateway)
            made = await outbound.prepare(text, context)

            assert meaning(made) == meaning(text), f"{ending}, {context.destination} {context.kind}"

    monkeypatch.setattr(writing, "check_all", real)
    monkeypatch.setattr(writing, "limit_spent", lambda: True)
    assert meaning((await writing.check(text, answered([]))).text) == meaning(text), "the daily limit spent"
    monkeypatch.setattr(writing, "PASS_SECONDS", 0)
    [late] = await writing.check_all([text], answered([text]))
    assert meaning(late.text) == meaning(text), "out of time"


def test_a_rewrite_may_put_a_name_of_code_in_a_code_span_but_not_drop_or_rename_it():
    text = "No test runs renew_one, and it raises ValueError."

    assert writing.lost(text, "No test runs `renew_one`. It raises `ValueError`.") == ""
    assert "name of code" in writing.lost(text, "No test runs the renew pass. It raises an error.")
    assert writing.lost(text, "No test runs the renew pass.", writing.OPERATOR) == "", "an operator's may lose it"
