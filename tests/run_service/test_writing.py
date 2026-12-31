"""The writing pass: the shipped scanner run for real, and the HTTP Gateway faked. No test calls a model."""

import asyncio
import json
from collections.abc import Callable
from unittest.mock import Mock

import httpx
import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import ai, prompts
from meta_harness import said, skill_chain
from meta_harness.config import skills
from meta_harness.config import store as config_store
from meta_harness.outbound import credentials
from meta_harness.run_service import activities, writing
from meta_harness import code_hosts
from meta_harness.run_service.provenance import parse, stamp
from meta_harness.run_service.shared import CommentRequest, PostReviewRequest

SLOPPY = (
    "## Summary\n\n"
    "This is a robust and seamless fix that weaves a rich tapestry around `save()`. "
    "It changed 3 files. See https://example.com/docs.\n"
)
# What the model writes in front of a finding whose reviewer wrote no plain lines.
LINES = {
    "purpose": "The change saves a file once.",
    "problem": "It would skip the last file.",
    "fix": "Save every file.",
}
OPENS = (
    "**What the change is for:** The change saves a file once.\n"
    "**The problem:** It would skip the last file.\n"
    "**Suggested fix:** Save every file.\n\n"
    "<details><summary>More detail</summary>\n\n"
)
PLAIN = "## Summary\n\nThe fix makes `save()` write the file once. It changed 3 files. See https://example.com/docs.\n"


@pytest.fixture(autouse=True)
def shipped_configuration(monkeypatch):
    """The shipped skills and task policy, whatever the machine's configuration source is."""
    monkeypatch.delenv(config_store.SOURCE_ENV, raising=False)
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "key")


def _gateway(answer: str | dict | None, status: int = 200, asked: list | None = None) -> httpx.MockTransport:
    """A HTTP Gateway whose model rewrites every text as `answer`, or answers with it when it is the whole answer."""

    def handler(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(json.loads(request.content))
        assert request.url.path == "/v1/structured" and request.headers["Authorization"] == "Bearer key"
        if status != 200:
            return httpx.Response(status, text="no")
        data = answer if isinstance(answer, dict) else {"text": answer}
        return httpx.Response(200, json={"finish_reason": "complete", "data": data, "usd_cost": "0.002"})

    return httpx.MockTransport(handler)


def _in_turn(
    *answers: str | int, asked: list[dict] | None = None, each: Callable[[], None] = lambda: None
) -> httpx.MockTransport:
    """A HTTP Gateway that gives these answers one after another: a rewrite, or the status of a call that fails. asked:
    what each request asked. each: called at each request, such as to move a test's clock."""
    left = iter(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(json.loads(request.content))
        each()
        answer = next(left)
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": "provider_error"})
        done = {"finish_reason": "complete", "data": {"text": answer}, "usd_cost": "0.002"}
        return httpx.Response(200, json=done)

    return httpx.MockTransport(handler)


# Rewrites of SLOPPY, which has three findings: one with two of them left, one with one left, and one with none left that
# lost a code span.
BETTER = SLOPPY.replace("robust and ", "")
BEST = BETTER.replace("seamless ", "")
LOST = PLAIN.replace("`save()`", "the save function")


def test_the_shipped_scanner_decides_findings_in_sloppy_text_and_none_in_plain_text():
    found = writing.decided(writing.scan(SLOPPY))

    assert {hit["match"] for hit in found} >= {"robust", "seamless", "rich tapestry"}
    assert writing.decided(writing.scan(PLAIN)) == []


def test_a_line_a_rewrite_must_keep_is_never_a_finding():
    check = "- uv run pytest -q tests/a.py tests/b.py tests/c.py and then run the console tests with npm test in the console directory and check that every one passes with no skipped test at all"
    closes = "Closes #12 with a note that runs on for well over twenty five words in all so that the scanner counts it as a sentence that is too long for it"
    issue = f"Add the export.\n\nPaths: src/a\n\n## Acceptance checks\n\n{check}\n\n## Notes\n\n{closes}\n"

    assert len(writing.decided(writing.scan(issue))) == 2, "the scanner counts both as long sentences"
    assert writing.read_back_lines(issue) == {3, 7, 11}
    assert writing.findings(issue) == []
    assert [hit["match"] for hit in writing.findings(issue + "\nIt is a robust export.\n")] == ["robust"]


def test_this_products_own_name_is_not_a_finding_and_a_rewrite_must_keep_it():
    named = "The meta-harness opened the pull request. The harness server ran 3 checks."

    assert "harness" in {hit["match"] for hit in writing.scan(named)["hits"] if hit.get("decides")}
    assert writing.decided(writing.scan(named)) == []
    # Beside a real finding, only that one counts, and a rewrite that renames the product is dropped.
    sloppy = named + " It is a robust fix."
    assert [hit["match"] for hit in writing.decided(writing.scan(sloppy))] == ["robust"]
    assert writing.lost(sloppy, named + " It is a fix.") == ""
    assert "name" in writing.lost(sloppy, "The meta-tool opened the pull request. The harness server ran 3 checks.")


def test_a_rewrite_must_keep_headings_links_code_numbers_and_the_lines_the_meta_harness_reads():
    issue = "Add the export.\n\nPaths: src/a, tests\n\n## Acceptance checks\n\n- uv run pytest -q tests\n"

    assert writing.lost(SLOPPY, PLAIN) == ""
    assert "code span" in writing.lost(SLOPPY, PLAIN.replace("`save()`", "save"))
    assert "heading" in writing.lost(SLOPPY, PLAIN.replace("## Summary", "Summary"))
    assert "link" in writing.lost(SLOPPY, PLAIN.replace("https://example.com/docs", "the docs"))
    assert "number" in writing.lost(SLOPPY, PLAIN.replace("3 files", "three files"))
    assert "reads" in writing.lost(issue, issue.replace("Paths: src/a, tests", "Paths: src/a"))
    assert "reads" in writing.lost(issue, issue.replace("- uv run pytest -q tests", "- run the tests"))
    fenced = "Run it:\n\n```\nmake test\n```\n"
    assert "code block" in writing.lost(fenced, "Run it:\n\n```\nmake tests\n```\n")


async def test_text_with_findings_is_rewritten_once_and_the_clean_rewrite_is_kept():
    asked: list = []

    outcome = await writing.check(SLOPPY, _gateway(PLAIN, asked=asked))

    assert outcome.kept and outcome.rewritten and outcome.text == PLAIN.strip() and outcome.before == SLOPPY
    assert outcome.findings >= 3 and outcome.findings_after == 0 and outcome.usd_cost == "0.002"
    assert len(asked) == 1 and asked[0]["model"] == writing.settings()["model"]
    assert "rich tapestry" in asked[0]["prompt"], "the model is told what the scanner found"


@pytest.mark.parametrize("text", [PLAIN, "The meta-harness merged it."], ids=["plain", "names-the-product"])
async def test_plain_text_is_posted_as_it_is_with_no_model_call(text):
    asked: list = []

    outcome = await writing.check(text, _gateway("The tool merged it.", asked=asked))

    assert outcome.text == text and outcome.findings == 0 and not outcome.rewritten and asked == []


@pytest.mark.parametrize(
    ("answer", "status", "reason"),
    [
        (PLAIN.replace("`save()`", "the save function"), 200, "lost a code span"),
        (None, 503, "answered 503"),
        ("", 200, "wrote nothing"),
    ],
)
async def test_a_rewrite_that_fails_its_checks_is_dropped_and_the_original_is_posted(answer, status, reason):
    outcome = await writing.check(SLOPPY, _gateway(answer, status))

    assert outcome.text == SLOPPY and not outcome.kept and reason in outcome.reason


async def test_a_rewrite_with_fewer_findings_is_kept_and_says_what_it_still_has():
    asked: list = []

    outcome = await writing.check(SLOPPY, _in_turn(BETTER, BEST, asked=asked))

    assert outcome.kept and outcome.text == BEST.strip() and "still has" in outcome.reason
    assert len(asked) == writing.TRIES, "a rewrite with findings left gets one more try"


async def test_a_rewrite_with_fewer_findings_goes_to_the_next_round_with_what_is_left() -> None:
    """It is of use, so its call does not ask again: the next one asks for the better text's own findings."""
    asked: list[dict] = []

    outcome = await writing.check(SLOPPY, _in_turn(BETTER, PLAIN, asked=asked))

    first, second = asked
    left = writing.findings(BETTER.strip())
    assert [hit["match"] for hit in left] == ["rich tapestry", "seamless"]
    assert second["prompt"] == writing._prompt(BETTER.strip(), left).text != first["prompt"]
    assert "cache" not in second, "another request than the first, which no kept answer can match"
    assert outcome.kept and outcome.text == PLAIN.strip() and (outcome.reason, outcome.findings_after) == ("", 0)
    assert outcome.usd_cost == "0.004", "both rounds"


@pytest.mark.parametrize(
    ("reader", "rejected", "told"),
    [
        (
            writing.ENGINEER,
            SLOPPY,
            "- the rewrite still has 3 of the scanner's findings (rich tapestry, robust, seamless)",
        ),
        (writing.ENGINEER, LOST, "- the rewrite lost a code span: `save()`"),
        (writing.ENGINEER, " ", "- the model wrote nothing"),
        # An operator's text has no scan, and the two other rules hold.
        (writing.OPERATOR, LOST, "- the rewrite lost a code span: `save()`"),
        (writing.OPERATOR, "", "- the model wrote nothing"),
    ],
    ids=["no fewer findings", "lost a part", "empty", "operator's lost a part", "operator's empty"],
)
async def test_a_rewrite_the_pass_cannot_use_is_asked_for_again_past_the_cache_with_what_was_wrong(
    reader: str, rejected: str, told: str
) -> None:
    """The pass once sent the identical request again, which the gateway answers from its cache for an hour."""
    asked: list[dict] = []

    outcome = await writing.check(SLOPPY, _in_turn(rejected, PLAIN, asked=asked), reader=reader)

    first, second = asked
    assert "cache" not in first and second["cache"] == "bypass"
    assert second["prompt"].startswith(first["prompt"]) and told in second["prompt"]
    assert outcome.kept and outcome.text == PLAIN.strip() and outcome.reason == ""
    assert outcome.usd_cost == "0.004", "both asks"


@pytest.mark.parametrize(
    ("answers", "text", "reason", "usd"),
    [
        # Two rounds that each cleared something, the first after a rewrite of no use.
        ((LOST, BETTER, BEST), BEST.strip(), "still has 1", "0.006"),
        # A round that gives no rewrite of use is the last, and the text it began with stays.
        ((LOST, "", LOST), SLOPPY, "lost a code span", "0.006"),
        (("", "", ""), SLOPPY, "wrote nothing", "0.006"),
        ((SLOPPY, SLOPPY, SLOPPY), SLOPPY, "still has 3", "0.006"),
        ((BETTER, LOST, "", LOST), BETTER.strip(), "lost a code span", "0.008"),
        ((BETTER, SLOPPY, SLOPPY, BETTER), BETTER.strip(), "still has 2", "0.008"),
        ((BETTER, SLOPPY, SLOPPY, SLOPPY), BETTER.strip(), "the next try failed: the rewrite still has 3", "0.008"),
        # A later request that fails by itself takes neither the rewrite before it nor its cost: the next round's
        # first one, and a repeat inside a round.
        ((BETTER, 502), BETTER.strip(), "answered 502", "0.002"),
        ((LOST, 502), SLOPPY, "answered 502", "0.002"),
        ((BETTER, LOST, 502), BETTER.strip(), "answered 502", "0.004"),
    ],
)
async def test_the_best_rewrite_that_lost_nothing_is_posted_however_the_rounds_end(
    answers: tuple[str | int, ...], text: str, reason: str, usd: str
) -> None:
    asked: list[dict] = []

    outcome = await writing.check(SLOPPY, _in_turn(*answers, asked=asked))

    assert len(asked) == len(answers)
    assert outcome.text == text and reason in outcome.reason and outcome.usd_cost == usd
    assert outcome.kept == (text != SLOPPY) and outcome.before == (SLOPPY if outcome.kept else "")
    assert outcome.rewritten == any(isinstance(answer, str) and answer for answer in answers)
    assert outcome.findings_after == (len(writing.findings(text)) if outcome.rewritten else None), "of the text kept"
    if outcome.kept:
        assert outcome.reason.startswith(writing._still_has(writing.findings(text))), "what the kept text still has"


async def test_a_spend_limit_reached_after_a_better_rewrite_keeps_that_rewrite_and_its_cost(monkeypatch) -> None:
    from meta_harness import spend, work

    stored = config_store.current_document
    capped = {"writing_pass_day_usd": "1.50"}
    monkeypatch.setattr(config_store, "current_document", lambda kind: capped if kind == "advanced" else stored(kind))
    spend.record(work.current(), writing.SPEND, "1.499")
    asked: list[dict] = []

    outcome = await writing.check(SLOPPY, _in_turn(BETTER, PLAIN, asked=asked))

    assert len(asked) == 1 and "The spend limit on the writing pass is reached" in outcome.reason
    assert outcome.kept and outcome.text == BETTER.strip() and outcome.usd_cost == "0.002"


@pytest.mark.parametrize(
    ("given", "reason"),
    [("A rewrite that no check saw.", "the rewrite was not checked"), ("", "the model wrote nothing")],
    ids=["a text", "nothing"],
)
async def test_a_rewrite_its_check_never_saw_is_not_kept(monkeypatch, given: str, reason: str) -> None:
    """A stand-in for the model that ran no check once had its empty answer posted in place of the text."""

    async def unchecked(*args, **kwargs) -> ai.Answer:
        return ai.Answer(data={"text": given}, model="claude:m", usd="0", raw={})

    monkeypatch.setattr(ai, "ask", unchecked)

    outcome = await writing.check(SLOPPY)

    assert outcome.text == SLOPPY and not outcome.kept and outcome.reason == reason


async def test_a_rewrite_the_scanner_cannot_read_ends_the_call_and_the_text_goes_out_as_written(monkeypatch) -> None:
    def broken(text: str, source: str | None = None) -> list[dict]:
        raise writing.WritingError("the scanner did not run")

    monkeypatch.setattr(writing, "findings", broken)
    asked: list[dict] = []

    outcome = await writing.check(SLOPPY, _in_turn(PLAIN, PLAIN, asked=asked))

    assert len(asked) == 1 and outcome.text == SLOPPY and not outcome.kept
    assert outcome.reason == "the scanner did not run"


def test_a_long_sentence_finding_quotes_its_sentence_to_the_model_that_rewrites_it():
    long_one = (
        "- **Tests (`GoalPlan.test.tsx`):** one each for the open issues offered, an entry the list lacks "
        "refused, and typing still open when the list cannot be read."
    )
    other = (
        "The draft form now offers the open issues of the goal, and it refuses an entry that the list of "
        "issues lacks, and it says so in an error under the field."
    )
    text = f"A short one. {long_one} I added an argument.\n\nThis is robust.\n\n{other} {other}"
    hits = writing.findings(text)
    assert [hit["match"][:11] for hit in hits] == ["sentence of", "robust", "sentence of", "sentence of"]

    named = writing.long_sentences(text, hits)
    assert named == {0: long_one, 2: other, 3: other}, "each finding gets a sentence of its own, by word count"
    prompt = writing._prompt(text, hits).text
    assert f'Fix: split it, or cut a clause. The sentence: "{long_one}"' in prompt
    assert 'line 3: "robust" (excess vocabulary). Fix:' in prompt and prompt.count("The sentence:") == 3
    # A finding whose line or count matches no sentence is still listed, without one.
    stray = [{"line": 99, "match": "sentence of 40 words"}, {"line": 1, "match": "sentence of 90 words"}]
    assert writing.long_sentences(text, stray) == {}
    assert "25 words" in prompts.source("clean-up-scanned")


def test_the_scanner_is_the_shipped_file_and_runs_with_none_of_this_process_environment(monkeypatch):
    def stored(kind: str) -> dict:
        return {"skills": {"no-ai-slop2": {"files": {"no-ai-slop-scan.py": "raise SystemExit(3)"}}}}

    monkeypatch.setattr(config_store, "current_document", stored)
    shipped = (skills.skills_dir() / "no-ai-slop2" / "no-ai-slop-scan.py").read_text(encoding="utf-8")
    assert writing.scanner_source() == shipped, "a stored copy of the scanner is never what runs"

    monkeypatch.setenv("GATEWAY_API_KEY", "a-key-the-scanner-must-not-see")
    telling = 'import json, os\nprint(json.dumps({"hits": [], "seen": sorted(os.environ)}))'
    seen = writing.scan("Some text.", telling)["seen"]
    assert "GATEWAY_API_KEY" not in seen and "PATH" not in seen
    assert writing.decided(writing.scan("Café costs €5, naïvely.")) == [], "text beyond ASCII still scans"


async def test_a_scanner_that_cannot_run_or_a_missing_gateway_leaves_the_original(monkeypatch):
    monkeypatch.delenv("GATEWAY_API_KEY")
    no_gateway = await writing.check(SLOPPY)
    assert no_gateway.text == SLOPPY and "GATEWAY_URL and GATEWAY_API_KEY" in no_gateway.reason

    monkeypatch.setattr(writing, "scanner_source", lambda: "raise SystemExit(3)")
    broken = await writing.check(SLOPPY)
    assert broken.text == SLOPPY and "scanner" in broken.reason


async def test_the_task_policy_turns_the_pass_off(monkeypatch):
    policy = config_store.current_document("task_policy")
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: {**policy, "writing_pass": False} if kind == "task_policy" else {},
    )

    assert await writing.check(SLOPPY, _gateway(PLAIN)) is None
    assert writing.record("comment", [None]) is None, "nothing looked at, nothing recorded"


async def test_one_posts_texts_are_recorded_together_with_only_the_changed_ones_carried():
    outcomes = await writing.check_all([SLOPPY, PLAIN, ""], _gateway(PLAIN))

    payload = writing.record("review", outcomes, round=2)

    assert [o.text if o else None for o in outcomes] == [PLAIN.strip(), PLAIN, None]
    assert (payload["kind"], payload["texts"], payload["rewritten"], payload["kept"]) == ("review", 2, 1, 1)
    assert payload["changes"] == [{"before": SLOPPY, "after": PLAIN.strip()}]
    assert payload["usd_cost"] == "0.002" and payload["round"] == 2 and payload["reasons"] == []
    assert payload["model"] == f"{writing.settings()['engine']}:{writing.settings()['model']}"


def test_the_settings_are_checked_and_a_bad_one_is_named(monkeypatch):
    writing.check_settings()
    good = dict(writing.settings())
    for key, bad in (
        ("model", ""),
        ("scanner", None),
        ("max_response_tokens", 0),
        ("names", "harness"),
        ("names", [""]),
        ("plain_skill", ""),
        ("daily_max_usd", None),
        ("daily_max_usd", "0"),
    ):
        monkeypatch.setattr(writing, "settings", lambda key=key, bad=bad: {**good, key: bad})
        with pytest.raises(RuntimeError, match=f"writing_pass.{key}"):
            writing.check_settings()


# --- Where the run service posts ----------------------------------------------------------------------


@pytest.fixture
def passed(monkeypatch):
    """The pass with its model call faked, and what the activities record."""
    emitted: list = []
    check_all = writing.check_all

    async def with_gateway(texts, transport=None, **how):
        return await check_all(texts, _gateway(PLAIN))

    ask = skill_chain.ask

    async def lines_from_gateway(*args, **how):
        return await ask(*args, **{**how, "transport": _gateway(LINES)})

    monkeypatch.setattr(writing, "check_all", with_gateway)
    monkeypatch.setattr(skill_chain, "ask", lines_from_gateway)
    monkeypatch.setattr(
        activities.events, "emit", lambda kind, payload, **fields: emitted.append((kind, payload, fields))
    )
    return emitted


async def test_a_posted_review_carries_the_checked_summary_and_each_finding_as_written_under_its_plain_lines(
    monkeypatch, passed, spend_in_memory
):
    posted = []

    async def github(repo, permissions, method, path, **kwargs):
        posted.append(kwargs["json"])
        return {"html_url": "https://github.com/owner/repo/pull/7#pullrequestreview-1"}

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))
    review = {
        "verdict": "changes",
        "summary": SLOPPY,
        "findings": [
            {"path": "app.py", "line": 3, "body": "Off by one."},
            {"path": None, "line": None, "body": SLOPPY},
        ],
    }
    request = PostReviewRequest(
        repo="owner/repo",
        pr_url="https://github.com/owner/repo/pull/7",
        head_sha="abc",
        round_no=1,
        reviewer="harness:pi-review/x:y",
        review=review,
        task_id="t-1",
    )

    await ActivityEnvironment().run(activities.post_review, request)

    said_first, _, listed = posted[0]["body"].partition("\n- ")
    assert PLAIN.strip() in said_first and "rich tapestry" not in said_first, "the summary goes through the pass"
    assert listed.startswith(OPENS.replace("\n**", "\n  **").replace("\n<", "\n  <"))
    assert "a rich tapestry around `save()`" in listed and "\n  </details>" in listed, "a finding shows as written"
    assert posted[0]["comments"][0]["body"].startswith(f"{OPENS}Off by one.\n\n</details>\n\nProvenance: meta-harness ")
    assert review["summary"] == SLOPPY and "problem" not in review["findings"][0], "the fix run gets it as it was"
    [(kind, payload, fields)] = [e for e in passed if e[0] == "writing_checked"]
    assert (payload["kind"], payload["texts"], payload["kept"], payload["round"]) == ("review", 3, 3, 1)
    assert payload["usd_cost"] == "0.006" and "plain-finding" in payload["skills"], "the lines' cost is the task's"
    assert fields["task_id"] == "t-1" and fields["event_id"]
    worded = [(payload, fields) for kind, payload, fields in passed if kind == "finding_worded"]
    assert [payload for payload, _ in worded] == [{"round": 1, "finding": n, **LINES} for n in (1, 2)]
    assert all(fields["task_id"] == "t-1" for _, fields in worded)
    assert len({fields["event_id"] for _, fields in worded}) == 2, "one stable id for each finding"
    kinds = [kind for kind, *_ in passed]
    assert kinds.index("finding_worded") < kinds.index("pull_request_reviewed"), "there when the round is shown"
    calls = {(tried.status, tried.task_id, tried.event) for tried in spend_in_memory.tries}
    assert calls == {("answered", "t-1", "writing_checked")}


async def test_a_review_whose_summary_a_stage_stops_is_still_posted_and_says_so(monkeypatch, passed):
    """A summary left out once stopped the review loop: 26 tasks ended unresolved in a week. The writing pass
    leaves out no sentence of a review, which engineers read, however many break the rule for Muxxy's own pages;
    a stage that blocks, such as a credential redaction that fails, can still stop one text."""
    posted = []

    async def github(repo, permissions, method, path, **kwargs):
        posted.append(kwargs["json"])
        return {"html_url": "https://github.com/owner/repo/pull/7#pullrequestreview-1"}

    real = credentials.redact

    def redact(text: str):
        if "merge soon" in text:
            raise RuntimeError("the redaction failed")
        return real(text)

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))
    monkeypatch.setattr(credentials, "enabled", lambda: True)
    monkeypatch.setattr(credentials, "redact", redact)
    withheld = "Muxxy retries it shortly. It will merge soon."
    assert said.checked(withheld).strip() == ""
    request = PostReviewRequest(
        repo="owner/repo",
        pr_url="https://github.com/owner/repo/pull/7",
        head_sha="abc",
        round_no=1,
        reviewer="harness:pi-review/x:y",
        review={
            "verdict": "changes",
            "summary": withheld,
            "findings": [{"path": "a.py", "line": 3, "body": "Off by one."}],
        },
        task_id="t-1",
    )

    await ActivityEnvironment().run(activities.post_review, request)

    assert activities.WITHHELD in posted[0]["body"] and "merge soon" not in posted[0]["body"]
    assert "Off by one." in posted[0]["comments"][0]["body"]
    assert not [e for e in passed if e[0] == "post_withheld"], "the writing pass withheld nothing"


async def test_a_review_whose_every_sentence_breaks_the_rule_for_muxxys_pages_is_posted_whole(monkeypatch, passed):
    posted = []

    async def github(repo, permissions, method, path, **kwargs):
        posted.append(kwargs["json"])
        return {"html_url": "https://github.com/owner/repo/pull/7#pullrequestreview-1"}

    monkeypatch.setattr(code_hosts.GitHub, "_github", staticmethod(github))
    summary = "Muxxy retries it shortly. It will merge soon."
    request = PostReviewRequest(
        repo="owner/repo",
        pr_url="https://github.com/owner/repo/pull/7",
        head_sha="abc",
        round_no=1,
        reviewer="harness:pi-review/x:y",
        review={"verdict": "changes", "summary": summary, "findings": []},
        task_id="t-1",
    )

    await ActivityEnvironment().run(activities.post_review, request)

    assert summary in posted[0]["body"] and activities.WITHHELD not in posted[0]["body"]


async def test_a_comment_goes_through_the_pass_before_it_is_posted(monkeypatch, passed):
    posted = []

    async def comment(repo, number, body, provenance=None):
        posted.append(stamp(body, provenance))
        return "https://github.com/owner/repo/pull/7#issuecomment-1"

    monkeypatch.setattr(code_hosts.GitHub, "comment", staticmethod(comment))
    request = CommentRequest(
        repo="owner/repo", pr_url="https://github.com/owner/repo/pull/7", body=SLOPPY, task_id="t-1"
    )

    await ActivityEnvironment().run(activities.post_comment, request)

    [text] = posted
    assert text.startswith(PLAIN.strip() + "\n\nProvenance: meta-harness ")
    assert parse(text)[-1] | {"version": ""} == {"version": "", "kind": "comment", "task": "t-1"}
    assert [p["kind"] for k, p, _ in passed if k == "writing_checked"] == ["comment"]


async def test_a_pull_request_description_keeps_the_meta_harness_lines_around_the_checked_summary(passed):
    from meta_harness.run_service.shared import PublishRequest

    request = PublishRequest(
        run_id="run-task-t-1:run-1",
        repo="owner/repo",
        ticket="owner/repo#9",
        title="Fix save",
        candidate="harness:pi-lean/x:y",
        summary=SLOPPY,
        spent_usd="0.40",
        task_id="t-1",
    )

    body = activities._pr_body(request, await activities._summary_section(request, ["app.py"]))

    assert "## What this change does" in body
    assert "Closes owner/repo#9" in body and "`run-task-t-1:run-1`" in body and "$0.40" in body
    assert PLAIN.strip() in body and "rich tapestry" not in body
    [(_, payload, fields)] = passed
    assert payload["kind"] == "pull_request" and payload["run_id"] == request.run_id and fields["task_id"] == "t-1"


async def test_an_operators_text_ends_with_said_checked_on_a_rewrite_and_an_engineers_does_not():
    answer = "## Summary\n\nThe fix writes `save()` once. It is in 0123456789abcdef0123. It ships shortly. It changed 3 files. See https://example.com/docs.\n"

    shown = await writing.check(SLOPPY, transport=_gateway(answer), reader=writing.OPERATOR)
    posted = await writing.check(SLOPPY, transport=_gateway(answer), reader=writing.ENGINEER)

    assert "0123456789abcdef0123" not in shown.text and "shortly" not in shown.text
    assert "It changed 3 files." in shown.text
    assert shown.kept and shown.left_out == 2, "a kept rewrite and the sentences cut after it are counted apart"
    assert posted.text == answer.strip(), "an engineer's text keeps every sentence"
    assert posted.left_out == 0


async def test_an_operators_failed_rewrite_still_goes_through_said_checked(monkeypatch):
    text = SLOPPY + "It ships shortly.\n"
    seen = []
    real = writing.said.checked_counted
    monkeypatch.setattr(writing.said, "checked_counted", lambda t: seen.append(t) or real(t))

    outcome = await writing.check(text, transport=_gateway(None, status=500), reader=writing.OPERATOR)

    assert seen and "shortly" not in outcome.text
    assert "robust" in outcome.text


async def test_a_failed_rewrite_then_a_cut_keeps_its_failure_reason_and_records_the_cut_apart():
    text = PLAIN + "It ships shortly.\n"
    failed = await writing.check(PLAIN, transport=_gateway(None, status=500), reader=writing.OPERATOR)

    outcome = await writing.check(text, transport=_gateway(None, status=500), reader=writing.OPERATOR)

    assert outcome.reason == failed.reason and outcome.reason, "the reason the rewrite failed is kept"
    assert not outcome.kept and not outcome.rewritten and outcome.left_out == 1
    assert "shortly" not in outcome.text and outcome.before == text
    payload = writing.record("comment", [outcome])
    assert payload["kept"] == 0 and payload["reasons"] == [failed.reason, "1 sentence left out"]
    assert payload["changes"] == [{"before": text, "after": outcome.text}]
    assert writing.worth_recording(payload)


@pytest.mark.parametrize("reader", [writing.OPERATOR, writing.ENGINEER])
async def test_a_text_the_pass_does_not_finish_in_time_goes_out_as_written_after_its_last_step(monkeypatch, reader):
    async def stuck(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(writing, "rewrite", stuck)
    monkeypatch.setattr(writing, "limit_spent", lambda: False)
    monkeypatch.setattr(writing, "PASS_SECONDS", 0.05)
    text = SLOPPY + "It ships shortly.\n"

    [outcome] = await writing.check_all([text], reader=reader)

    assert outcome.reason == "the writing pass took over 0.05 seconds"
    assert not outcome.kept and not outcome.rewritten
    if reader == writing.OPERATOR:
        assert outcome.text == said.checked(text) and "shortly" not in outcome.text and "robust" in outcome.text
        assert outcome.left_out == 1 and outcome.before == text
    else:
        assert outcome.text == text and outcome.left_out == 0


async def test_at_the_daily_limit_no_rewrite_is_called_and_an_operator_loses_breaking_sentences(monkeypatch):
    asked: list = []
    monkeypatch.setattr(writing, "limit_spent", lambda: True)
    text = SLOPPY + "It will be fixed soon.\n"

    outcome = await writing.check(text, _gateway(PLAIN, asked=asked), reader=writing.OPERATOR)

    assert asked == [] and not outcome.rewritten
    assert "daily limit" in outcome.reason
    assert "soon" not in outcome.text and "robust" in outcome.text
    assert not outcome.kept and outcome.left_out == 1 and not outcome.emptied


async def test_under_the_daily_limit_the_rewrite_is_called(monkeypatch):
    asked: list = []
    monkeypatch.setattr(writing, "limit_spent", lambda: False)

    outcome = await writing.check(SLOPPY, _gateway(PLAIN, asked=asked))

    assert len(asked) == 1 and outcome.kept


def test_the_limit_is_spent_once_the_day_has_reached_the_advanced_cap_or_the_files(monkeypatch, spend_in_memory):
    from meta_harness import spend, work
    from meta_harness.config import store

    # The limit is a rule of the one spend module, which counts what each rewrite cost. Daily cap on the writing pass
    # is read on each use: the Advanced document's value, else config/planner.json's daily_max_usd ($20).
    spend.record(work.current(), writing.SPEND, "1.50")
    spend.record(work.current(), "report", "40.00")
    for limit, spent in ((None, False), ("2.00", False), ("1.50", True)):
        document = {} if limit is None else {"writing_pass_day_usd": limit}
        monkeypatch.setattr(store, "current_document", lambda kind, d=document: d if kind == "advanced" else {})
        assert writing.limit_spent() is spent


# --- One skill per text, chosen by who reads it ------------------------------------------------------------


def test_each_reader_gets_one_skill_and_a_title_always_gets_the_writing_skill():
    config = writing.settings()
    assert writing.skill_for(writing.ENGINEER, short=False) == config["skill"] == "no-ai-slop2"
    assert writing.skill_for(writing.OPERATOR, short=False) == config["plain_skill"] == "speak-simply"
    assert writing.skill_for(writing.OPERATOR, short=True) == "no-ai-slop2"


def test_the_model_runs_the_shipped_skills_own_file_never_a_prompt_written_here():
    for reader, short, skill in (
        (writing.ENGINEER, False, "no-ai-slop2"),
        (writing.OPERATOR, False, "speak-simply"),
        (writing.OPERATOR, True, "no-ai-slop2"),
    ):
        prompt = writing.system_prompt(reader, short).text
        shipped = (skills.skills_dir() / skill / "SKILL.md").read_text(encoding="utf-8")
        body = shipped.split("---\n", 2)[2].strip()
        assert f'<skill name="{skill}">\n{body}\n</skill>' in prompt
        assert ("Tone:" in prompt) == (skill == "speak-simply"), "only the plain-language skill takes a tone"
        assert (prompts.render("clean-up-short").text in prompt) == short


async def test_an_operators_text_is_rewritten_in_their_tone_with_no_scan_to_decide(monkeypatch):
    asked: list = []
    monkeypatch.setattr(writing, "tone", lambda: "casual")
    monkeypatch.setattr(writing, "scanner_source", lambda: (_ for _ in ()).throw(AssertionError("no scan")))

    outcome = await writing.check(
        PLAIN, _gateway(PLAIN.replace("The fix", "I fixed it so"), asked=asked), reader=writing.OPERATOR
    )

    assert outcome.kept and outcome.skill == "speak-simply" and outcome.text.startswith("## Summary\n\nI fixed it so")
    [sent] = asked
    assert "Tone: casual." in sent["system_prompt"] and '<skill name="speak-simply">' in sent["system_prompt"]
    assert "--- findings ---" not in sent["prompt"] and PLAIN.strip() in sent["prompt"]


async def test_an_engineers_text_gets_the_scan_findings_and_candidates_with_the_writing_skill():
    asked: list = []

    outcome = await writing.check(SLOPPY, _gateway(PLAIN, asked=asked))

    assert outcome.kept and outcome.skill == "no-ai-slop2"
    [sent] = asked
    assert '<skill name="no-ai-slop2">' in sent["system_prompt"] and "Tone:" not in sent["system_prompt"]
    assert "--- findings ---" in sent["prompt"] and "rich tapestry" in sent["prompt"]


async def test_a_failed_call_is_tried_once_more_and_the_second_answer_is_kept():
    answers = [httpx.Response(503, text="busy"), None]

    def handler(request: httpx.Request) -> httpx.Response:
        answer = answers.pop(0)
        return answer or httpx.Response(
            200, json={"finish_reason": "complete", "data": {"text": PLAIN}, "usd_cost": "0.002"}
        )

    outcome = await writing.check(SLOPPY, httpx.MockTransport(handler))

    assert outcome.kept and outcome.text == PLAIN.strip() and answers == []


@pytest.mark.parametrize(
    ("answers", "each_takes", "requests", "text"),
    [
        # A call that failed before the model answered is made once more, and only once.
        ((502, PLAIN), 1, 2, PLAIN.strip()),
        ((502, 502, PLAIN), 1, 2, SLOPPY),
        # No request starts once SECOND_TRY_BY has passed since the first, whichever call sends it.
        ((502, PLAIN), 31, 1, SLOPPY),
        ((BETTER, PLAIN), 31, 1, BETTER.strip()),
        # The second round has what is left of that time, for its first request and for each repeat.
        ((502, LOST, PLAIN), 20, 2, SLOPPY),
        ((BETTER, LOST, PLAIN), 16, 2, BETTER.strip()),
    ],
)
async def test_another_request_starts_only_while_there_is_time_to_finish_it(
    monkeypatch, answers: tuple[str | int, ...], each_takes: int, requests: int, text: str
) -> None:
    now = [1000.0]
    clock = Mock(monotonic=lambda: now[0])
    monkeypatch.setattr(writing, "time", clock)
    monkeypatch.setattr(ai, "time", clock)
    asked: list[dict] = []

    def later() -> None:
        now[0] += each_takes

    outcome = await writing.check(SLOPPY, _in_turn(*answers, asked=asked, each=later))

    assert len(asked) == requests and outcome.text == text


def test_a_text_says_who_reads_it_and_the_console_is_an_operators():
    from meta_harness import outbound

    assert outbound.for_console().reader == outbound.OPERATOR
    assert outbound.Context(outbound.GITHUB).reader == outbound.ENGINEER
    with pytest.raises(ValueError, match="reader"):
        outbound.Context(outbound.GITHUB, reader="robot")


def test_a_pass_is_recorded_when_it_found_rewrote_or_failed_and_never_when_it_did_nothing():
    clean = writing.record("update", [writing.Outcome(text=PLAIN)])
    plain = writing.record(
        "update", [writing.Outcome(text="b", before="a", rewritten=True, kept=True, skill="speak-simply")]
    )
    failed = writing.record("update", [writing.Outcome(text="a", before="a", rewritten=True, reason="answered 503")])
    cut = writing.record("update", [writing.Outcome(text="b", before="a. b", left_out=1, skill="speak-simply")])
    assert not writing.worth_recording(None) and not writing.worth_recording(clean)
    assert writing.worth_recording(plain) and writing.worth_recording(failed) and writing.worth_recording(cut)


def test_a_record_counts_a_cut_apart_from_a_rewrite_and_lists_it_with_the_changes():
    rewrite = writing.Outcome(text="b", before="a", rewritten=True, kept=True, left_out=1)
    cut = writing.Outcome(text="d", before="c. d", left_out=1)

    payload = writing.record("update", [rewrite, cut, writing.Outcome(text="e")])

    assert (payload["texts"], payload["rewritten"], payload["kept"]) == (3, 1, 1)
    assert payload["reasons"] == ["2 sentences left out"]
    assert payload["changes"] == [{"before": "a", "after": "b"}, {"before": "c. d", "after": "d"}]
