"""Every warning and error a service logs says what it means (VL-15200, VL-15329).

System health decides from that meaning whether a problem is a defect Muxxy files and fixes, a failure of another
system it waits out, a setting, a task's own failure, or a person's refused request (problems.MARKS,
health/rules.py). Only the code that logs a line knows which, so each warning and error log call says so,
`extra={"problem": "outside"}`, and a call with no mark fails here. EXEMPT names the calls whose mark is the error
they carry (errors.problem_of), with why.
"""

import ast
from pathlib import Path

from meta_harness import problems

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "meta_harness"
# The calls marked by the error of the family they carry, whatever its kind: the API edge's log of the error it
# answered with, the run service's log of an activity that a family error stopped, and the check of a tracker's
# sign-in, where the tracker's error says whether it refused the sign-in (a setting) or did not answer.
EXEMPT = {
    "src/meta_harness/errors.py: %s %s answered %s: %s",
    "src/meta_harness/run_service/errors_interceptor.py: Activity %s for %s stopped on try %s, since %s: %s: %s",
    "src/meta_harness/trackers/accounts.py: Muxxy could not check its %s sign-in: %s",
    "src/meta_harness/trackers/accounts.py: Muxxy couldn't check its %s sign-in in %s: %s",
}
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


def test_every_warning_and_error_says_what_it_means():
    found = [call for call in unmarked() if call not in EXEMPT]
    assert not found, (
        "these log calls say nothing of what their problem means, so System health cannot tell whether Muxxy's code "
        "is at fault. Mark each with extra={'problem': ...}: defect, outside, setup, work or person "
        f"(problems.MARKS, docs/technical-design.md): {found}"
    )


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


# What a task's own state is logged with. System health lists Muxxy's own errors: a task that stopped stuck,
# failed, ended with its review unresolved or waits for budget shows on its page and in what needs the operator.
TASK_STATE = {
    "task %s: %s, so the supervisor %s",
    "%s ended review_unresolved: %s",
    "%s failed: %s",
    "%s ended %s: %s",
    "%s is held for budget before %s: %s",
    "%s: goal %s has room for %d of %d parallel runs",
    "%s is held for budget before its parallel runs: %s",
    "task %s failed (was %s): %s",
    "task %s is %s (was %s): %s",
    "task %s is held for budget: %s",
}
QUIET = ("info", "debug")


def loud_task_states() -> list[str]:
    """Each log call in src/ that says a task's state at WARNING or above, or with a problem mark."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _logger(node.func.value)):
                continue
            if _message(node) in TASK_STATE and (node.func.attr not in QUIET or _mark(node) != ""):
                found.append(f"{path.relative_to(ROOT)}: {_message(node)}")
    return sorted(found)


def test_a_tasks_state_is_logged_at_info_with_no_problem_mark():
    found = loud_task_states()
    assert not found, (
        "these log calls say a task's own state as a warning, an error or a problem, so System health would list a "
        "stuck, failed or budget-held task as Muxxy's fault. Log each at INFO with no extra: the task's page and "
        f"the list of what needs the operator say it: {found}"
    )


def test_each_task_state_line_is_still_logged():
    """A line that is renamed or removed leaves the list above guarding nothing."""
    said = {
        _message(node)
        for path in SRC.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _logger(node.func.value)
    }
    assert TASK_STATE <= said, sorted(TASK_STATE - said)


def _place(call: ast.Call) -> ast.expr | None:
    """What a call's literal `extra` names as `fix_at`, or None when it names none."""
    for keyword in call.keywords:
        if keyword.arg == "extra" and isinstance(keyword.value, ast.Dict):
            for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "fix_at":
                    return value
    return None


def _setup_calls() -> list[tuple[str, ast.Call]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _logger(node.func.value):
                if _mark(node) == "setup":
                    found.append((f"{path.relative_to(ROOT)}: {_message(node)[:NAMED]}", node))
    return found


def test_every_setup_mark_names_where_it_is_fixed():
    """On 2026-12-10 seven of production's 13 open setup cards offered Open logs alone: their log calls said a
    sysadmin fixes a setting and not where."""
    found = [name for name, call in _setup_calls() if _place(call) is None]
    assert not found, (
        "these log calls say a sysadmin fixes a setting and name no place, so the Health card has no button that "
        "fixes it. Name the place in the same extra, as fix_at: config:<kind>, users, github_app, "
        "environment:<NAME> or an https page (problems.FIX_AT). A line with no place a sysadmin can go is no setup "
        f"problem: mark it defect, outside or work: {found}"
    )


def test_a_place_written_out_is_one_the_card_can_use():
    from meta_harness.config import kinds

    wrong = []
    for name, call in _setup_calls():
        place = _place(call)
        if not (isinstance(place, ast.Constant) and isinstance(place.value, str)):
            continue
        if not problems.FIX_AT.match(place.value):
            wrong.append(f"{name}: {place.value} is not a place (problems.FIX_AT)")
        elif place.value.startswith("config:") and place.value[len("config:") :].split(".", 1)[0] not in kinds.KINDS:
            wrong.append(f"{name}: {place.value} names no configuration kind")
    assert not wrong, wrong


def test_a_setup_call_with_no_place_is_found():
    tree = ast.parse(
        'log.warning("a %s", x, extra={"problem": "setup"})\n'
        'log.warning("b %s", x, extra={"problem": "setup", "fix_at": "config:trackers"})\n'
        'log.warning("c %s", x, extra={"problem": "setup", "fix_at": err.fix_at})\n'
        'log.warning("d %s", x, extra={"problem": "defect"})'
    )
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _logger(n.func.value)]
    assert {_message(c): _place(c) is None for c in calls if _mark(c) == "setup"} == {
        "a %s": True,
        "b %s": False,
        "c %s": False,
    }
