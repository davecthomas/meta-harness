"""What went wrong, said once on the server (supervisor/explain.py): each rule the console once applied in the
browser, with the same words. These run without Postgres."""

import pytest

from meta_harness.supervisor import explain


@pytest.mark.parametrize(
    ("reason", "kind", "remedies"),
    [
        (
            "refused the run grant (422): spend_limit_usd ... 'input': '1000000.00'",
            "grant_spend_limit",
            ["retry"],
        ),
        ("the gateway refused the run grant (403)", "grant_refused", ["retry", "config"]),
        ("HarnessConfigError: no profile 'x'", "config", ["config", "retry"]),
        ("the task spent its $10.00 spend limit", "spend_limit", ["retry_more", "task"]),
        ("pi changed nothing", "no_change", ["task", "issue", "retry"]),
        ("run ended (max_turns)", "limit", ["retry", "config"]),
        ("every candidate failed", "model", ["retry", "task"]),
        ("SandboxUnavailable: the sandbox did not start", "infrastructure", ["retry", "task"]),
        (
            "review round 3 came back clean, but the pull request conflicts with its base",
            "clean_conflict",
            ["task", "retry"],
        ),
        ("the task used its 3 fix rounds", "fix_rounds", ["task", "retry"]),
        ("the review got no verdict", "no_verdict", ["retry", "task"]),
    ],
)
def test_each_rule_names_its_failure(reason, kind, remedies):
    found = explain.diagnose({"status": "failed", "status_reason": reason})
    assert found is not None
    assert (found["kind"], found["remedies"]) == (kind, remedies)
    assert found["summary"] and found["cause"] and found["fix"]


def test_the_words_carry_what_the_reason_names():
    spent = explain.of_reason("the task spent its $12.50 spend limit")
    assert spent["summary"] == "The task used up its $12.50"
    grant = explain.of_reason("refused the run grant (422) spend_limit_usd 'input': '1000000.5'")
    assert "$1,000,000.50" in grant["cause"]
    rounds = explain.of_reason("used its 4 fix rounds")
    assert rounds["summary"] == "The review still asked for changes after 4 fix rounds"
    missing = explain.of_reason("pi changed nothing; the base branch does not have the work yet: no tests for x")
    assert missing["cause"].endswith("no tests for x") and missing["remedies"][0] == "issue"


def test_the_wrappers_are_taken_off_the_recorded_error():
    found = explain.of_reason("TaskFailed: run 2 on m1 ended for good: run_harness failed (Boom): Boom: it broke")
    assert found["detail"] == "it broke"


def test_an_unknown_failure_is_said_as_recorded():
    failed = explain.diagnose({"status": "failed", "status_reason": "something odd"})
    assert failed["kind"] == "other:something odd" and failed["summary"] == "The task failed"
    unresolved = explain.diagnose({"status": "review_unresolved", "status_reason": ""})
    assert unresolved["summary"] == "The review loop ended without a clean review"
    assert unresolved["cause"] == "No reason was recorded."


def test_the_supervisor_finding_a_clean_review_says_it_as_a_conflict():
    found = explain.diagnose(
        {"status": "review_unresolved", "status_reason": "used its 3 fix rounds"}, "review_clean_conflict"
    )
    assert found["kind"] == "clean_conflict" and found["summary"] == explain.CLEAN_CONFLICT["summary"]


def test_only_a_failure_or_a_budget_hold_has_a_diagnosis():
    assert explain.diagnose({"status": "running", "status_reason": "working"}) is None
    assert explain.diagnose({"status": "ready"}) is None
    held = explain.diagnose({"status": "running", "waiting_on": "budget", "status_reason": "held"})
    assert held["kind"] == "budget_hold" and held["remedies"] == ["task"]


def test_an_issue_the_planner_refused_says_why():
    no_checks = explain.for_issue({"refused_reason": "the issue has no ## Acceptance checks"}, None)
    assert no_checks["kind"] == "refused_no_checks" and no_checks["remedies"] == ["issue", "config"]
    other = explain.for_issue({"refused_reason": "it is a question"}, None)
    assert other["kind"] == "refused" and "it is a question" in other["cause"]
    assert explain.for_issue({}, None) is None
    task = {"status": "failed", "status_reason": "pi changed nothing", "standing": {"situation": "failed"}}
    assert explain.for_issue({}, task)["kind"] == "no_change"


def test_one_run_is_named_only_when_a_rule_knows_it():
    assert explain.named("every candidate failed") == "Every model tried for the task failed"
    assert explain.named("something odd") is None


def test_a_cut_off_run_is_diagnosed_cut_off_not_no_change():
    reason = "run 1 on harness:pi/claude:opus ended for good: ended ERROR (cut_off): the reply hit its limit"
    by_words = explain.diagnose({"status": "failed", "status_reason": reason})
    by_cause = explain.diagnose(
        {
            "status": "failed",
            "status_reason": "ended with nothing to read; pi changed nothing",
            "reason_kind": "run_ended_for_good",
            "reason_facts": {"cause": "cut_off"},
        }
    )
    for found in (by_words, by_cause):
        assert found["kind"] == "cut_off" and found["remedies"] == ["retry", "task", "issue"]
