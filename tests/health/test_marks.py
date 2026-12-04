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
    if not call.args:
        return ""
    first = call.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if isinstance(first, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in first.values)
    return "<computed>"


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
            if node.func.attr in LEVELS and _logger(node.func.value) and not _marked(node):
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
    tree = ast.parse('log.warning("x %s", y, extra={"problem": "setup"})\nlog.error("z")')
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    marked = {_message(c): _marked(c) for c in calls if c.func.attr in LEVELS}
    assert marked == {"x %s": True, "z": False}
