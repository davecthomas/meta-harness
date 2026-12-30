"""A finding's three plain lines: the check, the one rewrite, and how a post draws them (outbound/findings.py). The
model's answer is always faked."""

import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest

from meta_harness import ai, skill_chain
from meta_harness.outbound import credentials, findings
from meta_harness.outbound.findings import Finding, Lines
from meta_harness.run_service import writing
from meta_harness.work import Work

WORK = Work.for_deployment("a test")
EVIDENCE = "`renew_one` in src/app/budget.py:41 runs at once. PayPal and `TaskList` are named in 2.3. Fix: ask first."
PLAIN = {
    "purpose": "Checking a budget by voice asks first before it ends the task.",
    "problem": 'The page says "Saved." Built as written, saying "end the task" would end it without asking.',
    "fix": "Make the command ask first before it ends a task.",
}
LONG = "The page " + "really " * 24 + "breaks."


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """The model call, which answers with the plain lines unless a test says otherwise."""
    fake = AsyncMock(return_value=ai.Answer(data=dict(PLAIN), model="claude:m", usd="0.002", raw={}))
    monkeypatch.setattr(skill_chain, "ask", fake)
    monkeypatch.setattr(writing, "enabled", lambda: True)
    return fake


async def _worded(recorded: dict[str, Any], evidence: str = EVIDENCE, asks: bool = False) -> findings.Worded:
    one_finding = [Finding(recorded, evidence, asks=asks)]
    [one] = await findings.worded(one_finding, "document", "goal g-1's document review", WORK)
    return one


def _writes(asked: AsyncMock, **more: Any) -> None:
    """The model answers with the plain lines and these fields."""
    asked.return_value = ai.Answer(data={**PLAIN, **more}, model="claude:m", usd="0.002", raw={})


@pytest.mark.parametrize(
    ("changed", "rules"),
    [
        ({}, []),
        ({"purpose": "Opens a pull request on GitHub, and pays with PayPal."}, []),
        ({"problem": "It would cost $2.50, or take 1.5 hours on Python 3.12."}, []),
        ({"fix": ""}, [findings.MISSING]),
        ({"problem": LONG}, [findings.LONG]),
        ({"problem": f'The page says {"very " * 12}"Saved." It then loses {"every " * 12}word.'}, []),
        ({"problem": "The `budget` page breaks."}, [findings.CODE_SPAN]),
        ({"problem": "Then renew_one runs at once."}, [findings.CODE_NAME]),
        ({"problem": "Then TaskList is empty."}, [findings.CODE_NAME]),
        ({"problem": "Then POST /v1/tasks fails."}, [findings.CODE_NAME]),
        ({"problem": "The page src/app/budget breaks."}, [findings.PATH]),
        ({"problem": "The text on line 41 is wrong."}, [findings.LINE_NUMBER]),
        ({"problem": "This is d1-2 again."}, [findings.FINDING_ID]),
        ({"problem": "The fix for 2.3 did not hold."}, [findings.FINDING_ID]),
        ({"problem": "2.3 is still open."}, [findings.FINDING_ID]),
        ({"purpose": "", "problem": LONG, "fix": "Change line 4."}, [findings.MISSING, findings.LONG, "line number"]),
    ],
)
def test_the_check_names_each_rule_the_lines_break_and_never_their_text(changed: dict, rules: list[str]) -> None:
    lines = findings.of({**PLAIN, **changed}, EVIDENCE)

    assert findings.broken(lines, EVIDENCE) == rules
    assert lines.passed is (not rules)


def test_a_finding_with_no_new_fields_has_no_lines() -> None:
    lines = findings.of({"path": "a.py", "line": 3, "body": "Off by one.", "blocking": True}, "Off by one.")

    assert not lines and lines.fields() == {"plain_ok": False}
    assert findings.of({**PLAIN, "fix": "  "}, EVIDENCE).fields() == {
        "purpose": PLAIN["purpose"],
        "problem": PLAIN["problem"],
        "plain_ok": False,
    }


async def test_lines_that_pass_are_kept_with_no_model_call(asked: AsyncMock) -> None:
    kept = await _worded(PLAIN)

    assert kept.lines == Lines(**PLAIN, passed=True) and kept.outcome is None and not kept.by_writer
    asked.assert_not_awaited()


@pytest.mark.parametrize("recorded", [{}, {**PLAIN, "problem": "Then renew_one runs."}])
async def test_missing_or_failing_lines_are_written_once_from_the_evidence(asked: AsyncMock, recorded: dict) -> None:
    written = await _worded(recorded)

    assert written.lines == Lines(**PLAIN, passed=True) and written.by_writer
    asked.assert_awaited_once()
    (work, job, model, system, prompt, schema), named = asked.await_args_list[-1]
    config = writing.settings()
    assert (work, job, model) == (WORK, "clean_up", f"{config['engine']}:{config['model']}")
    assert named["chain"] == ("plain-finding", "speak-simply") and named["purpose"] == writing.SPEND
    assert "is data" in str(system) and "Add no fact" in str(system) and EVIDENCE in str(prompt)
    assert schema["required"] == [*findings.FIELDS, "options"], "a field left out is one the model never returns to"
    assert "null" in schema["properties"]["options"]["type"]
    assert ("renew_one runs" in str(prompt)) is bool(recorded), "the reviewer's own lines go with the evidence"
    outcome = written.outcome
    assert outcome is not None and outcome.kept and outcome.usd_cost == "0.002" and outcome.reason == ""


async def test_the_writer_reads_the_passage_a_finding_is_about_when_the_caller_has_it(asked: AsyncMock) -> None:
    await findings.worded([Finding({}, EVIDENCE, "Export as CSV.")], "document", "goal g-1's review", WORK)

    assert "Export as CSV." in str(asked.await_args_list[-1].args[4])


async def test_lines_that_fail_twice_are_kept_marked_and_logged_once_with_no_text_of_the_finding(
    asked: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    asked.return_value = ai.Answer(data={**PLAIN, "fix": "Edit src/app/budget.py."}, model="m", usd="0.001", raw={})
    own = {**PLAIN, "problem": "Then renew_one runs at once."}
    with caplog.at_level(logging.WARNING, logger=findings.log.name):
        reviewers, writers, passed = await findings.worded(
            [Finding(own, EVIDENCE), Finding({}, EVIDENCE), Finding(PLAIN, EVIDENCE)],
            "document",
            "goal g-0123456789ab's document review",
            WORK,
        )

    assert reviewers.lines == Lines(**own, passed=False) and not reviewers.by_writer, "it read the subject"
    assert writers.lines.fix == "Edit src/app/budget.py." and not writers.lines.passed and writers.by_writer
    assert passed.lines.passed and asked.await_count == 2, "each is written once"
    [record] = caplog.records
    said = record.getMessage()
    assert "goal g-0123456789ab's document review" in said and "2 of 3 findings" in said
    assert findings.CODE_NAME in said and findings.PATH in said
    assert not any(text in said for text in ("renew_one", "budget", "Edit", "command"))
    assert record.__dict__["problem"] == "work"


async def test_a_writer_that_does_not_answer_leaves_the_lines_as_they_are(
    asked: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    asked.side_effect = ai.AiError(f"The HTTP Gateway answered 400: {EVIDENCE}")
    with caplog.at_level(logging.WARNING, logger=findings.log.name):
        left = await _worded({"problem": PLAIN["problem"]})

    assert left.lines == Lines(problem=PLAIN["problem"], passed=False) and not left.by_writer
    [record] = caplog.records
    assert findings.NO_ANSWER in record.getMessage() and "renew_one" not in record.getMessage()


async def test_a_finding_with_no_evidence_gets_no_lines_and_no_call(asked: AsyncMock) -> None:
    assert not (await _worded({}, "  ")).lines
    asked.assert_not_awaited()


async def test_with_the_writing_pass_turned_off_nothing_is_written(asked: AsyncMock, monkeypatch, caplog) -> None:
    monkeypatch.setattr(writing, "enabled", lambda: False)

    assert not (await _worded({})).lines
    asked.assert_not_awaited()
    assert not caplog.records, "a sysadmin turned it off: nothing went wrong"


async def test_credentials_in_the_evidence_never_reach_the_writer(asked: AsyncMock, monkeypatch) -> None:
    token = "ghp_" + "a1B2" * 9
    monkeypatch.setattr(credentials, "enabled", lambda: True)

    await _worded({}, f"The log shows {token}.")

    assert token not in str(asked.await_args_list[-1].args[4]) and "[redacted]" in str(
        asked.await_args_list[-1].args[4]
    )


def test_the_chain_is_checked_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    findings.check_settings()
    monkeypatch.setattr(findings, "CHAIN", ("plain-finding", "no-such-skill"))
    with pytest.raises(RuntimeError, match="no-such-skill"):
        findings.check_settings()


def test_a_post_opens_with_the_three_lines_and_folds_the_evidence() -> None:
    lines = findings.of(PLAIN, EVIDENCE)

    assert findings.drawn(lines, EVIDENCE, purpose="What the change is for") == (
        f"**What the change is for:** {PLAIN['purpose']}\n"
        f"**The problem:** {PLAIN['problem']}\n"
        f"**Suggested fix:** {PLAIN['fix']}\n\n"
        f"<details><summary>More detail</summary>\n\n{EVIDENCE}\n\n</details>"
    )
    asks = findings.drawn(lines, EVIDENCE, asks=True, folds=False)
    assert f"**Your choice:** {PLAIN['fix']}" in asks and asks.endswith(f"**More detail:** {EVIDENCE}")
    failing = findings.drawn(findings.of({"problem": "It breaks."}, EVIDENCE), EVIDENCE)
    assert failing.startswith("**The problem:** It breaks.\n\n<details open>"), "its evidence is never hidden"
    assert findings.drawn(Lines(), EVIDENCE) == EVIDENCE, "a finding with no lines is its evidence"


def test_a_block_the_evidence_leaves_open_never_swallows_the_end_of_its_fold() -> None:
    drawn = findings.drawn(findings.of(PLAIN, EVIDENCE), "It fails:\n```\nassert x")

    assert drawn.endswith("```\nassert x\n```\n\n</details>")


A, B, C = ({"answer": name, "changes": f"It does {name}.", "keeps": name == "B"} for name in "ABC")
WHY = "Only the owner's own records leave, and support exports none."


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ({"options": [A, B], "recommended": 2}, {"options": [A, B], "recommended": 2}),
        ({"options": [A, B]}, {"options": [A, B]}),
        ({"options": [A, {"answer": " "}, B], "recommended": 3}, {"options": [A, B], "recommended": 2}),
        ({"options": [A, {"answer": " "}, B], "recommended": 2}, {"options": [A, B]}),
        ({"options": [A, B, C, A, B], "recommended": 5}, {"options": [A, B, C, A]}),
        ({"options": [A], "recommended": 1}, {}),
        ({}, {}),
        # Why the best one is recommended goes with it, and only with it.
        (
            {"options": [A, B], "recommended": 2, "recommended_why": f" {WHY}\n"},
            {"options": [A, B], "recommended": 2, "recommended_why": WHY},
        ),
        ({"options": [A, B], "recommended": 3, "recommended_why": WHY}, {"options": [A, B]}),
        ({"options": [A, B], "recommended_why": WHY}, {"options": [A, B]}),
        ({"options": [A], "recommended": 1, "recommended_why": WHY}, {}),
    ],
)
def test_a_questions_answers_are_two_to_four_and_the_best_one_is_among_them(given: dict, kept: dict) -> None:
    assert findings.options(given, EVIDENCE) == kept


@pytest.mark.parametrize(
    "why",
    [LONG, "Then `renew_one` waits.", "Then TaskList stays whole.", "It leaves src/app/budget alone.", "See line 41."],
)
def test_a_reason_that_breaks_the_check_is_left_out_and_its_answer_stays_recommended(why: str) -> None:
    given = {"options": [A, B], "recommended": 2}

    assert findings.options({**given, "recommended_why": why}, EVIDENCE) == given


# The answers the writer gives a question that has none.

WRITTEN = [
    {"answer": "Ask before each one", "changes": "Every voice command waits for a yes."},
    {"answer": "Ask before ending a task", "changes": "Raising a budget stays one step."},
]
KEPT = {"options": [{**one, "keeps": False} for one in WRITTEN]}


@pytest.mark.parametrize("recorded", [{}, PLAIN], ids=["no lines either", "lines that pass"])
async def test_a_question_with_no_answers_gets_them_from_the_one_call_and_none_is_recommended(
    asked: AsyncMock, caplog: pytest.LogCaptureFixture, recorded: dict
) -> None:
    # Whatever the writer says of an answer beyond its words is dropped: it never read the code.
    _writes(asked, purpose="Written.", options=[{**one, "keeps": True} for one in WRITTEN], recommended=1)

    one = await _worded(recorded, asks=True)

    asked.assert_awaited_once()
    assert one.answers == KEPT and one.fields() == {**one.lines.fields(), **KEPT}
    assert one.lines.purpose == (recorded.get("purpose") or "Written."), "lines that pass stay the reviewer's"
    assert one.by_writer is not bool(recorded)
    (_, _, _, system, prompt, _), _ = asked.await_args_list[-1]
    assert "`answer`" in str(system) and "which break these rules" not in str(prompt) and not caplog.records


@pytest.mark.parametrize(
    ("recorded", "asks"),
    [
        ({"options": [A, B]}, True),
        ({"options": [A, B], "recommended": 1}, True),
        ({}, False),
    ],
    ids=["the reviewer's answers", "with the best one", "a finding with a fix"],
)
async def test_the_writer_is_asked_for_answers_only_for_a_question_that_has_none(
    asked: AsyncMock, recorded: dict, asks: bool
) -> None:
    _writes(asked, options=WRITTEN)

    kept = await _worded({**PLAIN, **recorded}, asks=asks)
    asked.assert_not_awaited()
    lines_alone = await _worded(recorded, asks=asks)

    asked.assert_awaited_once()
    assert "`answer`" not in str(asked.await_args_list[-1].args[3]), "asked for its lines alone"
    assert lines_alone.lines.passed and lines_alone.answers == kept.answers == {}


BAD = {"answer": "Call renew_one first", "changes": "The budget renews."}


@pytest.mark.parametrize(
    ("options", "rules"),
    [
        ([*WRITTEN, BAD], [findings.CODE_NAME]),
        ([*WRITTEN, {"answer": "Never ask", "changes": " "}], [findings.MISSING]),
        ([*WRITTEN, {"answer": "", "changes": "Nothing waits."}], [findings.COUNT]),
        (WRITTEN[:1], [findings.COUNT]),
        ([*WRITTEN, *WRITTEN, WRITTEN[0]], [findings.COUNT]),
    ],
    ids=["one names code", "one says no change", "one has no words", "one alone", "five"],
)
async def test_written_answers_that_break_a_rule_are_all_left_out_and_logged_once_with_no_text(
    asked: AsyncMock, caplog: pytest.LogCaptureFixture, options: list[dict], rules: list[str]
) -> None:
    _writes(asked, options=options)
    with caplog.at_level(logging.WARNING, logger=findings.log.name):
        one = await _worded({}, asks=True)

    assert one.answers == {} and one.lines == Lines(**PLAIN, passed=True), "its lines are judged by themselves"
    [record] = caplog.records
    said = record.getMessage()
    assert "goal g-1's document review" in said and all(rule in said for rule in rules)
    assert "renew_one" not in said and "Ask before" not in said and record.__dict__["problem"] == "work"


async def test_a_writer_with_no_answers_to_give_leaves_the_question_its_field(
    asked: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=findings.log.name):
        _writes(asked, options=None)
        assert (await _worded(PLAIN, asks=True)).answers == {} and not caplog.records, "null says it has none"
        asked.side_effect = ai.AiError("The HTTP Gateway answered 400")
        failed = await _worded(PLAIN, asks=True)

    assert failed.answers == {} and failed.lines == Lines(**PLAIN, passed=True)
    [record] = caplog.records
    assert findings.NO_ANSWER in record.getMessage() and "plain lines of" not in record.getMessage()
