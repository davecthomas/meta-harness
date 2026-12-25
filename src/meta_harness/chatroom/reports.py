"""New work worth showing the architects, even when the sandbox sends no private note."""

from meta_harness.chatroom import tools
from meta_harness.events.client import stable_event_id
from meta_harness.planner import plans

LIVE = ("plan_updated", "issue_planned")
Item = tuple[dict, str, str]


def _checklist(data: dict) -> dict[str, str]:
    """Read only the words and status of each step, never tool arguments or raw model output."""
    steps = data.get("steps")
    if not isinstance(steps, list):
        return {}
    return {
        step["step"].strip(): step["status"]
        for step in steps
        if isinstance(step, dict)
        and isinstance(step.get("step"), str)
        and step["step"].strip()
        and step.get("status") in ("pending", "in_progress", "done")
    }


def _decision(data: dict) -> str:
    """Only a reason for changing the scope of a plan, never a draft, its checks or its dependencies."""
    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return ""
    if data.get("decision") == plans.SPLIT:
        return f"Proposed split: {reason.strip()}"
    if data.get("decision") == plans.LEAVE_OUT:
        return f"Proposed omission: {reason.strip()}"
    return ""


def planning(start: str, events: list[dict]) -> dict[str, list[Item]]:
    """Coalesce a burst of decisions. A later keep for an issue supersedes its earlier split."""
    seen = set()
    for event in reversed(events):
        if event["event_type"] != "issue_planned":
            continue
        ref = event["payload"].get("ref")
        if not isinstance(ref, str) or not ref.strip() or ref in seen:
            continue
        seen.add(ref)
        if text := _decision(event["payload"]):
            text = tools.excerpt(text, 300)
            return {stable_event_id(start, "issue_planned", tools.words(text)): [(event, "", text)]}
    return {}


def changed_path(event: dict) -> str:
    path = event["payload"].get("path")
    return path if event["event_type"] == "file_changed" and isinstance(path, str) and path.strip() else ""


def work(start: str, events: list[dict]) -> dict[str, list[Item]]:
    """Keep the latest plan and the latest completed step backed by edits. Status alone buys no turn."""
    plan: dict[str, list[Item]] = {}
    change: dict[str, list[Item]] = {}
    edits: dict[str, Item] = {}
    completed: set[str] = set()
    for event in events:
        if path := changed_path(event):
            edits[path] = event, path, path
        if event["event_type"] != "plan_updated" or not (steps := _checklist(event["payload"])):
            continue
        # Keep the first citation through status changes, including while an architect is answering.
        if any(status != "done" for status in steps.values()):
            text = tools.excerpt("; ".join(steps), 280)
            key = stable_event_id(start, "plan_updated", sorted(tools.words(s) for s in text.split("; ")))
            if key not in plan:
                plan = {key: [(event, "", f"Planned work: {text}")]}
        done = [step for step, status in steps.items() if status == "done" and step not in completed]
        if done and edits:
            text = tools.excerpt("; ".join(done), 270)
            key = stable_event_id(start, "edits", tools.words(text))
            change = {key: [(event, "", f"Reported complete: {text}"), *edits.values()]}
        if done:
            completed.update(done)
            edits.clear()
    return plan | change
