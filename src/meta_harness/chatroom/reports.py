"""New work worth showing the architects, even when the sandbox sends no private note."""

import re

from meta_harness import display
from meta_harness.chatroom import tools
from meta_harness.events.client import stable_event_id
from meta_harness.planner import plans
from meta_harness.run_service import guidance

LIVE = ("plan_updated", "issue_planned")
ASKED = "guidance_write_asked"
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


def rules_file(path: str) -> bool:
    """Whether a path is a repository's rules file, at its root or in any folder."""
    return path.rsplit("/", 1)[-1] in guidance.NAMES


def rules_changed(path: str) -> str:
    """The one sentence for an edit to a rules file. A bare path would hide what kind of change it is."""
    return f"The worker changed the repository's rules in {path}."


def changed_item(event: dict, path: str) -> Item:
    """One changed file as a record. A rules file says what kind of change it is."""
    return event, path, rules_changed(path) if rules_file(path) else path


def _learned(rule: dict) -> str:
    """A learned rule with its origin first, since a record is cut at its end. A rule can come from many tasks."""
    ids = rule["tasks"]
    named = ", ".join(ids[:3]) + (f" and {display.number(len(ids) - 3)} more" if len(ids) > 3 else "")
    origin = f"task{'s' if len(ids) > 1 else ''} {named}" if ids else "earlier work"
    return f"Rule learned from {origin}: {rule['text']}"


def _asked(event: dict) -> list[Item]:
    """What Muxxy asked the worker to write. Each decided or learned rule is a record of its own, so a post can cite
    it."""
    ask = event["payload"]
    file, found = ask["file"], []
    if ask["missing"]:
        found.append(
            f"The repository had no {' or '.join(guidance.NAMES)}. Muxxy asked the worker to add a short {file}."
        )
    # An ask from before people could decide a rule names no decisions.
    found += [f'Rule from the decision "{rule["title"]}": {rule["text"]}' for rule in ask.get("decisions", [])]
    found += [_learned(rule) for rule in ask["learned"]]
    if ask["standard"]:
        count = display.number(len(ask["standard"]))
        found.append(
            f"Muxxy asked the worker to add {count} of its standard design and scope rules where {file} lacks them."
        )
    return [(event, file, text) for text in found]


def _about_rules(text: str) -> str:
    """The lines of a summary that name a rules file, on one line."""
    lines = (line.strip() for line in text.splitlines())
    return " ".join(line for line in lines if any(rules_file(w.rstrip(".")) for w in re.findall(r"[\w./-]+", line)))


def rules(start: str, events: list[dict], summary: dict | None) -> dict[str, list[Item]]:
    """A change to the repository's rules, reported once per attempt with the rules in it.

    An edit made through the shell leaves no file event, so an ask waits for the worker's own summary. So does an edit
    nobody asked for, since only the summary says what it did.
    """
    changed = next((event for event in events if rules_file(changed_path(event))), None)
    asked = next((event for event in reversed(events) if event["event_type"] == ASKED), None)
    if not ((changed and asked) or ((changed or asked) and summary)):
        return {}
    items: list[Item] = []
    if changed:
        file = changed_path(changed)
        items.append((changed, file, rules_changed(file)))
    elif asked:
        file = asked["payload"]["file"]
        items.append((asked, file, f"Muxxy asked the worker to write the repository's rules in {file}."))
    if asked:
        items += _asked(asked)
    if summary and (said := _about_rules(summary["payload"]["text"])):
        items.append((summary, items[0][1], said))
    return {stable_event_id(start, "rules"): items}


def work(start: str, events: list[dict]) -> dict[str, list[Item]]:
    """Keep the latest plan and the latest completed step backed by edits. Status alone buys no turn."""
    plan: dict[str, list[Item]] = {}
    change: dict[str, list[Item]] = {}
    edits: dict[str, Item] = {}
    completed: set[str] = set()
    for event in events:
        if path := changed_path(event):
            edits[path] = changed_item(event, path)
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
