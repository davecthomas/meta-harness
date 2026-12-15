"""Every review_unresolved record shape (and the failed ones its causes share), decided by the code on PYTHONPATH at
each level of autonomy, with tries left and used, with the cause's outside system down, back and up, and with the pull
request clean or in conflict. Run once on main and once on the branch, then compare (compare.py).

    PYTHONPATH=<src> python walk.py out.json
"""

import dataclasses
import json
import sys

import meta_harness
from meta_harness import said
from meta_harness.supervisor import explain, failures, rules
from meta_harness.supervisor.rules import Facts

MERGED = "The review passed. Pull request #12 merged"
LABEL = "harness:pi-review/openai:sol"
AUTHOR = "harness:pi-lean/claude:sonnet"
SPENT = "the task spent its $5.00 spend limit"
GOAL_SPENT = "the goal had no budget left for the task's runs, and an operator ended it"

ENDS = {
    "max_turns": "ended ERROR (max_turns): The run passed its 10 turn limit.",
    "max_minutes": "ended EXPIRED (max_minutes): The run passed its 30 minute limit.",
    "spend_limit": "ended ERROR (spend_limit): The run reached its grant's spend limit.",
    "model_error": "ended ERROR (model_error): 529 overloaded",
    "harness_error": "ended ERROR (harness_error): the tool crashed",
    "server_shutdown": "ended ERROR (server_shutdown): The harness server stopped during the run.",
    "cut_off": "ended ERROR (cut_off): The model's last 3 replies hit the output limit of 8000 tokens, so nothing in "
    "them was applied.",
    "canceled": "ended CANCELED (canceled): None",
    "needs_work": "ended ERROR (needs_work): run 3 needs work that is not on the base branch yet: the API client",
    "WorkerShutdown": "run_harness failed (WorkerShutdown): Worker is shutting down",
    "TimeoutError": "run_harness failed (TimeoutError): activity StartToClose timeout",
    "SandboxUnavailable": "run_harness failed (SandboxUnavailable): the sandbox for t-1:run-3 did not start",
    "HarnessUnavailable": "run_harness failed (HarnessUnavailable): the harness server did not answer",
    "ServiceLost": "run_harness failed (ServiceLost): the run's sandbox was lost",
    "GatewayUnavailable": "run_harness failed (GatewayUnavailable): the HTTP Gateway did not answer",
    "DiskLimit": "run_harness failed (DiskLimit): Muxxy stopped the run because its files held 11.0 GB",
    "NoModelKey": "run_harness failed (NoModelKey): the goal's owner has set no model key",
    "HarnessConfigError": "run_harness failed (HarnessConfigError): the profile names no model",
    "ImageMissing": "run_harness failed (ImageMissing): the image x is missing",
    "PlannerUnavailable": "run_harness failed (PlannerUnavailable): could not ask the planner whose keys pay",
    "BudgetUnavailable": "run_harness failed (BudgetUnavailable): could not read goal g-1's budget",
    "Boom": "run_harness failed (Boom): something nobody expected",
    "spend_limit_used": SPENT,
    "goal_budget_ended": GOAL_SPENT,
}
FINISHED = {"completed": "ended FINISHED (completed)"}
# What a review or security review run's end records, by the code on PYTHONPATH.
REVIEWER = failures.reviewer_cause


def shapes() -> list[dict]:
    out = []

    def add(kind, status, reason, cause="", **facts):
        out.append({"kind": kind, "status": status, "reason": reason, "cause": cause,
                    "facts": {**facts, **({"cause": cause} if cause else {})}})

    add("insecure_no_round", "review_unresolved", "The review passed. A security review did not pass pull request #12: "
        "It prints a secret. No fix round was left for it: the loop used its 3 fix rounds", rounds=3)
    add("fix_rounds_used", "review_unresolved", "the review loop used its 3 fix rounds", rounds=3)
    add("conflict_unresolved", "review_unresolved", "the pull request conflicts with its base, and 3 conflict fix runs "
        "did not resolve it", rounds=3)
    add("conflict_unresolved", "review_unresolved", f"review round 2 by {LABEL} came back clean at 0123456789ab, but the "
        "pull request conflicts with its base, and 3 conflict fix runs did not resolve it", "clean_conflict_no_round",
        rounds=3)
    add("clean_conflict_no_round", "review_unresolved", f"review round 2 by {LABEL} came back clean at 0123456789ab, but "
        "the pull request conflicts with its base. No fix round was left to resolve it: the loop used its 3 fix rounds",
        rounds=3)
    add("fix_changed_nothing", "review_unresolved", "fix round 2 changed nothing", round=2)
    # A fix round asked for the review's findings that changed nothing, as the branch records it (its asked fact).
    add("fix_changed_nothing", "review_unresolved", "fix round 2 changed nothing", round=2, asked="findings")
    # A fix round asked only for failed checks that changed nothing, the checks failing the same way when run once
    # more: the branch's own cause. Main records the same situation as fix_changed_nothing, so main walks that.
    if hasattr(failures, "CHECKS_STILL_FAIL"):
        add("checks_still_fail", "review_unresolved", "fix round 2 changed nothing, and lint failed again when run "
            "once more at 0123456789ab", round=2, checks=["lint"], asked="checks")
    else:
        add("fix_changed_nothing", "review_unresolved", "fix round 2 changed nothing", round=2)
    add("fix_spend_used", "review_unresolved", f"{SPENT} before fix round 3", round=3)
    for cause, detail in ENDS.items():
        add("fix_unfinished", "review_unresolved", f"fix round 2 on {AUTHOR} did not finish: {detail}", cause, round=2)
    for end, detail in {**ENDS, **FINISHED}.items():
        cause = REVIEWER(end)
        why = detail if end in ("spend_limit_used", "goal_budget_ended") else f"{LABEL}: {detail}"
        add("review_no_verdict", "review_unresolved", f"review round 2 got no verdict: {why}", cause, round=2)
        add("security_no_verdict", "review_unresolved", "The review passed. The security review of pull request #12 "
            "gave no verdict, so it did not merge. The Task Manager takes it on.", cause)
    for error in ("CodeHostError", "WorkerShutdown", "TimeoutError", "Boom"):
        add("review_loop_stopped", "review_unresolved", f"the review loop stopped: {error}: a stand-in", error)
        add("security_no_verdict", "review_unresolved", "The review passed. The security review of pull request #12 "
            "gave no verdict, so it did not merge. The Task Manager takes it on.", error)
    inner = [
        ("fix_rounds_used", "the review loop used its 3 fix rounds"),
        ("fix_changed_nothing", "fix round 1 changed nothing"),
        ("conflict_unresolved", "the pull request conflicts with its base, and 3 conflict fix runs did not resolve it"),
        ("insecure_no_round", "The review passed. A security review did not pass pull request #13: It prints a secret. "
         "No fix round was left for it: the loop used its 3 fix rounds"),
        ("fix_spend_used", f"{SPENT} before fix round 2"),
    ]
    for cause, words in inner:
        add("merge_fix_unresolved", "review_unresolved", f"the fix for deploy after https://github.com/o/r/pull/12: "
            f"{words}", cause, checks=["deploy"])
    for end, detail in {**ENDS, **FINISHED}.items():
        add("merge_fix_unresolved", "review_unresolved", f"the fix for deploy after https://github.com/o/r/pull/12: fix "
            f"round 1 on {AUTHOR} did not finish: {detail}", end, checks=["deploy"])
    # Four check stops, which this change must decide as main does.
    check = {"check": ["deploy"], "check_stop": "time_limit", "limit_seconds": 600, "usual_seconds": 480,
             "started": True}
    for cause in failures.CHECK_CAUSES:
        add(cause, "review_unresolved", "The deploy check stopped.", "", **check)
    # A record from before kinds: words only.
    out.append({"kind": "", "status": "review_unresolved", "reason": "review round 2 got no verdict: x", "cause": "",
                "facts": {}})
    out.append({"kind": "", "status": "review_unresolved", "reason": "the review loop used its 3 fix rounds",
                "cause": "", "facts": {}})
    # The failed causes this change touches: the spend row, the reviewer's limit, the goal's budget.
    add("merge_checks_spend_used", "failed", f"{MERGED}; deploy failed on the merge commit, and the spend limit is used "
        "up", checks=["deploy"])
    add("goal_budget_ended", "failed", "the goal had no budget left for the parallel runs, and an operator ended it",
        ended="an operator ended it")
    add("spend_limit_used", "failed", "the task spent its $5.00 spend limit after 3 runs", usd="$5.00", runs=3)
    for end, detail in {**ENDS, **FINISHED}.items():
        why = detail if end in ("spend_limit_used", "goal_budget_ended") else f"{LABEL} gave no verdict: {detail}"
        add("workflow_change_no_verdict", "failed", f"it changed .github/workflows/ci.yml, and its security review gave "
            f"no verdict: {why}. Nothing was pushed", REVIEWER(end), files=[".github/workflows/ci.yml"])
    return out


FIELDS = {f.name for f in dataclasses.fields(Facts)}
BRANCH = "cause_facts" in FIELDS


def _named(task: dict) -> tuple:
    recorded = task.get("reason_facts") or {}
    named = []
    for key in ("check", "check_stop", "reason", "limit_seconds", "usual_seconds", "step", "started"):
        value = recorded.get(key)
        if isinstance(value, list):
            value = tuple(str(v) for v in value if str(v))
        if value not in (None, "", (), False):
            named.append((key, value))
    return tuple(named)


def decisions(task: dict) -> dict:
    read = failures.of(task)
    card = explain.diagnose(task) or {}
    stopped = task["status"] in ("failed", "review_unresolved")
    out = {}
    kinds = [read.kind] if read.known else [failures.TRANSIENT, failures.PERMANENT]
    systems = ["down", "back", "up"] if read.outside else ["up"]
    if BRANCH:
        cause = (failures.review_stop(task) if task["status"] == "review_unresolved" else failures.of(task).cause) if stopped else ""
        cause_fields = {"cause": cause, "cause_facts": _named(task) if cause in failures.CHECK_CAUSES else ()}
        unmerged = stopped and read.unmerged
    else:
        check = failures.check_stop(task)
        cause_fields = {"check_cause": check, "check_facts": _named(task) if check else ()}
        unmerged = task["status"] == "failed" and read.unmerged
    for failure in kinds:
        for system in systems:
            for autonomy in ("ask", "standard", "full", "yolo"):
                for tries in ("left", "stronger_used", "used"):
                    left = tries == "left"
                    more = tries != "used"
                    for mergeable in (("clean", "conflict") if task["status"] == "review_unresolved" else ("unknown",)):
                      passed_heads = (False, True) if task["reason_kind"] == "security_no_verdict" else (False,)
                      for passed in passed_heads:
                       for long_ago in (False, True):
                        for goal in ("active", "none"):
                            facts = Facts(
                                task["status"],
                                workflow="none",
                                pull="open" if task["status"] == "review_unresolved" else "none",
                                goal=goal,
                                autonomy=autonomy,
                                mergeable=mergeable,
                                failure=failure,
                                outside=read.outside if system == "down" else "",
                                after_outside=system == "back",
                                permission=read.permission or "",
                                unmerged=unmerged,
                                base_moved=False,
                                drives_left=more,
                                retry_due=True,
                                failed_long_ago=long_ago,
                                diagnosis=str(card.get("kind") or "").split(":")[0],
                                diagnosis_cause=str(card.get("cause") or ""),
                                diagnosis_fix=str(card.get("fix") or ""),
                                lift=failures.lift_of(task, read.permission),
                                stronger_left=left and not read.guessed,
                                fix_again_left=left and not read.guessed,
                                start_over_left=more,
                                split_left=False,
                                retry_left=True,
                                clean_review=task["status"] == "review_unresolved" and (read.clean_blocked or passed),
                                number=12,
                                **cause_fields,
                            )
                            d = rules.decide(facts)
                            text = said.say(d.reason, {"detail": "low"}, d.kind, d.facts).text
                            key = (f"{failure}|{system}|{autonomy}|{tries}|{mergeable}|"
                                   f"{'passed' if passed else '-'}|{'old' if long_ago else 'new'}|{goal}")
                            out[key] = [d.owner, d.situation, d.kind, d.action, list(d.moves), d.ask, text]
    return {"card": {k: card.get(k) for k in ("kind", "summary", "cause", "fix")}, "decisions": out,
            "read": {k: v for k, v in dataclasses.asdict(read).items() if k in ("kind", "lift", "outside", "diagnosis",
                                                                                 "cause", "out_of_run", "known")}}


def main() -> None:
    result = []
    for n, s in enumerate(shapes()):
        task = {"id": f"t-{n}", "status": s["status"], "status_reason": s["reason"], "reason_kind": s["kind"] or None,
                "reason_facts": s["facts"], "pr_url": "https://github.com/o/r/pull/12"
                if s["status"] == "review_unresolved" else ""}
        result.append({"kind": s["kind"], "status": s["status"], "cause": s["cause"], **decisions(task)})
    with open(sys.argv[1], "w") as f:
        json.dump({"module": meta_harness.__file__, "shapes": result}, f, indent=1, default=str)


main()
