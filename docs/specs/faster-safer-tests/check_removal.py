# ruff: noqa: E731, E741
"""Would removing these tests lose any protection? Break lines the tests run, one at a time, and list each break that
only the tests to be removed notice.

usage: gate.py <repo copy> <file of tests to remove, one per line> <out.json> [breaks per test] [shard] [shards]
Needs ctx.json (which test runs which line) and times.json, from the coverage run."""

import ast
import json
import os
import pathlib
import random
import re
import subprocess
import sys
import time

S = pathlib.Path(os.environ["EVAL_DIR"])
repo = pathlib.Path(sys.argv[1]).resolve()
gone = [l.strip() for l in open(sys.argv[2]) if l.strip()]
out = pathlib.Path(sys.argv[3])
per = int(sys.argv[4]) if len(sys.argv) > 4 else 20
sh, shs = (int(sys.argv[5]), int(sys.argv[6])) if len(sys.argv) > 6 else (0, 1)
ctx = json.load(open(S / "ctx.json"))
t = json.load(open(S / "times.json"))
G = set(gone)
MOST = 150
SW = {
    ast.Eq: "!=",
    ast.NotEq: "==",
    ast.Lt: ">=",
    ast.GtE: "<",
    ast.Gt: "<=",
    ast.LtE: ">",
    ast.In: "not in",
    ast.NotIn: "in",
    ast.Is: "is not",
    ast.IsNot: "is",
}


def breaks(mod):
    src = (repo / "src/meta_harness" / mod).read_text()
    ls = src.splitlines(keepends=True)
    offs = [0]
    for l in ls:
        offs.append(offs[-1] + len(l.encode()))
    span = lambda n: (offs[n.lineno - 1] + n.col_offset, offs[n.end_lineno - 1] + n.end_col_offset)
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in SW:
            x, new = n, f"({ast.unparse(n.left)} {SW[type(n.ops[0])]} {ast.unparse(n.comparators[0])})"
        elif isinstance(n, ast.BoolOp):
            x, new = (
                n,
                "("
                + (" or " if isinstance(n.op, ast.And) else " and ").join(f"({ast.unparse(v)})" for v in n.values)
                + ")",
            )
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            x, new = n, f"bool({ast.unparse(n.operand)})"
        elif isinstance(n, ast.If):
            x, new = n.test, "False"
        elif (
            isinstance(n, ast.Return)
            and n.value is not None
            and not (isinstance(n.value, ast.Constant) and n.value.value is None)
        ):
            x, new = n.value, "None"
        elif isinstance(n, ast.Expr) and isinstance(n.value, (ast.Call, ast.Await)):
            x, new = n.value, "None"
        else:
            continue
        if "\n" not in new:
            yield str(n.lineno), *span(x), new


def run(ids, limit=300):
    (repo / ".gate_ids").write_text("\n".join(ids))
    try:
        r = subprocess.run(
            [
                "nice",
                "-n",
                "10",
                str(repo / ".venv/bin/python"),
                "-m",
                "pytest",
                "-q",
                "-x",
                "-p",
                "no:cacheprovider",
                "--tb=no",
                "-rfE",
                "--timeout=60",
                "@" + str(repo / ".gate_ids"),
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=limit,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    if r.returncode in (0, 5):
        return ""
    m = re.search(r"^(?:FAILED|ERROR) (\S+)", r.stdout, re.M)
    if not m:
        raise SystemExit(f"pytest ran no test: {r.stdout[-300:]} {r.stderr[-300:]}")
    return m[1]


lines = {g: [] for g in gone}
for mod, L in ctx.items():
    if not mod.endswith(".py") or not (repo / "src/meta_harness" / mod).exists():
        continue
    hit = {ln: G & set(ks) for ln, ks in L.items() if len(set(ks)) <= MOST and G & set(ks)}
    if not hit:
        continue
    for ln, a, b, new in breaks(mod):
        for g in hit.get(ln, ()):
            lines[g].append((mod, ln, a, b, new))
if bad := run(gone):
    raise SystemExit(f"{bad} fails before anything is broken")
res = []
done = set()
R = random.Random(7)
todo = []
for g in gone:
    R.shuffle(lines[g])
    for m in lines[g][:per]:
        if m not in done:
            done.add(m)
            todo.append((g, m))
for g, (mod, ln, a, b, new) in todo[sh::shs]:
    p = repo / "src/meta_harness" / mod
    raw = p.read_bytes()
    t0 = time.time()
    p.write_bytes(raw[:a] + new.encode() + raw[b:])
    try:
        try:
            ast.parse(p.read_text())
        except SyntaxError:
            continue
        ks = set(ctx[mod][ln])
        mine = sorted(ks & G)
        rest = sorted(ks - G, key=lambda q: t.get(q, 0))
        by = run(mine)
        kept = run(rest) if by and rest else ""
    finally:
        p.write_bytes(raw)
    res.append(
        dict(
            test=g,
            mod=mod,
            line=int(ln),
            new=new[:90],
            removed_tests_notice=by,
            kept_test_notices=kept,
            s=round(time.time() - t0, 1),
        )
    )
    out.write_text(json.dumps(res, indent=0))
print("tests", len(gone), "lines that can be broken", {g.split("::")[1][:50]: len(v) for g, v in lines.items()})
lost = [r for r in res if r["removed_tests_notice"] and not r["kept_test_notices"]]
print(
    "broken",
    len(res),
    "noticed by the tests to remove",
    sum(bool(r["removed_tests_notice"]) for r in res),
    "only by them",
    len(lost),
)
for r in lost:
    print("  LOST", r["mod"], r["line"], r["new"], "|", r["removed_tests_notice"])
