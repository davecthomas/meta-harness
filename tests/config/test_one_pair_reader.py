"""One module reads and writes a harness pair, harness:<profile>/<engine>:<model>: config/ai_models.py, with `split`
and `pairs`. The page speaks bare model names and the server owns pairs, so a second reader is a second place where a
profile can leak into what people see, or where a tier's one profile can be lost."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCANNED = ("src/meta_harness", "deploy")
# The one module that may hold the prefix a pair starts with.
OWNER = "src/meta_harness/config/ai_models.py"
# Files that still split or write a pair themselves. This list never grows: new code calls ai_models.split or
# ai_models.pairs, and a file leaves the list when it does.
STILL = {
    # The deploy's check of the shipped files runs before the package is installed, so it imports none of it.
    "deploy/shipped_models.py",
    # A person's own picks, which VL-17139 is moving to bare names. It may read the earlier form while it does.
    "src/meta_harness/overrides.py",
    # What a run cost, by the model its candidate names (model_of).
    "src/meta_harness/costs/model_source.py",
    # The engine of a plan's reviewer (engine_of).
    "src/meta_harness/planner/plan_review.py",
    # The router's pick as the run's profile and model (candidate), and a replaced engine in a saved pair
    # (replace_engine).
    "src/meta_harness/run_service/routing.py",
}
# What code calls a value that holds a pair. A split of one of these at its slash is a split of a pair.
NAMED = re.compile(r"candidate|pair|pin|reviewer|model")
CUTS = ("partition", "rpartition", "split", "rsplit")


def _cuts_a_pair(node: ast.Call) -> bool:
    """Whether the call cuts a value that is named as a pair at its slash: `candidate.partition("/")`."""
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr in CUTS
        and bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "/"
        and bool(NAMED.search(ast.unparse(node.func.value)))
    )


def _handles_a_pair(source: str) -> list[int]:
    """The lines of a module that split or write a pair. One holds the prefix of a pair as a string of its own, which
    is how code tests for a pair (startswith, removeprefix) or writes one (an f-string that begins with it). Another
    cuts a value named as a pair at its slash. A sentence that shows the form to a person, and a docstring, go on
    past the prefix and are left alone."""
    tree = ast.parse(source)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    cuts = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and _cuts_a_pair(node)]
    holds = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and node.value.endswith("harness:")
    ]
    return sorted(cuts + holds)


def test_only_the_ai_models_module_splits_or_writes_a_harness_pair() -> None:
    found = {}
    for base in SCANNED:
        for path in sorted((ROOT / base).rglob("*.py")):
            name = path.relative_to(ROOT).as_posix()
            if name != OWNER and (lines := _handles_a_pair(path.read_text())):
                found[name] = lines
    assert set(found) <= STILL, (
        f"{sorted(set(found) - STILL)} split or write a harness pair themselves ({found}). "
        "Call ai_models.split or ai_models.pairs (src/meta_harness/config/ai_models.py) instead"
    )
    assert _handles_a_pair((ROOT / OWNER).read_text()), "the owner holds the prefix"


def test_the_scan_finds_a_split_and_a_write_and_passes_a_sentence_that_shows_the_form() -> None:
    assert _handles_a_pair('profile = name.removeprefix("harness:").partition("/")[0]') == [1]
    assert _handles_a_pair('ok = name.startswith("harness:")\npair = f"harness:{profile}/{model}"') == [1, 2]
    assert _handles_a_pair('engine = str(candidate).partition("/")[2].partition(":")[0]') == [1]
    assert _handles_a_pair('owner = repo.partition("/")[0]\nengine, _, name = model.partition(":")') == []
    assert _handles_a_pair('said = f"{name} is not harness:<profile>/<engine>:<model>"') == []
    assert _handles_a_pair('def f():\n    """A pair starts with harness:"""\n    return split(name)') == []
