"""Each write of a field that pages and passes act on sends the event that announces it, and the planner's watch finds
a change that sent none (events/announced.py).

The first half reads the source: a function that writes an announced field is named beside the field, and either takes
`changed` (planner/link_changes.py), which its caller records, or is named here with what says its change. The lists
only get shorter."""

import ast
import re
from functools import cache
from pathlib import Path


from meta_harness.events.announced import FIELDS, LINK, TASK

SRC = Path(__file__).resolve().parents[2] / "src" / "meta_harness"

# A function that writes an announced field of an issue's link and takes no `changed`, with what says its change.
SAID_ANOTHER_WAY = {
    "planner/plan_holds.py:_lift": "plan_holds.record sends issue_released for each hold it returns as lifted",
    "planner/store.py:_add_ref": "add_refs, its one caller, notes what it changed",
    "planner/store.py:_plan_row": "each plan_ function that calls it notes what it changed",
    "planner/store.py:close_link": "sweep._closed sends issue_closed, once for each close",
    "planner/store.py:mark_removed": "membership.leave sends issue_dropped through membership.left",
    "planner/store.py:move_link": "the goal that takes the issue sends issue_added",
    "planner/store.py:plan_leave_out": "planning.settle sends issue_dropped through membership.left",
    "planner/store.py:run_anyway": "sizing_api and aside_api send issue_released",
    "planner/store.py:update": "it answers the refs it dropped, and service.change_with sends issue_dropped for each",
}
# A call that hands no `changed` to a function that takes it, as file:function calls module.function, with what says its
# change.
SENDS_IT_ANOTHER_WAY = {
    "planner/goals.py:make calls store.add_refs": "goals.announce sends issue_added for each issue of a new goal",
    "planner/start_after.py:claim calls store.add_refs": "service.claim_waited sends issue_added for each it returns",
}

TABLES: dict[str, list[str]] = {}
for _field in FIELDS:
    TABLES.setdefault(_field.table, []).append(_field.column)
_WRITE = re.compile(r"\b(UPDATE|INSERT\s+INTO|DELETE\s+FROM)\s+(" + "|".join(map(re.escape, TABLES)) + r")\b(.*)", re.S)


def _set(sql: str) -> list[str]:
    """The columns a statement's SET names, `{}` for a list the code builds. What stands in parentheses is a value."""
    flat, depth = "", 0
    for letter in sql:
        depth -= letter == ")"
        flat += letter if depth <= 0 else ""
        depth += letter == "("
    found = re.search(r"\bSET\b(.*?)(?:\bWHERE\b|\bFROM\b|\bRETURNING\b|$)", flat, re.S)
    return [part.split("=")[0].strip() for part in found[1].split(",")] if found else []


def _written(sql: str) -> set[tuple[str, str]]:
    """Each announced field, as (table, column), that the statement writes. A SET the code builds may write any of
    them, and deleting an issue's link takes the issue out of its goal."""
    found = _WRITE.search(sql)
    if not found:
        return set()
    verb, table, rest = found[1].split()[0], found[2], found[3]
    if verb == "DELETE":
        named = ["dropped"] if table == LINK else ["status"]
    elif verb == "INSERT":
        columns = re.search(r"\((.*?)\)", rest, re.S)
        named = [name.strip() for name in columns[1].split(",")] if columns else []
        named += _set(rest.partition("ON CONFLICT")[2])
    else:
        named = _set(rest)
    built = any(name.startswith("{}") for name in named)
    return {(table, column) for column in TABLES[table] if built or column in named}


@cache
def _sources() -> list[tuple[str, ast.AST]]:
    return [(path.relative_to(SRC).as_posix(), ast.parse(path.read_text())) for path in sorted(SRC.rglob("*.py"))]


def _writers(file: str, tree: ast.AST) -> set[tuple[str, tuple[str, str]]]:
    """Each function of the file that writes an announced field, as (file:function, (table, column))."""
    found = set()

    def walk(node: ast.AST, function: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.JoinedStr):
            sql = "".join(str(part.value) if isinstance(part, ast.Constant) else "{}" for part in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            sql = node.value
        else:
            for child in ast.iter_child_nodes(node):
                walk(child, function)
            return
        found.update((f"{file}:{function}", field) for field in _written(sql))

    walk(tree, "")
    return found


def _takers(file: str, tree: ast.AST) -> set[str]:
    """Each function of the file that takes `changed`, as module.function."""
    return {
        f"{Path(file).stem}.{node.name}"
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(
            arg.arg == "changed" and arg.annotation is not None and "link_changes.Change" in ast.unparse(arg.annotation)
            for arg in node.args.args
        )
    }


def _calls_without(file: str, tree: ast.AST, takers: set[str]) -> set[str]:
    """Each call of one of `takers` that hands it no `changed`, itself or through asyncio.to_thread."""
    found = set()
    module = Path(file).stem

    def named(node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return f"{module}.{node.id}"
        if isinstance(node, ast.Attribute):
            owner = node.value
            return f"{getattr(owner, 'attr', getattr(owner, 'id', ''))}.{node.attr}"
        return ""

    def walk(node: ast.AST, function: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.Call):
            called = named(node.func)
            if called == "asyncio.to_thread" and node.args:
                called = named(node.args[0])
            handed = [*node.args, *(each.value for each in node.keywords)]
            if called in takers and not any(isinstance(each, ast.Name) and each.id == "changed" for each in handed):
                found.add(f"{file}:{function} calls {called}")
        for child in ast.iter_child_nodes(node):
            walk(child, function)

    walk(tree, "")
    return found


def test_only_the_functions_the_table_names_write_an_announced_field():
    named = {(writer, (field.table, field.column)) for field in FIELDS for writer in field.writers}
    found = {each for file, tree in _sources() for each in _writers(file, tree)}
    assert found - named == set(), (
        "these write a field that pages and passes act on, and events/announced.py does not name them. Send the "
        "field's event once the write is saved (planner/link_changes.py does it for an issue's link), then name them"
    )
    assert named - found == set(), "events/announced.py names these, and they no longer write the field"


def test_each_writer_of_an_issues_link_says_what_it_changed():
    takers = {taker for file, tree in _sources() for taker in _takers(file, tree)}
    links = {writer for field in FIELDS if field.table == LINK for writer in field.writers}
    # undo_split._record notes its write in its own list and records it.
    silent = {w for w in links if f"{Path(w.split(':')[0]).stem}.{w.split(':')[1]}" not in takers}
    assert silent - set(SAID_ANOTHER_WAY) == {"planner/undo_split.py:_record"}
    assert set(SAID_ANOTHER_WAY) - silent == set(), "these take `changed` now: take them off the list"


def test_each_caller_records_what_the_writer_changed():
    sources = _sources()
    takers = {taker for file, tree in sources for taker in _takers(file, tree)}
    found = {each for file, tree in sources for each in _calls_without(file, tree, takers)}
    listed = SENDS_IT_ANOTHER_WAY
    assert found - set(listed) == set(), (
        "these write an issue's link and drop what changed, so no event says it. Pass `changed`, and hand it to "
        "link_changes.record once the write is saved"
    )
    assert set(listed) - found == set(), "these pass `changed` now: take them off the list"


def test_a_new_function_that_writes_a_field_and_sends_nothing_is_found():
    source = '''
def quiet(conn, ref, more):
    """UPDATE planner.issue_link says nothing here."""
    conn.execute("UPDATE planner.issue_link SET title = %s, held_kind = 'size' " "WHERE ref = %s", (ref,))
    conn.execute(f"UPDATE tasks.task SET {more} WHERE id = %s", (ref,))
    conn.execute("UPDATE planner.goal SET title = (SELECT status FROM x) WHERE status = 'met'")
    store.set_link_state(conn, ref, "closed")
    store.set_link_state(conn, ref, "closed", changed)
'''
    tree = ast.parse(source)
    assert _writers("planner/new.py", tree) == {
        ("planner/new.py:quiet", (LINK, "held_kind")),
        ("planner/new.py:quiet", (TASK, "status")),
    }
    assert _calls_without("planner/new.py", tree, {"store.set_link_state"}) == {
        "planner/new.py:quiet calls store.set_link_state"
    }
