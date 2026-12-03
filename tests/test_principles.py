"""The first principles (docs/technical-design.md, How Muxxy decides), held over every situation Muxxy can be in.

Nothing here is a hand-picked sample. The Task Manager's situations are walked from the code: every combination
of the facts a task has (tests/supervisor/test_rules.py `_base`), then every fact changed one at a time from
each distinct decision until no change reaches a new one, at every level of autonomy. The kinds a workflow
records are read from run_service/workflows.py itself, and the needs from planner/actions.py. A new situation
added without an owner, a sentence, a next step or a button fails one of these tests.
"""

import ast
import dataclasses
import functools
import itertools
import re
from pathlib import Path

import pytest

from meta_harness import outside, said
from meta_harness.planner import actions
from meta_harness.supervisor import moves, rules
from meta_harness.supervisor.rules import Facts, decide

# The walk (_walk) takes about 45s on a free core, and the first test in each worker pays for it. Under
# `pytest -n auto` on a busy runner it passed the 120s limit in pyproject.toml; the job's own limit still holds.
pytestmark = pytest.mark.timeout(360)

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / "src/meta_harness/run_service/workflows.py"
RULES = ROOT / "src/meta_harness/supervisor/rules.py"
VOICES = [{"tone": tone, "detail": detail} for tone in said.voices.TONES for detail in said.voices.DETAILS]
FLAGS = (False, True)
# Every fact the rules read, with every value it takes: what one change at a time walks over.
FLIPS: dict[str, tuple] = {
    "status": rules.OPEN_STATUSES,
    "workflow": rules.WORKFLOWS,
    "pull": rules.PULLS,
    "goal": rules.GOALS,
    "waiting_on": rules.WAITING_ON,
    "autonomy": ("ask", "standard", "full", "yolo"),
    "failure": (*rules.FAILURES, "unread"),
    "mergeable": rules.MERGEABLE,
    "dependency": rules.DEPENDENCIES,
    "permission": ("", *rules.PERMISSIONS),
    "outside": ("", "github_actions", "temporal", "model_gateway"),
    "needs_down": ((), ("temporal",), ("github_git",), (outside.RUN_NEEDS[-1],)),
    "number": (0, 903),
    "blocker": ("", "o/r#7"),
    "blocked_by": ("", "github_actions"),
    "missing_checks": ((), ("lint", "test")),
    "restart_retries": (0, 2),
    "head": ("", "0123456789abcdef"),
    **{
        name: FLAGS
        for name in (
            "cancel_requested",
            "admitted",
            "auto_merge",
            "held_for_operator",
            "unreviewed",
            "merge_asked",
            "stopped_by_switch",
            "drives_left",
            "restarted",
            "merge_refused_at_head",
            "stale",
            "after_outside",
            "retry_due",
            "failed_long_ago",
            "stronger_left",
            "fix_again_left",
            "start_over_left",
            "clean_review",
            "raise_left",
            "over_ceiling",
            "own_limit",
            "split_left",
            "actions_down",
            "missing_long",
            "checks_restarted",
        )
    },
}


def _base():
    """Every combination of the facts every task has, as tests/supervisor/test_rules.py walks them."""
    for status, workflow, pull, goal, waiting_on, cancel, admitted, auto_merge in itertools.product(
        rules.OPEN_STATUSES, rules.WORKFLOWS, rules.PULLS, rules.GOALS, rules.WAITING_ON, FLAGS, FLAGS, FLAGS
    ):
        base = Facts(status, workflow, pull, goal, waiting_on, cancel, admitted, auto_merge)
        if status in ("ready", "review_unresolved") and pull == "open":
            for how, left, stale in itertools.product(rules.MERGEABLE, FLAGS, FLAGS):
                yield dataclasses.replace(base, mergeable=how, drives_left=left, stale=stale)
        else:
            yield base


def _key(facts: Facts, decision: rules.Decision) -> tuple:
    """What makes a decision new to the walk: who has the task, what is done and said, and the facts the
    principles read around it."""
    return (
        decision.owner,
        decision.situation,
        decision.kind,
        decision.action,
        decision.moves,
        facts.autonomy,
        facts.status,
        facts.goal,
        _obvious(facts),
        bool(facts.outside),
        bool(facts.needs_down),
        facts.waiting_on,
    )


@functools.cache
def _walk() -> tuple[tuple[Facts, rules.Decision], ...]:
    """Every distinct decision, with facts that reach it."""
    seen: dict[tuple, Facts] = {}
    found: list[tuple[Facts, rules.Decision]] = []
    todo: list[Facts] = []
    for facts in _base():
        decision = decide(facts)
        key = _key(facts, decision)
        if key not in seen:
            seen[key] = facts
            found.append((facts, decision))
            todo.append(facts)
    while todo:
        facts = todo.pop()
        for name, values in FLIPS.items():
            for value in values:
                if getattr(facts, name) == value:
                    continue
                changed = dataclasses.replace(facts, **{name: value})
                decision = decide(changed)
                key = _key(changed, decision)
                if key not in seen:
                    seen[key] = changed
                    found.append((changed, decision))
                    todo.append(changed)
    return tuple(found)


def _walked(owner: str | None = None) -> list[tuple[Facts, rules.Decision]]:
    return [(f, d) for f, d in _walk() if owner is None or d.owner == owner]


# --- Every kind has words, and every record has a kind ---


def _kinds_in(path: Path, call: str) -> set[str]:
    """The kinds a file records, read from its source: every string in a `kind=` argument of `call`, and in
    the first argument of `_because`."""
    found: set[str] = set()
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        args = [k.value for k in node.keywords if k.arg == "kind"] if name in (call, "replace", "_start_over") else []
        if name == "_because" and node.args:
            args.append(node.args[0])
        if name == "_start_over" and len(node.args) > 2:
            args.append(node.args[2])
        for arg in args:
            found |= _strings(arg)
    return found


def _strings(expr: ast.expr) -> set[str]:
    """The strings an expression can be: a literal, or either side of a conditional."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return {expr.value}
    if isinstance(expr, ast.IfExp):
        return _strings(expr.body) | _strings(expr.orelse)
    return set()


def test_every_status_a_workflow_writes_and_every_decision_names_its_kind():
    """A reason recorded without a kind is read by the cleaner only, which removes just what it knows of."""
    for path, call in ((WORKFLOWS, "_task_status"), (RULES, "Decision")):
        for node in ast.walk(ast.parse(path.read_text())):
            name = getattr(getattr(node, "func", None), "attr", None) or getattr(
                getattr(node, "func", None), "id", None
            )
            if isinstance(node, ast.Call) and name == call:
                assert any(k.arg == "kind" for k in node.keywords), f"{path.name}:{node.lineno}: {call} with no kind"


def test_every_kind_recorded_has_its_sentence_and_every_sentence_is_recorded():
    from meta_harness.run_service import workflows

    run = _kinds_in(WORKFLOWS, "_task_status") | set(workflows.ERROR_KINDS.values()) | {workflows.UNKNOWN_ERROR}
    # Named by a constant rather than written out: the set-aside, the outside wait and what only a person gives.
    named = {rules.SET_ASIDE, rules.WAITS_ON_OUTSIDE, *(p[0] for p in rules.PERMISSIONS.values())}
    decided = _kinds_in(RULES, "Decision") | named
    assert run - set(said.KINDS) == set(), "kinds a workflow records with no sentence"
    assert decided - set(said.KINDS) == set(), "kinds the Task Manager records with no sentence"
    assert said.RUN_KINDS - run == set(), "sentences no workflow records"
    assert said.DECISION_KINDS - decided == set(), "sentences no rule records"
    assert set(rules.RULES) == set(said.DECISION_KINDS), "every decision's kind is in rules.RULES"


@pytest.mark.parametrize("kind", sorted(said.KINDS))
def test_every_kind_says_what_happened_and_what_comes_next_at_every_voice(kind: str):
    """Principle 10: two sentences at most at low detail. Nothing written for the log shows at any voice."""
    facts = {"number": 903, "checks": ["lint", "test"], "round": 2, "key": "VL-7", "files": ["ci.yml"]}
    assert said.KINDS[kind].what, kind
    assert said.KINDS[kind].next or kind == rules.WAITS_ON_OUTSIDE, f"{kind}: nothing says what comes next"
    for voice in VOICES:
        for given in (facts, {}):
            text = said.say("raw words for the log", voice, kind, given).text
            assert text and "{" not in text, (kind, voice, text)
            assert said.leaks(text) == [], (kind, voice, text)
            if voice["detail"] == "low":
                assert said.sentences(text) <= 2, (kind, text)
    low = said.say("", {"detail": "low"}, kind, facts).text
    high = said.say("", {"detail": "high"}, kind, facts).text
    assert len(low) <= len(high)


def test_a_record_with_no_kind_is_still_cleaned():
    old = "run 2 on harness:pi/claude:claude-sonnet-5-5 ended for good at 0123456789ab"
    assert said.served(old)["kind"] is None
    assert all(said.leaks(text) == [] for text in said.served(old)["voices"].values())


# --- P1: every situation has an owner and a next step ---


def test_p1_every_situation_has_an_owner_and_a_next_step():
    reached: set[str] = set()
    for facts, decision in _walk():
        reached.add(decision.kind)
        rule = rules.RULES.get(decision.kind)
        assert rule, f"{decision.kind}: a decision with no entry in rules.RULES"
        assert decision.owner in rule.owners, (decision.kind, decision.owner)
        assert "*" in rule.situations or decision.situation in rule.situations, (decision.kind, decision.situation)
        if decision.owner == "operator":
            assert decision.ask, f"{decision.kind}: a person has it and is not told what to do"
        elif decision.owner in ("supervisor", "outside"):
            assert decision.action in rules.ACTIONS, f"{decision.kind}: the Task Manager has it and does nothing"
        else:
            assert said.KINDS[decision.kind].next, f"{decision.kind}: nobody says what comes next"
    assert set(rules.RULES) - reached == set(), "kinds in rules.RULES that no facts reach"


def test_p1_every_run_status_says_what_comes_next():
    for kind in said.RUN_KINDS:
        assert said.KINDS[kind].next, f"{kind}: a status change that says nothing of what comes next"


# --- P4: the obvious next step is taken without asking ---


def _obvious(facts: Facts) -> str:
    """The obvious step principle 4 names that these facts call for, with its tries left; empty for none."""
    parked = facts.status in ("ready", "review_unresolved") and facts.pull == "open"
    clear = not (facts.permission or facts.held_for_operator or facts.unreviewed)
    if parked and clear and facts.goal in rules.SWEPT and facts.drives_left:
        merges = facts.auto_merge or facts.status == "review_unresolved"
        if facts.mergeable == "conflict" and merges:
            return "conflict"
        if facts.status == "ready" and facts.auto_merge and facts.mergeable == "checks_failed":
            return "flaky_check"
        if facts.status == "ready" and facts.auto_merge and facts.mergeable == "clean":
            return "" if facts.merge_refused_at_head else "merge"
    failed = facts.status == "failed" and facts.goal in rules.RUNNABLE and not facts.permission
    if failed and facts.failure == "transient" and facts.drives_left and not facts.failed_long_ago:
        return "system_retry"
    if failed and facts.after_outside:
        return "system_retry"
    if failed and facts.failure == "permanent" and facts.stronger_left and not facts.failed_long_ago:
        return "" if facts.after_outside else "stronger"
    return ""


def test_p4_the_obvious_step_is_muxxys_at_every_level_that_does_not_ask():
    for facts, decision in _walk():
        step = _obvious(facts)
        if step and facts.autonomy != "ask":
            assert decision.owner != "operator", f"{step} asked of a person: {decision.kind} {facts}"
        if decision.owner == "operator" and facts.autonomy != "ask":
            assert not rules.RULES[decision.kind].obvious, decision.kind


def test_p4_each_obvious_step_principle_4_names_has_a_rule_that_takes_it():
    taken = {rule.obvious for rule in rules.RULES.values() if rule.obvious}
    assert taken == set(rules.OBVIOUS)
    for kind, rule in rules.RULES.items():
        if rule.obvious:
            assert rule.owners == ("supervisor",), kind


# --- P5: a failing step is not repeated without limit ---


def test_p5_every_step_that_repeats_has_a_limit_and_stops_at_it():
    for facts, decision in _walked("supervisor"):
        if decision.action not in rules.REPEATS:
            continue
        limit = rules.RULES[decision.kind].limit
        assert limit in rules.LIMITS, f"{decision.kind}: {decision.action} with no limit"
        used = decide(dataclasses.replace(facts, **{limit: rules.LIMITS[limit]}))
        assert (used.kind, used.action) != (decision.kind, decision.action), (
            f"{decision.kind}: {decision.action} is taken again once {limit} is used up"
        )


# --- P6: a person is asked only for what is theirs, with a button ---


READING = ("Open", "Read", "Look", "Check the")


def test_p6_every_ask_is_a_persons_with_a_button_and_never_reading():
    for facts, decision in _walked("operator"):
        assert not decision.ask.startswith(READING), f"{decision.kind}: {decision.ask}"
        assert decision.moves or decision.situation in rules.ON_THE_PAGE, f"{decision.kind}: an ask with no button"
        assert set(decision.moves) <= set(moves.MOVES), decision.moves
        if decision.kind != "asked_first":
            assert not rules.RULES[decision.kind].obvious, f"{decision.kind}: Muxxy's step asked of a person"
        text = said.say(decision.reason, {"detail": "low"}, decision.kind, decision.facts).text
        assert not re.search(r"(?:^|\. )(?:Open|Read|Look at|Check the)\b", text), (decision.kind, text)


def test_p6_every_need_has_a_button():
    for action in (*actions.ACTIONS, *actions.STATE_ACTIONS):
        assert actions.ASKS.get(action), f"{action}: a need with no button"


# --- P9: a spend limit is never passed ---


def test_p9_no_step_spends_past_a_limit_and_a_budget_goes_to_its_owner():
    for facts, decision in _walk():
        if facts.waiting_on != "budget" or facts.status not in ("running", "taken_over"):
            continue
        assert decision.action not in rules.SPENDS, f"{decision.kind}: spends while held at a limit"
        if decision.action == "raise_limit":
            assert facts.raise_left, "a raise past what the rules allow"
        if decision.owner == "operator":
            # The task's page holds the button that raises the limit or the budget.
            assert decision.situation in rules.ON_THE_PAGE or decision.kind == "asked_first", decision.kind
    assert actions.ASKS["raise_budget"], "a goal's budget is raised with a button"


# --- P10: two sentences at most ---


def test_p10_what_every_decision_says_fits_two_sentences():
    for _, decision in _walk():
        text = said.say(decision.reason, {"detail": "low"}, decision.kind, decision.facts).text
        assert said.sentences(text) <= 2, (decision.kind, text)
        assert said.leaks(text) == [], (decision.kind, text)


# --- P12: a stop an outside system caused waits for it ---


def test_p12_a_stop_an_outside_system_caused_waits_for_it_asks_nobody_and_spends_nothing():
    for facts, decision in _walk():
        if decision.owner == "outside":
            assert decision.action == "wait" and decision.system in outside.IDS, decision
            assert not decision.ask and not decision.moves, decision
            continue
        if not facts.outside:
            continue
        before = decide(dataclasses.replace(facts, outside="", needs_down=()))
        if before.owner in ("workflow", "planner", "outside") or before.situation in rules.NOT_OUTSIDE:
            continue
        assert False, f"{before.kind}: caused by {facts.outside}, which is down, and not left to wait for it"


def test_p12_nothing_that_spends_starts_while_a_system_a_run_needs_is_down():
    for facts, decision in _walk():
        if facts.needs_down and decision.owner == "supervisor":
            spends = decision.action in rules.SPENDS and decision.action not in rules.HOST_ONLY
            assert not spends, f"{decision.kind}: {decision.action} while {facts.needs_down} is down"
