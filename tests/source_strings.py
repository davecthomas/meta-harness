"""Reading a file's strings from its syntax tree: the ones a call passes, for the tests that hold the kinds a file
records, and all of them, for the test that holds which tables a file's SQL names."""

import ast
from collections.abc import Iterator


def strings(expr: ast.expr) -> set[str]:
    """The strings an expression can be: a literal, or either side of a conditional."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return {expr.value}
    if isinstance(expr, ast.IfExp):
        return strings(expr.body) | strings(expr.orelse)
    return set()


def texts(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """Each string the code writes, with its line. An f-string is one string, with {} for each value it holds, and so
    are strings joined with +. Python reads strings written side by side as one. A docstring is left out."""
    documented = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, documented) and ast.get_docstring(node, clean=False) is not None
    }
    waiting = [tree]
    while waiting:
        node = waiting.pop()
        if id(node) in docstrings:
            continue
        text, inside = _written(node)
        if text is None:
            waiting.extend(ast.iter_child_nodes(node))
        else:
            yield node.lineno, text
            # A value may hold strings of its own, such as the names a list joins.
            waiting.extend(inside)


def _written(node: ast.AST) -> tuple[str | None, list[ast.AST]]:
    """What a string expression writes, with the values it holds; None for an expression that writes no string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, []
    if isinstance(node, ast.JoinedStr):
        parts = [(part.value, []) if isinstance(part, ast.Constant) else ("{}", [part]) for part in node.values]
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        sides = [(side, *_written(side)) for side in (node.left, node.right)]
        if all(text is None for _, text, _ in sides):
            return None, []
        parts = [("{}", [side]) if text is None else (text, inside) for side, text, inside in sides]
    else:
        return None, []
    return "".join(str(text) for text, _ in parts), [value for _, inside in parts for value in inside]
