"""Every warning and error a service logs with no mark is listed, and the list never grows (VL-15200).

A problem with no mark is sorted by System health's rules, and an unmarked error is a defect Muxxy may file and
fix (docs/specs/system-health.md). A log call that knows its kind says so, `extra={"problem": "setup"}` or
`"work"`, so new code marks it. unmarked_log_calls.json lists the calls there were with no mark, by file and
the start of their message. A call the list lacks fails, even in a change that removes another. A listed call
that is gone fails nothing, so parallel changes never meet in the list; this tidies it:

    HEALTH_MARKS_WRITE=1 uv run pytest -q tests/health/test_marks.py
"""

import ast
import json
import os
from collections import Counter
from pathlib import Path

from meta_harness import problems

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "meta_harness"
LISTED = Path(__file__).with_name("unmarked_log_calls.json")
LEVELS = ("warning", "error", "exception", "critical")
# How much of a message names its call in the list: enough to tell calls apart, short enough to survive edits.
NAMED = 60


def _logger(node: ast.expr) -> bool:
    """Whether a call's receiver is a logger: log, logger, or something's .logger (activity.logger)."""
    if isinstance(node, ast.Name):
        return node.id in ("log", "logger", "_log")
    return isinstance(node, ast.Attribute) and node.attr in ("logger", "log")


def _message(call: ast.Call) -> str:
    # log.log(level, message, ...) names its level first; either may be a keyword.
    args = call.args[1:] if isinstance(call.func, ast.Attribute) and call.func.attr == "log" else call.args
    keyword = next((k.value for k in call.keywords if k.arg == "msg"), None)
    first = args[0] if args else keyword
    if first is None:
        return ""
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if isinstance(first, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in first.values)
    return "<computed>"


def _warns(call: ast.Call) -> bool:
    """Whether a log.log(level, ...) call can log at warning or above: its level is a name or an expression that
    is not a plain DEBUG or INFO, which a sysadmin is never told of."""
    level = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "level"), None)
    if level is None:
        return False
    if isinstance(level, ast.IfExp):
        return _quiet(level.body) is False or _quiet(level.orelse) is False
    return _quiet(level) is False


def _quiet(level: ast.expr) -> bool:
    """Whether a level is plainly DEBUG or INFO, which a sysadmin is never told of."""
    name = level.attr if isinstance(level, ast.Attribute) else getattr(level, "id", "")
    return name in ("DEBUG", "INFO")


def _marked(call: ast.Call) -> bool:
    for keyword in call.keywords:
        if keyword.arg == "extra" and isinstance(keyword.value, ast.Dict):
            for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "problem":
                    return isinstance(value, ast.Constant) and value.value in problems.MARKS
    return False


def unmarked() -> list[str]:
    """Each warning or error log call in src/ with no problem mark, as `path: start of message`, sorted."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            leveled = node.func.attr == "log" and _warns(node)
            if (node.func.attr in LEVELS or leveled) and _logger(node.func.value) and not _marked(node):
                found.append(f"{path.relative_to(ROOT)}: {_message(node)[:NAMED]}")
    return sorted(found)


def test_no_change_adds_a_warning_or_an_error_with_no_mark():
    found = unmarked()
    if os.environ.get("HEALTH_MARKS_WRITE"):
        LISTED.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    listed = Counter(json.loads(LISTED.read_text(encoding="utf-8")))
    added = sorted((Counter(found) - listed).elements())
    gone = sorted((listed - Counter(found)).elements())
    assert not added, (
        "these log calls have no problem mark. Mark each with extra={'problem': 'setup'} or 'work' when it knows "
        f"its kind (docs/specs/system-health.md), or say why it is a defect: {added}"
    )
    # A call gone from src/ is no failure: a change that rewords or removes one outside its own paths would
    # otherwise edit this list beside every other change doing the same. HEALTH_MARKS_WRITE=1 tidies it.
    del gone


def test_a_marked_call_is_left_out():
    tree = ast.parse(
        'log.warning("x %s", y, extra={"problem": "setup"})\nlog.error("z")\n'
        'log.log(level, "w %s", t, extra={"problem": "work"})\nlog.log(level, "v")\nlog.log(logging.INFO, "u")'
    )
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    marked = {_message(c): _marked(c) for c in calls if c.func.attr in LEVELS or (c.func.attr == "log" and _warns(c))}
    assert marked == {"x %s": True, "z": False, "w %s": True, "v": False}


def _mark(call: ast.Call) -> str | None:
    """A call's mark: the kind its literal `extra` names, "" for none, or None when it is worked out at run time."""
    for keyword in call.keywords:
        if keyword.arg != "extra":
            continue
        if not isinstance(keyword.value, ast.Dict):
            return None
        for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
            if isinstance(key, ast.Constant) and key.value == "problem":
                return value.value if isinstance(value, ast.Constant) and value.value in problems.MARKS else None
    return ""


def mixed(source: str) -> list[str]:
    """The log lines of one file that can carry more than one mark: a mark worked out at run time, or one message
    logged under two marks. A problem is its logger, message and file, and its mark is its newest sighting's."""
    marks: dict[str, set[str | None]] = {}
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        leveled = node.func.attr == "log" and _warns(node)
        if (node.func.attr in LEVELS or leveled) and _logger(node.func.value):
            marks.setdefault(_message(node), set()).add(_mark(node))
    return sorted(message for message, found in marks.items() if None in found or len(found) > 1)


def test_one_log_line_carries_one_mark():
    """On 2026-12-06 production offered to fix a pattern across 26 tasks: the line that logged a task's ended
    status marked it work, except a failed one, and the unmarked sighting was the newest (VL-15275)."""
    found = {
        str(path.relative_to(ROOT)): lines
        for path in sorted(SRC.rglob("*.py"))
        if (lines := mixed(path.read_text(encoding="utf-8")))
    }
    assert not found, (
        "each of these messages is logged under more than one mark, or under one chosen at run time. Give each "
        f"mark its own log call with its own words, so each is its own problem: {found}"
    )


def test_a_mark_chosen_at_run_time_or_two_marks_on_one_message_is_mixed():
    assert mixed('log.error("a %s", x, extra=mark(kind))') == ["a %s"]
    assert mixed('log.error("a %s", x, extra={} if failed else {"problem": "work"})') == ["a %s"]
    assert mixed('log.error("a %s", x)\nlog.error("a %s", y, extra={"problem": "work"})') == ["a %s"]
    assert mixed('log.error("a %s", x)\nlog.warning("b %s", y, extra={"problem": "work"})') == []
