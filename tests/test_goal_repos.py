"""Which of a goal's repos a piece of work uses is decided in one module, meta_harness.goal_repos
(docs/technical-design.md, "Picking repos")."""

import ast
from pathlib import Path

from meta_harness import goal_repos

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"


def _is_repos(node: ast.AST) -> bool:
    """Whether an expression is a list of repos: `repos`, `x.repos`, `x["repos"]`, `x.get("repos")`, or one of
    those with a fallback after `or`."""
    if isinstance(node, ast.BoolOp):
        return any(_is_repos(value) for value in node.values)
    if isinstance(node, ast.Name):
        return node.id.endswith("repos")
    if isinstance(node, ast.Attribute):
        return node.attr == "repos"
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value == "repos"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "repos"
    return False


def _first_of_repos(tree: ast.AST) -> list[int]:
    """The lines that take the first of a list of repos: an index 0, or a slice up to 1."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Subscript) or not _is_repos(node.value):
            continue
        index = node.slice
        first = isinstance(index, ast.Constant) and index.value == 0
        head = (
            isinstance(index, ast.Slice)
            and (index.lower is None or (isinstance(index.lower, ast.Constant) and index.lower.value == 0))
            and isinstance(index.upper, ast.Constant)
            and index.upper.value == 1
        )
        if first or head:
            found.append(node.lineno)
    return found


def test_no_module_but_goal_repos_picks_one_of_a_goals_repos():
    found = sorted(
        f"{path.relative_to(SRC)}:{line}"
        for path in SRC.rglob("*.py")
        if path.name != "goal_repos.py"
        for line in _first_of_repos(ast.parse(path.read_text(encoding="utf-8")))
    )
    assert not found, f"call goal_repos.item_repo or goal_repos.run_repos (src/meta_harness/goal_repos.py): {found}"


def test_the_rule_finds_each_way_of_taking_the_first_repo():
    code = (
        'a = goal["repos"][0]\nb = (repos or [""])[0]\nc = self.source.repos[:1]\nd = goal.get("repos")[0]\n'
        "e = drafts[0]\nf = repos[1]\ng = goal_repos.run_repos(repos)[0]\nh = local_repos.smoke()[0]\n"
        "i = repos[0:1]"
    )
    assert _first_of_repos(ast.parse(code)) == [1, 2, 3, 4, 9]


def test_an_item_uses_the_repo_it_names_else_the_goals_first():
    assert goal_repos.item_repo(["o/web", "o/api"], "o/api") == "o/api"
    assert goal_repos.item_repo(["o/web", "o/api"], None) == "o/web"
    assert goal_repos.item_repo(["o/web", "o/api"], "") == "o/web"
    assert goal_repos.item_repo([], None) == ""
    assert goal_repos.item_repo((), "o/api") == "o/api"


def test_a_planning_run_works_in_the_first_repo_and_reads_the_rest():
    assert goal_repos.run_repos(["o/web"]) == ("o/web", [])
    assert goal_repos.run_repos(["o/web", "o/api", "o/docs"]) == ("o/web", ["o/api", "o/docs"])
    assert goal_repos.where_others(["o/web"]) == ""
    assert "o/api is read-only at /repos/o/api." in goal_repos.where_others(["o/web", "o/api"])
    assert goal_repos.run_repos([]) == ("", [])


def test_among_keeps_the_goals_repos_a_piece_of_work_names_as_the_goal_spells_them():
    assert goal_repos.among(["o/A", "o/b"], ["O/a", "x/y", "o/b", "o/A"]) == ["o/A", "o/b"]
