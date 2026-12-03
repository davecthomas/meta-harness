"""No new code may send log text to people or decide from a reason's words (docs/technical-design.md, What Muxxy says).

Four kinds of case are found in src/meta_harness, read from the source:

    slice     a reason, a detail or an error's text cut at a number of characters: `str(err)[:500]`
    class     an exception's class name in text that is not a log line: `f"{type(err).__name__}: {err}"`
    words     a decision made by matching a reason's words: a regular expression, `startswith` or `in`
    phrase    a string that predicts an outcome or promises a time without naming one (said.REFUSED)

tests/said_rules_cases.json lists the cases there were on the day this test landed. A case is matched by its
file, its kind and its code, never its line, as deploy/type_ratchet.py matches a type error. So a case the list
lacks fails, even in a change that removes another, and a listed case that is gone fails until its line is
deleted: the list only shrinks. Nothing is added to it. Fix a new case:

    slice     keep the whole text; `said.say` shortens it for a reader, at a sentence's end
    class     say what could not be done and what to do next; the log line keeps the class name
    words     record the cause as a fact where the stop happens, and read that
    phrase    say what happens and when, as a time

`failures.from_words` is the one place that may match words, for records written before causes were recorded.

    uv run python tests/test_said_rules.py     rewrites the list, to delete the lines of cases that are gone
"""

import ast
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "meta_harness"
LISTED = Path(__file__).with_name("said_rules_cases.json")

sys.path.insert(0, str(ROOT / "src"))
from meta_harness import said  # noqa: E402

# The names a recorded reason goes by, where code reads one. A variable set from one of these is one too, and so
# is a `str` argument called `held` (`_reasons_in`): `held` alone also names lists of tasks and of paths.
REASONS = frozenset({"reason", "status_reason", "held_reason", "refused_reason"})
HELD = "held"
# The names of text written for the log that a slice cuts short.
CUT = ("reason", "detail", "error", "why")
# A slice shorter than this takes a date or a first letter, not a reason.
SHORT = 100
LOG_METHODS = frozenset({"debug", "info", "warning", "error", "exception", "critical", "log"})
MATCHERS = frozenset({"search", "match", "fullmatch", "findall", "finditer", "sub"})
# The one function that may match a reason's words, by its file and name.
EXEMPT = ("supervisor/failures.py", "from_words")

# Where the refused phrases themselves are written down: the one list, and the pattern for the phrase that passes.
THE_LIST = ("said.py", ("REFUSED", "_CONDITION"))

Case = tuple[str, str, str]


def _name(node: ast.AST) -> str:
    """What an expression is called where it is read: a variable, an attribute, or the key of a lookup."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return str(node.slice.value)
    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "get" and node.args:
        first = node.args[0]
        return str(first.value) if isinstance(first, ast.Constant) else ""
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "str" and node.args:
        return _name(node.args[0])
    if isinstance(node, ast.BoolOp):
        return next((name for name in map(_name, node.values) if name), "")
    return ""


def _is_log(call: ast.Call) -> bool:
    """Whether a call writes a log line: `log.error(...)`, `activity.logger.info(...)`."""
    func = call.func
    return isinstance(func, ast.Attribute) and func.attr in LOG_METHODS and "log" in ast.unparse(func.value).lower()


def _is_cut(node: ast.Subscript) -> bool:
    """Whether a slice cuts text written for the log at a literal number of characters, 100 or more: a shorter
    one takes a date or a first letter. A cap held in a named constant is not one: that is how the one cap for
    a payload's size is written. A title cut to its tracker's limit is not one either: an f-string counts only
    when it holds an error, a reason, a detail or a cause."""
    cut = node.slice
    if not (isinstance(cut, ast.Slice) and cut.lower is None and cut.step is None):
        return False
    if not (isinstance(cut.upper, ast.Constant) and isinstance(cut.upper.value, int) and cut.upper.value >= SHORT):
        return False
    value = node.value
    if isinstance(value, ast.JoinedStr):
        held = " ".join(ast.unparse(part) for part in value.values if isinstance(part, ast.FormattedValue)).lower()
        return any(word in held for word in (*CUT, "err", "cause"))
    if isinstance(value, ast.Call) and getattr(value.func, "id", "") == "str":
        return True
    return any(word in _name(value).lower() for word in CUT) or _name(value) == "text"


def _is_class_name(node: ast.AST) -> bool:
    """`type(x).__name__`."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "__name__"
        and isinstance(node.value, ast.Call)
        and getattr(node.value.func, "id", "") == "type"
    )


def _reasons_in(function: ast.FunctionDef | ast.AsyncFunctionDef) -> frozenset[str]:
    """The names that hold a recorded reason inside one function: a `str` argument called `held`, and every
    variable set from a reason."""
    known = set(REASONS)
    for arg in (*function.args.args, *function.args.kwonlyargs):
        if arg.arg == HELD and arg.annotation is not None and ast.unparse(arg.annotation) in ("str", "str | None"):
            known.add(arg.arg)
    grew = True
    while grew:
        grew = False
        for node in ast.walk(function):
            if isinstance(node, ast.Assign) and _name(node.value) in known:
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id not in known:
                        known.add(target.id)
                        grew = True
    return frozenset(known)


def _matches_words(node: ast.AST, reasons: frozenset[str] = REASONS) -> bool:
    """Whether an expression decides by a reason's words."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr in ("startswith", "endswith") and _name(node.func.value) in reasons:
            return True
        if node.func.attr in MATCHERS and any(_name(arg) in reasons for arg in node.args):
            return True
    if isinstance(node, ast.Compare) and any(isinstance(op, ast.In | ast.NotIn) for op in node.ops):
        return any(_name(right) in reasons for right in node.comparators)
    return False


def cases(source: str, path: str) -> list[Case]:
    """Every case in one file's source, as (path, kind, code)."""
    tree = ast.parse(source)
    found: list[Case] = []
    docstrings = {
        id(body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and (body := node.body)
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    }

    def visit(node: ast.AST, logged: bool, exempt: bool, in_text: bool, reasons: frozenset[str]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            exempt = exempt or (path.endswith(EXEMPT[0]) and node.name == EXEMPT[1])
            reasons = _reasons_in(node)
        if isinstance(node, ast.Call) and _is_log(node):
            logged = True
        if path == THE_LIST[0] and isinstance(node, ast.Assign) and _name(node.targets[0]) in THE_LIST[1]:
            return
        if not logged:
            if isinstance(node, ast.Subscript) and _is_cut(node):
                found.append((path, "slice", ast.unparse(node)))
            if _is_class_name(node):
                found.append((path, "class", ast.unparse(node)))
            whole = isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and not in_text)
            if whole and id(node) not in docstrings:
                text = _literal(node)
                for phrase in said.refused(text):
                    found.append((path, "phrase", f"{phrase}: {' '.join(text.split())[:120]}"))
        if not exempt and _matches_words(node, reasons):
            found.append((path, "words", ast.unparse(node)))
        for child in ast.iter_child_nodes(node):
            visit(child, logged, exempt, in_text or isinstance(node, ast.JoinedStr), reasons)

    visit(tree, False, False, False, REASONS)
    return found


def _literal(node: ast.AST) -> str:
    """The words of a string literal, with a mark where an f-string puts a value."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else ""
    return "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)  # type: ignore[attr-defined]


def found_now() -> Counter[Case]:
    """Every case in src/meta_harness today."""
    every: Counter[Case] = Counter()
    for file in sorted(SRC.rglob("*.py")):
        every.update(cases(file.read_text(), file.relative_to(SRC).as_posix()))
    return every


def listed() -> Counter[Case]:
    """The cases the list holds."""
    held = json.loads(LISTED.read_text())
    return Counter(
        (path, kind, code) for path, kinds in held.items() for kind, codes in kinds.items() for code in codes
    )


def _written(every: Counter[Case]) -> str:
    out: dict[str, dict[str, list[str]]] = {}
    for path, kind, code in sorted(every.elements()):
        out.setdefault(path, {}).setdefault(kind, []).append(code)
    return json.dumps(out, indent=1, ensure_ascii=False) + "\n"


def _lines(some: Counter[Case]) -> str:
    return "\n".join(f"  {path}: {kind}: {code}" for path, kind, code in sorted(some.elements()))


def test_no_new_case_sends_log_text_to_people_or_decides_from_words():
    new = found_now() - listed()
    assert not new, f"new cases (this file's docstring says how to fix each kind):\n{_lines(new)}"


def test_a_case_that_is_gone_leaves_the_list():
    gone = listed() - found_now()
    assert not gone, f"fixed, so delete from tests/said_rules_cases.json:\n{_lines(gone)}"


# --- the finder itself ---

PATH = "planner/sample.py"


def _kinds(source: str, path: str = PATH) -> list[str]:
    return [kind for _, kind, _ in cases(source, path)]


def test_a_cut_reason_is_a_case_and_a_named_cap_or_a_hash_is_not():
    assert _kinds("status(str(err)[:500])") == ["slice"]
    assert _kinds("status(result.outcome_reason[:500])") == ["slice"]
    assert _kinds("status(f'stopped: {err}'[:240])") == ["slice"]
    assert _kinds("status(detail[:MOST])") == []
    assert _kinds("head = sha[:12]") == []
    assert _kinds("day = str(event.get('time_utc') or '')[:10]") == []
    assert _kinds("title = f'Plan: {goal_title}'[:300]") == []
    assert _kinds("log.info('cut %s', str(err)[:500])") == []


def test_a_class_name_in_text_is_a_case_and_in_a_log_line_is_not():
    assert _kinds("why = f'{type(err).__name__}: {err}'") == ["class"]
    assert _kinds("raise Problem(type(err).__name__)") == ["class"]
    assert _kinds("log.error('failed: %s: %s', type(err).__name__, err)") == []
    assert _kinds("activity.logger.warning(f'{type(err).__name__}')") == []


def test_matching_a_reasons_words_is_a_case_except_in_the_one_function_that_may():
    assert _kinds("if ACCESS in held_reason: pass") == ["words"]
    assert _kinds("def f(link):\n    held = str(link.get('held_reason') or '')\n    return held.startswith(LARGE)") == [
        "words"
    ]
    assert _kinds("def f(ref: str, held: str):\n    return held.startswith(LARGE)") == ["words"]
    assert _kinds("def f(held: dict):\n    return ref in held") == []
    assert _kinds("if PATTERN.search(task['status_reason']): pass") == ["words"]
    assert _kinds("if re.search('x', link.get('refused_reason') or ''): pass") == ["words"]
    assert _kinds("for ref in held: pass") == []
    assert _kinds("if name.startswith('a'): pass") == []
    inside = "def from_words(reason):\n    return PATTERN.search(reason)"
    assert _kinds(inside, "supervisor/failures.py") == []
    assert _kinds(inside, "supervisor/rules.py") == ["words"]


def test_a_refused_phrase_is_a_case_in_a_string_and_not_in_a_docstring_or_a_log_line():
    assert _kinds("says = 'Muxxy retries it shortly.'") == ["phrase"]
    assert _kinds("says = f'{name} starts in a moment.'") == ["phrase"]
    assert _kinds("says = 'Muxxy starts it as soon as there is room.'") == []
    assert _kinds('def f():\n    """It reads it again shortly."""') == []
    assert _kinds("log.info('trying again shortly')") == []
    assert _kinds("REFUSED = ('shortly', 'soon')", "said.py") == []
    assert _kinds("REFUSED = ('shortly', 'soon')") == ["phrase", "phrase"]


def test_adding_a_case_fails_even_when_another_is_removed():
    before = Counter(cases("a = str(err)[:500]\nb = reason.startswith(LARGE)", PATH))
    after = Counter(cases("a = str(err)\nb = reason.startswith(LARGE)\nc = ACCESS in reason", PATH))
    assert len(after) == len(before)
    assert after - before, "the new case shows, though the count did not rise"
    assert before - after, "and the removed one must leave the list"


if __name__ == "__main__":
    LISTED.write_text(_written(found_now()))
    print(f"wrote {LISTED.relative_to(ROOT)}: {sum(found_now().values())} cases")
