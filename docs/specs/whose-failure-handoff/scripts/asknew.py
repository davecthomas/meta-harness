"""The new asks, grouped by shape and by what main did and what the branch does."""
import collections, json, sys
sys.argv.append("--quiet")
S = "docs/specs/whose-failure-handoff/pr10"
main = json.load(open(f"{S}/main.json"))["shapes"]
branch = json.load(open(f"{S}/branch.json"))["shapes"]
def by_state(shape):
    out = collections.defaultdict(set)
    for key, (owner, situation, kind, action, moves, ask, text) in shape["decisions"].items():
        out[key.split("|", 1)[1]].add((owner, action or situation, kind))
    return out
asked = lambda f: any(o == "operator" or w == "set_aside" for o, w, _ in f)
groups = collections.defaultdict(lambda: collections.Counter())
for m, b in zip(main, branch):
    mb, bb = by_state(m), by_state(b)
    name = f"{b['kind'] or '(no kind)'}/{b['cause'] or '-'}"
    for state in set(mb) & set(bb):
        if asked(bb[state]) and not asked(mb[state]):
            was = ",".join(sorted(f"{o}:{a}" for o, a, _ in mb[state]))
            now = ",".join(sorted(f"{o}:{a}" for o, a, _ in bb[state]))
            parts = state.split("|")
            groups[(was, now)][name] += 1
            groups[(was, now)]["@" + "|".join(parts[1:2] + parts[2:3] + parts[5:6])] += 1
for (was, now), names in sorted(groups.items(), key=lambda x: -sum(v for k, v in x[1].items() if not k.startswith("@"))):
    print(f"{was}  ->  {now}")
    print("   shapes:", ", ".join(f"{k}x{v}" for k, v in sorted(names.items()) if not k.startswith("@")))
    print("   states:", ", ".join(f"{k[1:]}x{v}" for k, v in sorted(names.items()) if k.startswith("@")))
