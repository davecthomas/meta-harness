"""What a plan asks its owner, each question with the buttons that settle it.

A plan asks about its gaps, which the planner wrote, and about each issue in no goal that its tasks wait on, which
Muxxy worked out (plan_waits.py). `served` gives both to the Plan page, and `wait_need` gives the first wait to the
goal's needs, both through planner/actions.py, so no page decides what a question offers.

An answer always moves the plan on. "As planned" is offered only while the plan can be approved as it stands. Any
other plan needs a change first, so its first button makes one.

A plan's notes, its points for after the release, are no questions: the plan holds them apart (`plans.latest_notes`).
"""

from typing import Any

from meta_harness import display
from meta_harness.planner import intake, plan_pass, plan_waits, plans

# What a question's button does. The Plan page sends each (console/src/features/plan/questions.tsx).
SETTLE = "settle_gap"  # the plan stands as it is on this point: the gap leaves it
ANSWER = "answer_gap"  # the planner writes the plan again with this answer
WRITE = "write_answer"  # opens a field, whose words are sent as an answer
# What that last button says after the answers a question offers, a document's question included (document_questions.py).
ELSE = "Something else"
ADD = "add_waited"  # the issue joins the goal, for the tasks that wait on it
WITHOUT = "start_without"  # the tasks start without the issue
# The need that asks about an issue a plan's tasks wait on.
NEED = "settle_wait"


def approvable(plan: dict) -> bool:
    """Whether the plan can be approved as it stands."""
    return not plan.get("invalid") and not plan.get("stopped_at")


def served(goal: dict, plan: dict | None, again: str = "") -> list[dict[str, Any]]:
    """The plan's questions for the Plan page, the ones a task waits on first. again: what one more planning run may
    spend, as the end of a button's label."""
    if plan is None or not _open(goal, plan):
        return []
    return [
        *(_of_wait(plan, wait) for wait in plan_waits.asked(goal, plan)),
        *(_of_gap(plan, gap, again) for gap in plan.get("gaps") or []),
    ]


def finding(gap: str) -> bool:
    """Whether the gap says the work is already in the repository (plans.ALREADY_DONE): a finding, which nothing in
    the plan changes, so it offers no button and settling does not count it."""
    return plans.opening(gap)[0] == plans.ALREADY_DONE


def settle_all(plan: dict | None, questions: list[dict[str, Any]]) -> str:
    """The label of the button that settles every gap as planned; "" when fewer than two can be."""
    fine = [q for q in questions if q["kind"] == "gap" and not finding(q["gap"])]
    return "All fine as planned" if plan is not None and approvable(plan) and len(fine) > 1 else ""


def held(goal: dict, plan: dict) -> bool:
    """Whether Muxxy leaves the plan's approval to its owner because a task waits on an issue only they can decide on.
    Only at YOLO, where nobody else reads the plan before it is approved and that task would wait for good."""
    return plan_waits.itself(goal) and approvable(plan) and bool(plan_waits.asked(goal, plan))


def wait_need(goal: dict, plan: dict | None) -> dict[str, Any] | None:
    """The goal's need for the first issue its plan asks about, with its question and buttons; None when the plan
    asks about none, or nobody decides on it now: a run writes a new version, a second model reads this one, an
    approval creates its tasks, or Muxxy plans it again itself. One at a time, so the plan's other needs still show."""
    if plan is None or not _open(goal, plan) or plan.get("reviewing") or plan.get("approving"):
        return None
    if plan_waits.itself(goal) and not approvable(plan):
        return None
    waits = plan_waits.asked(goal, plan)
    if not waits:
        return None
    question = _of_wait(plan, waits[0])
    more = len(waits) - 1
    says = question["says"]
    if more:
        says += f" The plan asks about {display.number(more)} more issue{'' if more == 1 else 's'} like it."
    title = str(waits[0].get("title") or question["name"])
    return {"what": says, "ref": waits[0]["ref"], "action": NEED, "title": title, "question": question}


def elsewhere(plan: dict | None, holders: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    """What the plan waits on that asks nobody: the issues another open goal has, with which goal, and those Muxxy
    could not read. holders: the goal that has each issue, as whoever is asking may know it (store.holding)."""
    if plan is None or not plan["waits"]:
        return []
    outside = plans.outside_waits(plan)
    found = []
    for wait in plan["waits"]:
        ref = wait["ref"]
        if ref not in outside:
            continue
        said, links = _waiting(plan, ref, outside[ref])
        if wait["state"] == plan_waits.ELSEWHERE:
            found.append({"ref": ref, "says": f"{said}, which is in {_goal(holders.get(ref))}.", "links": links})
        elif wait["state"] == plan_waits.UNREAD:
            name = plans.issue_name(ref, plan["waits"])
            says = f"{said}. Muxxy could not read {name}, and reads it again by itself."
            found.append({"ref": ref, "says": says, "links": links})
    return found


def _open(goal: dict, plan: dict) -> bool:
    """Whether the plan is the goal's to decide on now."""
    return plan_pass.planning(goal) and not goal.get("plan_task_id") and not intake.starting(goal, plan)


def _goal(holder: dict[str, str] | None) -> str:
    """The goal that has an issue, as whoever is asking may know it."""
    title = str((holder or {}).get("title") or "")
    if title:
        return f'the goal "{title}"'
    return "a System health goal" if (holder or {}).get("id") == "system" else "another person's goal"


def _waiting(plan: dict, ref: str, tasks: list[str]) -> tuple[str, list[dict[str, str]]]:
    """Which tasks wait for the issue, as the start of a sentence, and each issue it names, for a page to link."""
    names = [plans.task_name(plan, task) for task in tasks]
    issues = [task for task in tasks if any(i["ref"] == task for i in plan.get("issues") or [])]
    links = [{"ref": task, "name": plans.issue_name(task, plan.get("issues"))} for task in issues]
    name = plans.issue_name(ref, plan["waits"])
    said = f"{plans.listed(names)} {'waits' if len(names) == 1 else 'wait'} for {name}"
    return said, [*links, {"ref": ref, "name": name}]


def _of_wait(plan: dict, wait: dict[str, Any]) -> dict[str, Any]:
    """The question about one issue in no goal that the plan's tasks wait on."""
    ref, cannot = wait["ref"], str(wait.get("cannot") or "")
    said, links = _waiting(plan, ref, wait["tasks"])
    name = links[-1]["name"]
    left_out = any(i["ref"] == ref and i["decision"] == plans.LEAVE_OUT for i in plan["items"])
    if left_out:
        said += ", which this plan leaves out."
    elif wait.get("removed"):
        said += ", which was removed from this goal."
    else:
        said += ", which is open and in no goal."
    if cannot and not left_out:
        said += f" It can't be added to this goal: it {cannot.rstrip('.')}."
    elif wait.get("failed"):
        said += f" Muxxy did not add it itself: {str(wait['failed']).rstrip('.')}."
    add = [] if cannot else [{"action": ADD, "label": f"Add {name} to this goal"}]
    return {
        "key": f"wait:{ref}",
        "kind": "wait",
        "says": said,
        "ref": ref,
        "name": name,
        "links": links,
        "buttons": [*add, {"action": WITHOUT, "label": "Start without it"}],
        "note": "",
    }


def _of_gap(plan: dict, gap: str, again: str) -> dict[str, Any]:
    """The question the planner wrote, with the answers it offered. The first answer is what the plan does now."""
    offered = (plan.get("gap_choices") or {}).get(gap) or []
    offered = offered if len(offered) >= 2 else []
    fine = approvable(plan)
    buttons: list[dict[str, str]] = []
    if finding(gap):
        fine, offered = False, []
    if fine:
        buttons.append({"action": SETTLE, "label": f"{offered[0]}, as planned" if offered else "Fine as planned"})
    buttons += [{"action": ANSWER, "label": answer, "answer": answer} for answer in offered[1:]]
    if not finding(gap):
        buttons.append({"action": WRITE, "label": ELSE if offered else "Change it"})
    note = ""
    if offered:
        pick = "any answer but the first" if fine else "an answer"
        note = f"If you pick {pick}, the planner writes the plan again{again}."
    return {
        "key": f"gap:{gap}",
        "kind": "gap",
        "says": gap,
        "gap": gap,
        "links": [],
        "buttons": buttons,
        "send": f"Send to the planner{again}",
        "note": note,
    }
