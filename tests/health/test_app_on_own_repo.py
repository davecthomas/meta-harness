"""System health names each permission the GitHub App lacks on Muxxy's own repo before a Muxxy dev's task meets it
(health/checks.py own_repo), from the permission sets the code's own calls send."""

import ast
import logging
from collections.abc import Callable
from pathlib import Path

import pytest

from meta_harness import code_hosts
from meta_harness.health import causes, checks, rules
from meta_harness.trackers import github as tracker

SRC = Path(__file__).resolve().parents[2] / "src" / "meta_harness"
OWN = "acme/muxxy"
LEVELS = {"read", "write"}
# The one set asked of the App for no repo: which repos it is installed on (github_app.installed).
LISTS_REPOS = {"metadata": "read"}


@pytest.fixture(autouse=True)
def nothing_known(monkeypatch):
    monkeypatch.setattr(checks, "_lacked", {})
    monkeypatch.setattr(checks, "_answered_for", "")


def _sets(path: Path) -> list[dict[str, str]]:
    """Each permission set a file writes: a dict of literals whose every value is a level."""
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Dict) and node.keys:
            pairs = {
                k.value: v.value
                for k, v in zip(node.keys, node.values, strict=True)
                if isinstance(k, ast.Constant) and isinstance(v, ast.Constant)
            }
            if pairs and set(map(str, pairs.values())) <= LEVELS and set(pairs) <= set(causes.PERMISSIONS):
                found.append(pairs)
    return found


def test_the_check_asks_for_every_permission_any_call_asks_of_the_app():
    asked = checks.asked()
    assert asked["workflows"] == asked["issues"] == asked["contents"] == asked["pull_requests"] == "write"
    sets = [found for path in SRC.rglob("*.py") for found in _sets(path)]
    assert len(sets) > 10, "the scan finds the code's sets"
    for found in sets:
        if found != LISTS_REPOS:
            assert not checks.lacks(found, asked), f"{found} is asked for and not checked: add it to APP_ASKS"
    # A call names a set by its constant, so the scan above misses none that is put together elsewhere.
    for module in (code_hosts.github, tracker):
        constants = [
            v for v in vars(module).values() if isinstance(v, dict) and v and set(map(str, v.values())) <= LEVELS
        ]
        assert constants and all(one in module.APP_ASKS for one in constants), module.__name__


def _lines(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "meta_harness.health"]


def test_a_missing_permission_is_named_once_with_where_to_grant_it(caplog):
    full = checks.asked()
    lacking = {name: level for name, level in full.items() if name != "workflows"} | {"issues": "read"}
    assert checks.own_repo(OWN, lambda: {"Acme": lacking}) == {"workflows": "write", "issues": "write"}
    assert checks.own_repo(OWN, lambda: {"Acme": lacking}) == {"workflows": "write", "issues": "write"}
    [line] = _lines(caplog)
    assert "acme/muxxy, its own repo: issues: write, workflows: write" in line.getMessage()
    fix_at = getattr(line, "fix_at", "")
    assert getattr(line, "problem", "") == "setup" and fix_at == "github_app:issues=write,workflows=write"
    cause = causes.grants(fix_at)
    assert cause == {"issues": "write", "workflows": "write"}, "its card names each one"

    # Its card holds until every one is granted.
    problem = {"kind": rules.SETUP, "fix_at": fix_at, "message": line.getMessage()}
    for grants, fails in ((lacking, True), (full, False)):
        found = checks.checker(lambda grants=grants: {"Acme": grants}, lambda: None)(problem)
        assert found is not None and found.fails is fails


def _asking(answers: list) -> tuple[list[int], Callable[[], dict | None]]:
    """What asks GitHub in a test: it gives the answers in turn, then the last again, and counts each time."""
    asked: list[int] = []

    def grants():
        asked.append(len(asked))
        return answers[min(len(asked), len(answers)) - 1]

    return asked, grants


def test_github_is_asked_once_after_a_start_and_then_only_while_the_app_lacks_something(caplog, monkeypatch):
    full = checks.asked()
    lacking = {name: level for name, level in full.items() if name != "workflows"}
    asked, grants = _asking([{"acme": lacking}, {"acme": lacking}, {"acme": full}])
    # While something is missing, each look asks: nothing tells Muxxy when GitHub grants it.
    assert checks.own_repo(OWN, grants) == checks.own_repo(OWN, grants) == {"workflows": "write"}
    assert checks.own_repo(OWN, grants) == {} and len(asked) == 3
    # Once nothing is missing, GitHub is not asked again, however often the job looks.
    assert checks.own_repo(OWN, grants) == checks.own_repo(OWN, grants) == {} and len(asked) == 3
    assert len(_lines(caplog)) == 1

    # A planner that starts asks once, since its version may need a permission the last one did not.
    monkeypatch.setattr(checks, "_answered_for", "")
    assert checks.own_repo(OWN, grants) == {} and len(asked) == 4
    assert checks.own_repo(OWN, grants) == {} and len(asked) == 4
    # Another repo named as Muxxy's own is asked about once too.
    assert checks.own_repo("acme/other", grants) == {} and len(asked) == 5


def test_a_look_that_github_did_not_answer_asks_again_at_the_next(caplog):
    asked, grants = _asking([None, {"acme": checks.asked()}])
    assert checks.own_repo(OWN, grants) == {} and checks.own_repo(OWN, grants) == {} and len(asked) == 2
    assert checks.own_repo(OWN, grants) == {} and len(asked) == 2 and _lines(caplog) == []


@pytest.mark.parametrize("grants", [None, {}, {"other": {"contents": "read"}}])
def test_nothing_is_said_when_what_the_app_holds_on_the_repo_is_not_known(caplog, grants):
    assert checks.own_repo(OWN, lambda: grants) == {} and checks.own_repo("", lambda: {"acme": {}}) == {}
    assert _lines(caplog) == []


def test_an_answer_that_is_not_known_forgets_nothing(caplog):
    checks.own_repo(OWN, lambda: {"acme": {}})
    checks.own_repo(OWN, lambda: None)
    checks.own_repo(OWN, lambda: {"acme": {}})
    assert len(_lines(caplog)) == 1
