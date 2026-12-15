"""What a fix run is told of the task's earlier rounds since its pull request was opened: what each round asked
for and what its fix run said (prompts/fix-v5.txt). A round is a review that asked for changes or checks that
failed, in one list, in order: a fix run that changed nothing for failed checks has usually found why they fail
outside the change, and the next fix run needs that answer most.

On 2026-12-05 one task's fix runs undid each other's work round after round, each knowing only the newest
findings. The text is a reviewer's, a check's and a fix run's, so it is data: it sits between markers made at random
for each prompt, and no line of it may look like one of them.
"""

import logging
import secrets
from typing import Any

from meta_harness import prompts
from meta_harness.planner.tracker import task_text
from meta_harness.run_service.shared import ASKED_CHECKS, ASKED_FINDINGS
from meta_harness.tasks.reviews import submissions

log = logging.getLogger("meta_harness.run_service")

# What the block may hold, at most: the newest rounds are kept when there is more.
MOST_CHARS = 8000
# A task's status changes are read for one: the task going back to the queue, which starts a new workflow.
EVENT_TYPES = (
    "pull_request_opened,pull_request_reviewed,review_submitted,pull_request_checks,pull_request_summary,"
    "task_status_changed"
)
# The newest events a task's earlier rounds are read from.
EVENTS = 500


def rounds(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each round since the task's last pull request was opened, oldest first: a review that asked for changes
    (asked ASKED_FINDINGS, with its round, summary and findings) or checks that failed (asked ASKED_CHECKS, with the
    checks by name), and what the fix run after it said. {"asked", "round", "summary", "findings", "checks", "fixed",
    "changed", "answered"}.

    A round's fix run is the first whose summary is recorded after it, before the next round and before the task
    goes back to the queue: each workflow's fix runs answer its own rounds. So a round a workflow ended on, such as a
    review whose findings its fix rounds did not settle, is never answered by a fix run of the next one, such as the
    run that resolves a conflict first. changed: False for a fix run that changed nothing, whose summary says why;
    None where the summary does not say. answered: whether a fix run reported on it; the newest round has none while
    its own fix run is asked."""
    ordered = sorted(events, key=lambda e: e["position"])
    opened = [e["position"] for e in ordered if e["event_type"] == "pull_request_opened"]
    since = opened[-1] if opened else -1
    ordered = [e for e in ordered if e["position"] > since]
    posted = [e for e in ordered if e["event_type"] == "pull_request_reviewed"]
    submitted = [e for e in ordered if e["event_type"] == "review_submitted"]
    own = {review["position"]: body for review, body in zip(posted, submissions(posted, submitted))}
    found: list[dict[str, Any]] = []
    asking: dict[str, Any] | None = None
    for event in ordered:
        kind, said = event["event_type"], event.get("payload") or {}
        if kind == "pull_request_reviewed" and said.get("verdict") == "changes":
            body = (own.get(event["position"]) or {}).get("payload") or {}
            asking = _round(
                ASKED_FINDINGS,
                round=said.get("round"),
                summary=str(body.get("summary") or ""),
                findings=[f for f in body.get("findings") or [] if isinstance(f, dict)],
            )
            found.append(asking)
        elif kind == "pull_request_checks" and said.get("state") == "failed" and said.get("failed"):
            asking = _round(ASKED_CHECKS, checks=[str(name) for name in said["failed"]])
            found.append(asking)
        elif kind == "pull_request_summary" and said.get("fix_round") and asking is not None:
            asking.update(fixed=str(said.get("text") or ""), changed=said.get("changed"), answered=True)
            asking = None
        elif kind == "task_status_changed" and said.get("to") == "queued":
            asking = None
    return found


def _round(asked: str, **fields: Any) -> dict[str, Any]:
    """A round as rounds() lists it, with nothing said of it yet."""
    empty = {"round": None, "summary": "", "findings": [], "checks": [], "fixed": "", "changed": None}
    return {"asked": asked, **empty, **fields, "answered": False}


def said(found: list[dict[str, Any]]) -> str:
    """The block a fix run's prompt holds of the rounds a fix run already answered, a review's and the checks' alike,
    in order; empty when there were none. A round still being fixed is not an earlier one, whatever the fix round's
    own number is: a sent-back task's new workflow numbers its fix rounds from 1 again, and its first fix run is told
    every round before it."""
    earlier = [r for r in found if r.get("answered")]
    if not earlier:
        return ""
    parts = []
    for r in earlier:
        if r.get("asked") == ASKED_CHECKS:
            lines = [prompts.render("earlier-rounds-checks").text, *(f"- {name}" for name in r.get("checks") or [])]
        else:
            lines = [prompts.render("earlier-rounds-round", round=str(r["round"])).text]
            if r["summary"]:
                lines.append(r["summary"])
            lines += _findings(r["findings"])
        if r.get("changed") is False:
            lines.append(prompts.render("earlier-rounds-changed-nothing").text)
        else:
            lines.append(prompts.render("earlier-rounds-fixed").text)
        lines.append(r["fixed"] or prompts.render("earlier-rounds-said-nothing").text)
        parts.append("\n".join(lines))
    text = task_text("\n\n".join(parts))
    if len(text) > MOST_CHARS:
        text = prompts.render("earlier-rounds-left-out").text + "\n" + text[-MOST_CHARS:]
    return prompts.render("earlier-rounds", mark=secrets.token_hex(6), text=text).text


def _findings(findings: list[dict[str, Any]]) -> list[str]:
    """A round's findings, one line each, by the file each names."""
    return [
        f"- {f.get('path') or prompts.render('finding-no-path').text}: {f.get('body') or ''}".rstrip() for f in findings
    ]


def read(client: Any, task_id: str) -> str:
    """The block for a fix run of the task, read from its events. Empty when it has no task, no earlier round,
    or its events cannot be read: the fix run then goes on with this round's request alone."""
    if not task_id:
        return ""
    try:
        page = client.read(task_id=task_id, event_type=EVENT_TYPES, before_position=2**62, limit=EVENTS)
    except Exception as err:  # noqa: BLE001 - a fix run without its earlier rounds is the old fix run
        log.warning("the earlier rounds of %s could not be read: %s", task_id, err, extra={"problem": "work"})
        return ""
    return said(rounds(page.get("events") or []))


def last_try(events: list[dict[str, Any]], refused: list[str]) -> str:
    """The block a start over's first run holds of what ended the task's last try: the last review's findings,
    and the files a security review refused. Empty when the task had no pull request before."""
    if not any(e["event_type"] == "pull_request_opened" for e in events):
        return ""
    found = [r for r in rounds(events) if r.get("asked", ASKED_FINDINGS) == ASKED_FINDINGS]
    parts = []
    if found:
        last = found[-1]
        lines = [prompts.render("last-try-review", round=str(last["round"])).text]
        if last["summary"]:
            lines.append(last["summary"])
        lines += _findings(last["findings"])
        parts.append("\n".join(lines))
    if refused:
        parts.append(prompts.render("last-try-refused", files=", ".join(sorted(set(refused)))).text)
    if not parts:
        return ""
    text = task_text("\n\n".join(parts))[-MOST_CHARS:]
    rule = " " + prompts.render("last-try-keep-refused").text if refused else ""
    return prompts.render("last-try", mark=secrets.token_hex(6), rule=rule, text=text).text


def read_last_try(client: Any, task_id: str, refused: list[str]) -> str:
    """The block for a task's first run after a start over, read from its events. Empty for a new task, and
    when its events cannot be read: the run then starts as a new one does."""
    if not task_id:
        return ""
    try:
        page = client.read(task_id=task_id, event_type=EVENT_TYPES, before_position=2**62, limit=EVENTS)
    except Exception as err:  # noqa: BLE001 - a first run without the last try is the old first run
        log.warning("the last try of %s could not be read: %s", task_id, err, extra={"problem": "work"})
        return ""
    return last_try(page.get("events") or [], refused)
