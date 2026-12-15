"""Main's decisions against the branch's, shape by shape: what changed, at which levels and states, and the guards:
an ask main gives that the branch drops, an ask the branch gives where main gave none, a run on a spend cause, and a
run the branch starts where main starts none.

    python compare.py [--all]
"""

import collections
import json
import sys

S = "docs/specs/whose-failure-handoff/pr10"
main = json.load(open(f"{S}/main.json"))["shapes"]
branch = json.load(open(f"{S}/branch.json"))["shapes"]
RUNS = {"retry", "review", "fix_again", "retry_stronger", "start_over", "split", "merge"}
SPEND = {"spend_limit", "spend_limit_used", "fix_spend_used", "merge_checks_spend_used", "goal_budget_ended"}
ASKS = {"operator"}


def by_state(shape: dict) -> dict:
    """Each state (key without its failure kind) to the set of (owner, action or situation, kind) the shape gives."""
    out = collections.defaultdict(set)
    for key, (owner, situation, kind, action, moves, ask, text) in shape["decisions"].items():
        state = key.split("|", 1)[1]
        out[state].add((owner, action or situation, kind))
    return out


def asked(found: set) -> bool:
    return any(owner in ASKS or what == "set_aside" for owner, what, _ in found)


def runs(found: set) -> set:
    return {what for owner, what, _ in found if owner == "supervisor" and what in RUNS}


changes = collections.defaultdict(list)
flags = []
for m, b in zip(main, branch):
    assert m["kind"] == b["kind"] or (m["kind"], b["kind"]) == ("fix_changed_nothing", "checks_still_fail"), (
        m["kind"], b["kind"])
    mb, bb = by_state(m), by_state(b)
    name = f"{b['kind'] or '(no kind)'}/{b['cause'] or '-'}"
    systems_main = {k.split("|")[0] for k in mb}
    systems_branch = {k.split("|")[0] for k in bb}
    if systems_main != systems_branch:
        print(f"-- {name}: main read outside states {sorted(systems_main)}, the branch {sorted(systems_branch)}")
    for state in sorted(set(mb) & set(bb)):
        was, now = mb.get(state, set()), bb.get(state, set())
        if {k for _, _, k in was} == {k for _, _, k in now} and {w for _, w, _ in was} == {w for _, w, _ in now}:
            continue
        changes[name].append((state, sorted(was), sorted(now)))
        if asked(was) and not asked(now):
            flags.append(("ASK DROPPED", name, state, sorted(was), sorted(now)))
        if asked(now) and not asked(was):
            flags.append(("ASK NEW", name, state, sorted(was), sorted(now)))
        new_runs = runs(now) - runs(was)
        if new_runs and (b["cause"] in SPEND or b["read"].get("diagnosis") == "spend_limit"):
            flags.append(("RUN ON SPEND", name, state, sorted(was), sorted(now)))
        if runs(now) and not runs(was):
            flags.append(("RUN NEW", name, state, sorted(was), sorted(now)))

full = "--all" in sys.argv
for name, rows in changes.items():
    # Group the states by their transition.
    grouped = collections.defaultdict(list)
    for state, was, now in rows:
        grouped[(tuple(was), tuple(now))].append(state)
    print(f"== {name}: {len(rows)} states changed")
    for (was, now), states in grouped.items():
        w = ", ".join(f"{o}:{a}:{k}" for o, a, k in was)
        n = ", ".join(f"{o}:{a}:{k}" for o, a, k in now)
        print(f"   {len(states):3} x  {w}  ->  {n}")
        if full:
            for state in states:
                print(f"          {state}")
print()
counts = collections.Counter(f[0] for f in flags)
print("FLAGS", dict(counts))
for flag in flags:
    if flag[0] in ("ASK DROPPED", "RUN ON SPEND", "RUN NEW"):
        print("!!", flag[0], flag[1], flag[2], flag[3], "->", flag[4])
