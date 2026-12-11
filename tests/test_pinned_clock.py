"""A test that pins a date gives it to every call that would otherwise read the clock.

A function in meta_harness whose `now` is a datetime that defaults to None reads the real clock when a call gives
it none (`now = now or datetime.now(UTC)`), or hands its `now` to a function that does. A test file that pins a
date at module level (`NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)`), or imports one from another test file,
builds its rows around that date. A call there that gives no `now` compares those rows with the real date, so the
test passes only while the real date is near the pinned one. On 2026-12-11 ten health store tests failed this way:
`store.ingest`, given no `now`, dropped events made a week before the real date.

This test finds such calls made through the function's module (`store.ingest(...)`) or by a name imported from it,
and fails the file that makes them. A call gives `now` by keyword, by position, or through *args or **kwargs. Not
counted: a function whose None means something other than the real clock (`rules.kind` then skips a check), and a
clock kept in seconds (`now: float | None`), which a pinned datetime does not stand for.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "meta_harness"
TESTS = ROOT / "tests"


def _dotted(node: ast.expr) -> str | None:
    """`store.ingest` for the expression store.ingest; None for anything but names and attributes."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (base := _dotted(node.value)):
        return f"{base}.{node.attr}"
    return None


def _imports(tree: ast.Module, package: str) -> dict[str, str]:
    """Each name the file binds by importing from meta_harness, with the dotted name it stands for. package is the
    file's own package, which a relative import starts from."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                base = ".".join(parts[: len(parts) - node.level + 1])
                source = f"{base}.{node.module}" if node.module else base
            else:
                source = node.module or ""
            for alias in node.names:
                if source.split(".")[0] == "meta_harness":
                    bound[alias.asname or alias.name] = f"{source}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "meta_harness":
                    local = alias.asname or alias.name.split(".")[0]
                    bound[local] = alias.name if alias.asname else local
    return bound


def _target(func: ast.expr, bound: dict[str, str], module: str | None = None) -> str | None:
    """The dotted name of the function a call calls, when an import or, in module, its own name says it."""
    name = _dotted(func)
    if name is None:
        return None
    head, _, rest = name.partition(".")
    if head in bound:
        return f"{bound[head]}.{rest}" if rest else bound[head]
    return f"{module}.{name}" if module and not rest else None


def _now_slot(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> int | None:
    """Where a call puts fn's `now` when it is a datetime that defaults to None: its position, or -1 when it is
    keyword-only. None when fn has no such `now`."""
    args = fn.args
    positional = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + [*args.defaults]
    pairs = [*zip(positional, defaults), *zip(args.kwonlyargs, args.kw_defaults)]
    for index, (arg, default) in enumerate(pairs):
        if arg.arg == "now":
            to_none = isinstance(default, ast.Constant) and default.value is None
            a_datetime = arg.annotation is not None and "datetime" in ast.unparse(arg.annotation)
            return (index if index < len(positional) else -1) if to_none and a_datetime else None
    return None


def _hands_on_now(call: ast.Call) -> bool:
    """Whether a call passes on the caller's own `now`."""
    given = [*call.args, *(k.value for k in call.keywords)]
    return any(isinstance(value, ast.Name) and value.id == "now" for value in given)


def clocked() -> dict[str, int]:
    """Every module-level function in meta_harness that reads the real clock when a call gives it no `now`, by
    dotted name, with where a call puts `now`: it calls datetime.now, or hands its `now` to a function that does."""
    slots: dict[str, int] = {}
    reads: set[str] = set()
    hands: dict[str, set[str | None]] = {}
    for path in SRC.rglob("*.py"):
        parts = path.relative_to(SRC.parent).with_suffix("").parts
        module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        bound = _imports(tree, ".".join(parts[:-1]))
        for fn in tree.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or (slot := _now_slot(fn)) is None:
                continue
            name = f"{module}.{fn.name}"
            slots[name] = slot
            calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call)]
            if any((_dotted(c.func) or "").endswith("datetime.now") for c in calls):
                reads.add(name)
            hands[name] = {_target(c.func, bound, module) for c in calls if _hands_on_now(c)}
    while more := {name for name, to in hands.items() if name not in reads and to & reads}:
        reads |= more
    return {name: slots[name] for name in reads}


def _a_pinned_date(value: ast.expr) -> bool:
    """Whether an expression builds a datetime from literals: datetime(2026, 12, 4, 12, tzinfo=UTC), perhaps with
    a timedelta added, or datetime.fromisoformat("2026-12-04T12:00:00+00:00")."""
    return any(
        isinstance(node, ast.Call)
        and (_dotted(node.func) or "").split(".")[-1] in ("datetime", "fromisoformat")
        and bool(node.args)
        and all(isinstance(arg, ast.Constant) for arg in node.args)
        for node in ast.walk(value)
    )


def _own_pins(tree: ast.Module) -> set[str]:
    """The names a test file binds to a pinned date at module level."""
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and _a_pinned_date(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found |= {t.id for t in targets if isinstance(t, ast.Name)}
    return found


def _imported_pins(path: Path, tree: ast.Module, pins: dict[Path, set[str]]) -> set[str]:
    """The pinned dates a test file imports from another test file, as `from .test_store import NOW`."""
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            folder = path.parent
            for _ in range(max(node.level - 1, 0)):
                folder = folder.parent
            relative = Path(*node.module.split(".")).with_suffix(".py")
            for source in (folder / relative, TESTS / relative):
                found |= {alias.asname or alias.name for alias in node.names if alias.name in pins.get(source, set())}
    return found


def calls_without_now(tree: ast.Module, clock: dict[str, int]) -> list[tuple[int, str]]:
    """The line and name of each call in a test file to a function in clock that gives it no `now`."""
    bound = _imports(tree, "")
    found = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        slot = clock.get(_target(call.func, bound) or "")
        if slot is None:
            continue
        given = any(k.arg in ("now", None) for k in call.keywords) or any(
            isinstance(arg, ast.Starred) for arg in call.args
        )
        if not given and not 0 <= slot < len(call.args):
            found.append((call.lineno, _dotted(call.func) or ""))
    return sorted(found)


def test_a_test_that_pins_a_date_gives_it_to_every_call_that_would_read_the_clock():
    clock = clocked()
    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in TESTS.rglob("*.py")}
    pins = {path: _own_pins(tree) for path, tree in trees.items()}
    found = [
        f"{path.relative_to(ROOT)}:{line} {name}(...)"
        for path, tree in sorted(trees.items())
        if pins[path] or _imported_pins(path, tree, pins)
        for line, name in calls_without_now(tree, clock)
    ]
    assert not found, f"give each call the test's pinned date as now, or it reads the real clock: {found}"


def test_the_scan_knows_which_functions_read_the_clock_and_which_calls_give_none():
    clock = clocked()
    assert clock["meta_harness.health.store.ingest"] == 2
    # One that hands its `now` to a function that reads the clock reads it too.
    assert "meta_harness.tasks.spend.goal_spent" in clock
    # A None that means "no check" reads no clock, and a clock in seconds is not a pinned datetime's.
    assert "meta_harness.health.rules.kind" not in clock and "meta_harness.outside.health" not in clock
    tree = ast.parse(
        "from meta_harness.health import store\n"
        "from meta_harness.health.store import ingest\n"
        "store.ingest(conn, events)\n"
        "store.ingest(conn, events, NOW)\n"
        "store.ingest(conn, events, now=NOW)\n"
        "store.ingest(conn, events, **given)\n"
        "ingest(conn, events)\n"
    )
    assert calls_without_now(tree, clock) == [(3, "store.ingest"), (7, "ingest")]
