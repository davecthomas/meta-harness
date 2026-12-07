#!/usr/bin/env python3
"""Lists every list of exceptions a change made longer, compared with the branch it will merge into.

A repository that moves its code onto one shared interface keeps a list of the files still to move, in the test
that guards the interface. The list is meant to shrink. A change that adds its own file to the list passes the
test and leaves one more file to move. This script finds that: it reads each such list at the change's head and
at its base, and reports what the change added.

Two tiers, as the skill's SKILL.md says:

- decided: a list of files still to move (NOT_MOVED and the names in DECIDED). An entry added is a finding.
- candidate: a list of allowed exceptions (ALLOWED, EXEMPT and the names in CANDIDATE). An entry added may be
  right; the reader confirms it against the reason the list itself states.

It reads Python with the `ast` module and JavaScript or TypeScript with a pattern. It runs git and nothing else,
needs no package, and changes no file.

    python3 coherence-scan.py --base origin/main            # JSON
    python3 coherence-scan.py --base origin/main --report   # lines for reading
"""

import argparse
import ast
import json
import re
import subprocess
import sys
from typing import Any

# A name that says "these have not moved to the shared interface yet". Growth is a finding.
DECIDED = re.compile(r"^(NOT_MOVED|NOT_YET_MOVED|STILL_TO_MOVE|TO_MOVE|UNMOVED|LEGACY|GRANDFATHERED|KNOWN_VIOLATIONS)$")
# A name that says "these are allowed to differ". Growth is confirmed by the reader.
CANDIDATE = re.compile(r"(ALLOW|EXEMPT|EXCEPT|IGNORE|SKIP|WAIVE|BASELINE)")
PYTHON = (".py",)
SCRIPT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
# const NOT_MOVED = new Set([ ... ]);  const NOT_MOVED = [ ... ];  const NOT_MOVED = { ... };
SCRIPT_LIST = re.compile(
    r"(?:export\s+)?(?:const|let|var)\s+([A-Z][A-Z0-9_]*)\s*(?::[^=]+)?=\s*"
    r"(?:new\s+(?:Set|Map)\s*(?:<[^>]*>)?\s*\(\s*)?([\[{])",
)
STRING = re.compile(r"""(["'`])((?:\\.|(?!\1).)*)\1""")
COUNTED = re.compile(r"""(["'`])((?:\\.|(?!\1).)*)\1\s*[:,]\s*(\d+)""")


def git(*args: str) -> str | None:
    """A git command's output, or None when git refuses it (a file absent at that commit, an unknown ref)."""
    found = subprocess.run(["git", *args], capture_output=True, text=True, check=False)  # noqa: S603, S607
    return found.stdout if found.returncode == 0 else None


def tier(name: str) -> str | None:
    """`decided`, `candidate`, or None for a name that is no list of exceptions."""
    if DECIDED.match(name):
        return "decided"
    return "candidate" if CANDIDATE.search(name) else None


def _entries(node: ast.AST) -> dict[str, int | None] | None:
    """A literal's members by their text, with the count a dict gives each (None for a set, list or tuple).
    None when the node is no literal collection."""
    if isinstance(node, ast.Call) and node.args and ast.unparse(node.func) in ("set", "frozenset", "tuple", "list"):
        node = node.args[0]
    elif isinstance(node, ast.Call) and not node.args and ast.unparse(node.func) in ("set", "frozenset", "dict"):
        return {}
    if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        return {_text(member): None for member in node.elts}
    if isinstance(node, ast.Dict):
        found: dict[str, int | None] = {}
        for key, value in zip(node.keys, node.values, strict=True):
            if key is None:
                continue
            counted = isinstance(value, ast.Constant) and isinstance(value.value, int)
            found[_text(key)] = value.value if counted and not isinstance(value.value, bool) else None
        return found
    return None


def _text(node: ast.AST) -> str:
    """A member as a reader would name it: a string's own text, anything else as written."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ast.unparse(node)


def python_lists(source: str) -> dict[str, dict[str, int | None]]:
    """Each module-level list of exceptions in a Python file, by name."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    found: dict[str, dict[str, int | None]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if not isinstance(target, ast.Name) or not tier(target.id):
            continue
        entries = _entries(value)
        if entries is not None:
            found[target.id] = entries
    return found


def _closing(source: str, start: int) -> int:
    """The index of the bracket that closes the one at `start`, skipping strings. The end of the text when
    none does."""
    pairs = {"[": "]", "{": "}"}
    opened, closed = source[start], pairs[source[start]]
    depth, at = 0, start
    while at < len(source):
        char = source[at]
        if char in "\"'`":
            match = STRING.match(source, at)
            at = match.end() if match else at + 1
            continue
        depth += char == opened
        depth -= char == closed
        if depth == 0:
            return at
        at += 1
    return len(source)


def script_lists(source: str) -> dict[str, dict[str, int | None]]:
    """Each top-level list of exceptions in a JavaScript or TypeScript file, by name: its string members, and
    the number beside each where the list is an object or a map of counts."""
    found: dict[str, dict[str, int | None]] = {}
    for match in SCRIPT_LIST.finditer(source):
        name = match.group(1)
        if not tier(name):
            continue
        start = match.start(2)
        body = source[start : _closing(source, start) + 1]
        counts = {m.group(2): int(m.group(3)) for m in COUNTED.finditer(body)}
        found[name] = {m.group(2): counts.get(m.group(2)) for m in STRING.finditer(body)}
    return found


def lists(path: str, source: str | None) -> dict[str, dict[str, int | None]]:
    """The lists of exceptions a file holds, or none for a file that is absent or in another language."""
    if source is None:
        return {}
    if path.endswith(PYTHON):
        return python_lists(source)
    return script_lists(source) if path.endswith(SCRIPT) else {}


def scan(base: str) -> dict[str, Any]:
    """What the change from `base` to the work tree added to each list of exceptions."""
    start = (git("merge-base", base, "HEAD") or "").strip()
    if not start:
        return {"error": f"git knows no commit {base}: fetch it, or name the branch the change merges into"}
    changed = (git("diff", "--name-only", start) or "").splitlines()
    untracked = (git("ls-files", "--others", "--exclude-standard") or "").splitlines()
    findings: list[dict[str, Any]] = []
    checked = 0
    for path in sorted({*changed, *untracked}):
        if not path.endswith((*PYTHON, *SCRIPT)):
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                now = lists(path, handle.read())
        except (OSError, UnicodeDecodeError):
            continue
        if not now:
            continue
        before_source = git("show", f"{start}:{path}")
        before = lists(path, before_source)
        for name, entries in sorted(now.items()):
            checked += 1
            old = before.get(name)
            if old is None:
                # A list that is new with this change guards an interface from here on: nothing to compare.
                continue
            added = sorted(member for member in entries if member not in old)
            raised = {
                member: [old[member], count]
                for member, count in sorted(entries.items())
                if member in old and count is not None and old[member] is not None and count > old[member]
            }
            if added or raised:
                findings.append(
                    {
                        "file": path,
                        "list": name,
                        "tier": tier(name),
                        "decides": tier(name) == "decided",
                        "added": added,
                        "raised": raised,
                        "before": len(old),
                        "after": len(entries),
                    }
                )
    decided = sum(len(f["added"]) + len(f["raised"]) for f in findings if f["decides"])
    candidates = sum(len(f["added"]) + len(f["raised"]) for f in findings if not f["decides"])
    return {
        "base": start,
        "lists_checked": checked,
        "findings": findings,
        "counts": {"decided": decided, "candidates": candidates},
    }


def report(found: dict[str, Any]) -> str:
    """The scan as lines for reading."""
    if "error" in found:
        return f"coherence-scan: {found['error']}"
    counts = found["counts"]
    lines = [
        f"coherence-scan: {counts['decided']} decided, {counts['candidates']} to confirm, "
        f"in {found['lists_checked']} lists this change touches"
    ]
    for finding in found["findings"]:
        kind = "decided" if finding["decides"] else "confirm"
        for member in finding["added"]:
            lines.append(f"- [{kind}] {finding['file']}: {finding['list']} gained {member!r}")
        for member, (old, new) in finding["raised"].items():
            lines.append(f"- [{kind}] {finding['file']}: {finding['list']}[{member!r}] rose from {old} to {new}")
    return "\n".join(lines)


def main() -> int:
    """Runs the scan and prints it. Exit 0 when the scan ran, whatever it found; 1 when it could not run."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="the branch the change merges into")
    parser.add_argument("--report", action="store_true", help="print lines for reading in place of JSON")
    args = parser.parse_args()
    found = scan(args.base)
    print(report(found) if args.report else json.dumps(found, indent=2))
    return 1 if "error" in found else 0


if __name__ == "__main__":
    sys.exit(main())
