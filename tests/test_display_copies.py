"""Every number, amount, percent, date and time a person reads in text the services write comes from display.py
(docs/technical-design.md, Numbers, money and dates). This test walks src/meta_harness and fails on a copy: code that
writes one of those values for people by itself, which would read one way here and another way there.

What counts as a copy:
- "$" written right before a value: in an f-string, joined with +, or in a str.format or % template; and "%"
  written right after one, unless "%" is on both sides, as in a LIKE pattern.
- A format spec that groups thousands (","), writes a percent or a date ("%"), or sets decimal places (".2f") in a
  sentence. A value alone, f"{amount:.2f}", is a value turned into text for a stored document or an API answer,
  which keeps its plain form; a value with words around it is a sentence. Grouping, a percent and a date pattern
  are never a plain form, so they count alone too.
- A call to strftime, and .isoformat() inside an f-string: a date written into a sentence.

What is machine output, and so never a copy: display.py itself, the arguments of a log call (a log line keeps plain
values, and System health knows a message by its words) and of print (a service's stdout is its log), the values
prompts.render fills a prompt with (text for a model), and the modules in MACHINE_OUTPUT.

It needs no database.
"""

import ast
import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
DISPLAY = Path("display.py")
# Modules whose every line is machine output, each with why. Paths are from src/meta_harness.
MACHINE_OUTPUT: tuple[tuple[Path, str], ...] = (
    (Path("run_service/starter.py"), "a developer's tool that starts one run and prints its raw progress"),
    (Path("run_service/tasks.py"), "a developer's tool that lists the RunTask workflows as Temporal holds them"),
    (Path("run_service/fake_gateway.py"), "the fake HTTP Gateway of the end-to-end check, which no person reads"),
)
# The methods a log call is made with, on a receiver whose name says it logs (log, _log, logger, workflow.logger).
LOG_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "log"})


def _spec(value: ast.FormattedValue) -> str:
    """A formatted value's format spec as written, with any nested value as {}."""
    if value.format_spec is None:
        return ""
    parts = value.format_spec.values if isinstance(value.format_spec, ast.JoinedStr) else [value.format_spec]
    return "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in parts)


def _never_plain(spec: str) -> bool:
    """A spec no stored value or API answer is written with: grouping, a percent or a date pattern."""
    return "," in spec or "_" in spec or "%" in spec


# A spec that sets a number's decimal places, such as .2f or >8.1e. A precision with no number type, as in .50,
# cuts a string to length instead.
PLACES = re.compile(r"\.\d+[eEfFgGn%]$")


def _places(spec: str) -> bool:
    """A spec that sets a number's decimal places."""
    return bool(PLACES.search(spec))


def _names(node: ast.expr) -> str:
    """The dotted name of a call's receiver, such as workflow.logger; "" when it is not a plain name."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _names(node.value)
        return f"{inner}.{node.attr}" if inner else node.attr
    return ""


def _machine_call(call: ast.Call) -> bool:
    """A call whose arguments are machine output: a log call, print, or the rendering of a prompt."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "print"
    if isinstance(func, ast.Attribute):
        receiver = _names(func.value).rsplit(".", 1)[-1].lower()
        if func.attr in LOG_METHODS and "log" in receiver:
            return True
        return func.attr == "render" and receiver == "prompts"
    return False


# A % conversion that sets decimal places, such as %.2f or %5.1f, and a percent sign written by hand (%%).
PLACES_CONVERSION = re.compile(r"%[-+ #0]*\d*\.\d+[eEfFgG]|%%")


def _template_copies(text: str) -> Iterator[str]:
    """Copies in a str.format or % template: "$" before a field, a field that groups, sets places or writes a date,
    or a % conversion that sets places or writes a percent sign."""
    if "${" in text or "$%" in text:
        yield '"$" before a value in a template'
    for field in (part.partition("}")[0] for part in text.split("{")[1:]):
        _, colon, spec = field.partition(":")
        if colon and (_never_plain(spec) or _places(spec)):
            yield f"the format spec {spec!r} in a template"
    for found in PLACES_CONVERSION.finditer(text):
        yield f"the conversion {found.group()!r} in a template"


class Copies(ast.NodeVisitor):
    """Finds each copy in one module, as (line, what)."""

    def __init__(self) -> None:
        self.found: list[tuple[int, str]] = []

    def _add(self, node: ast.AST, what: str) -> None:
        self.found.append((getattr(node, "lineno", 0), what))

    def visit_Call(self, node: ast.Call) -> None:
        if _machine_call(node):
            self.visit(node.func)
            return
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "strftime":
            self._add(node, "strftime writes a date")
        if isinstance(func, ast.Attribute) and func.attr == "format" and isinstance(func.value, ast.Constant):
            if isinstance(func.value.value, str):
                for what in _template_copies(func.value.value):
                    self._add(node, what)
        if isinstance(func, ast.Name) and func.id == "format" and len(node.args) == 2:
            spec = node.args[1]
            if isinstance(spec, ast.Constant) and isinstance(spec.value, str) and _never_plain(spec.value):
                self._add(node, f"format() with the spec {spec.value!r}")
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        left = node.left
        if isinstance(left, ast.Constant) and isinstance(left.value, str):
            if isinstance(node.op, ast.Add) and left.value.endswith("$") and not isinstance(node.right, ast.Constant):
                self._add(node, '"$" joined before a value')
            if isinstance(node.op, ast.Mod):
                for what in _template_copies(left.value):
                    self._add(node, what)
        self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        values = node.values
        words = any(isinstance(part, ast.Constant) and part.value.strip() for part in values)
        for i, part in enumerate(values):
            if not isinstance(part, ast.FormattedValue):
                continue
            before = values[i - 1] if i else None
            after = values[i + 1] if i + 1 < len(values) else None
            if isinstance(before, ast.Constant) and isinstance(before.value, str) and before.value.endswith("$"):
                self._add(part, '"$" written before a value')
            # A value with "%" on both sides is a LIKE pattern, "%text%", not a percent.
            like = isinstance(before, ast.Constant) and isinstance(before.value, str) and before.value.endswith("%")
            if isinstance(after, ast.Constant) and isinstance(after.value, str) and after.value.startswith("%"):
                if not like:
                    self._add(part, '"%" written after a value')
            spec = _spec(part)
            if _never_plain(spec) or (words and _places(spec)):
                self._add(part, f"the format spec {spec!r}")
            for inner in ast.walk(part.value):
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute):
                    if inner.func.attr == "isoformat":
                        self._add(inner, ".isoformat() written into a sentence")
        self.generic_visit(node)


def copies(source: str) -> list[tuple[int, str]]:
    """Each copy in a module's source, as (line, what), in line order."""
    finder = Copies()
    finder.visit(ast.parse(source))
    return sorted(finder.found)


def _modules() -> Iterator[Path]:
    machine = {path for path, _ in MACHINE_OUTPUT}
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT)
        if relative != DISPLAY and relative not in machine:
            yield relative


def test_no_module_writes_a_number_money_or_a_date_for_people_by_itself():
    found = [
        f"src/meta_harness/{path}:{line}: {what}"
        for path in _modules()
        for line, what in copies((ROOT / path).read_text())
    ]
    assert not found, (
        "These write a number, an amount, a percent or a date for people by themselves. Write each with display.py "
        "(money, money_small, money_whole, number, percent, date, time, date_time, day, ago, duration). A log line, "
        "a stored value or an API answer keeps the plain value:\n" + "\n".join(found)
    )


def test_each_machine_output_module_is_there():
    assert all((ROOT / path).is_file() for path, _ in MACHINE_OUTPUT), "a module listed as machine output is gone"


def test_a_copy_is_found_wherever_it_is_written():
    sample = """
def sentence(spent, most, at, share, chars):
    a = f"spent ${spent} of {most}"
    b = f"the task has {spent:.2f} left"
    c = f"{chars:,} characters"
    d = f"{share:.0%}"
    e = at.strftime("%Y-%m-%d")
    f = f"resets at {at.isoformat()}"
    g = "$" + str(spent)
    h = "spent ${:.2f}".format(spent)
    i = "spent %.2f" % spent
    j = format(chars, ",")
    k = f"checks again at {at:%H:%M} UTC"
    m = f"{share}% of its budget"
    n = "%d%% done" % share
"""
    assert [line for line, _ in copies(sample)] == [3, 4, 5, 6, 7, 8, 9, 10, 10, 11, 12, 13, 14, 15]


def test_machine_output_is_no_copy():
    sample = """
import logging
log = logging.getLogger(__name__)

def plain(spent, at, chars):
    log.warning("spent $%s at %s", f"{spent:.2f}", at.isoformat())
    workflow.logger.info("routed%s", f", confidence {spent:.2f}")
    print(f"grant spent ${spent}", flush=True)
    stored = {"spent_usd": f"{spent:.2f}", "at": at.isoformat()}
    prompt = prompts.render("cut", chars=f"{chars:,}")
    shown = display.money(spent)
    like = f"%{chars}%"
    return stored, prompt, shown, like
"""
    assert copies(sample) == []
