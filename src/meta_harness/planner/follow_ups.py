"""A merged pull request's follow-up findings become issues ready to pick up, one for each theme they touch.

A review marks each finding blocking or not (docs/technical-design.md, Review loop). A finding that does not
block is a follow-up: it is posted on the pull request and does not hold the merge. A comment on a merged pull
request is where work goes to be forgotten, so once the pull request has merged the sweep files its follow-ups in
the goal's tracker. The issue has no goal label: the goal that made the pull request still finishes, and a person
takes the issue into a later goal.

- Every round's follow-ups are kept (`left`), not only the last round's: a fix run fixes the blocking findings
  and leaves the follow-ups, and a later round does not always raise them again. One an operator dismissed, one a
  reviewer judged fixed, and one a later round raised again as blocking, which the merge waited for, are left out.
- Each finding is filed under the theme label of its file (themes.py, config/theme_labels.json). A finding with no
  file, or one no theme covers, takes the theme that covers most of the pull request's changed files. A pull
  request whose findings span themes files one issue for each.
- A finding already open in another follow-up issue is added to that issue as a comment, not filed again
  (`key`, `filings.holding`).
- A new issue moves to its project's pick-up status (`filings.settle`), as System health's and the security
  alerts' do. It ends with acceptance checks and a `Paths:` line, so a goal can size it and take it in.

Each closed issue is looked at once. Its link remembers the first issue filed or added to (`follow_ups_ref`), or ''
when the pull request left nothing to file.
"""

import asyncio
import functools
import hashlib
import logging
import re
from typing import Any

from meta_harness import code_hosts, db, outbound
from meta_harness.planner import filings, splits, themes
from meta_harness.planner.sweep import goal_tracker
from meta_harness.run_service import provenance, writing
from meta_harness.tasks import reviews
from meta_harness.trackers.base import TrackerError

log = logging.getLogger("meta_harness.planner")
EVENT_TYPES = "review_submitted,pull_request_reviewed,pull_request_merged,finding_dismissed,finding_resolved"
# A finding's code spans: the names it is about.
SPAN = re.compile(r"`([^`\n]+)`")


def _unfiled(goal_id: str) -> list[dict]:
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT ref, repo, task_id, title FROM planner.issue_link "
            "WHERE goal_id = %s AND state = 'closed' AND task_id IS NOT NULL AND follow_ups_ref IS NULL",
            (goal_id,),
        ).fetchall()
    return [{"ref": r[0], "repo": r[1], "task_id": r[2], "title": r[3] or r[0]} for r in rows]


def _remember(ref: str, filed: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET follow_ups_ref = %s WHERE ref = %s", (filed, ref))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def same(finding: dict[str, Any]) -> str:
    """What makes two findings one, in one repo: the same file and the same code spans named in their text. A
    finding that names no code span is told by its line, and one with no line by its words. Reviewers word one
    finding differently each time, and its line moves as the code changes, while the names it is about stay."""
    path = str(finding.get("path") or "").strip().strip("/")
    text = str(finding.get("body") or "")
    spans = sorted({span.strip() for span in SPAN.findall(text)} - {"", path, path.rsplit("/", 1)[-1]})
    if path and spans:
        return f"{path}:code:{_digest('|'.join(spans))}"
    if path and finding.get("line"):
        return f"{path}:line:{finding['line']}"
    return f"{path}:text:{_digest(' '.join(re.findall(r'[a-z0-9]+', text.lower())))}"


def key(repo: str, finding: dict[str, Any]) -> str:
    """The finding's key among every follow-up filed in the repo (filings.hold)."""
    return f"finding:{repo.lower()}:{same(finding)}"


def left(events: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """The merged pull request's address and the follow-up findings its review rounds left, oldest first, from the
    task's events. ("", []) when the pull request did not merge.

    A follow-up raised again in a later round is kept once, as first raised. One that a later round raised again
    as blocking is left out: the merge waited for it, so it was fixed or set aside. So is one an operator
    dismissed, or a later reviewer judged fixed."""
    ordered = sorted(events, key=lambda e: e["position"])
    merged = next((e for e in ordered if e["event_type"] == "pull_request_merged"), None)
    if merged is None:
        return "", []
    pr_url = str((merged["payload"] or {}).get("pr_url") or "")
    posted = [e for e in ordered if e["event_type"] == "pull_request_reviewed"]
    submitted = [e for e in ordered if e["event_type"] == "review_submitted"]
    dismissed: dict[tuple[Any, Any], bool] = {}
    judged: dict[tuple[Any, Any], str] = {}
    for event in ordered:
        payload = event["payload"] or {}
        if event["event_type"] == "finding_dismissed":
            dismissed[(payload.get("round"), payload.get("finding"))] = True
        elif event["event_type"] == "finding_resolved":
            judged[(payload.get("round"), payload.get("finding"))] = str(payload.get("outcome") or "")
    kept: list[tuple[str, int, dict[str, Any]]] = []
    for index, (review, own) in enumerate(zip(posted, reviews.submissions(posted, submitted))):
        if own is None:
            continue
        payload = review["payload"] or {}
        follow, round_no = set(payload.get("follow_ups") or []), int(payload.get("round") or 0)
        for n, finding in enumerate((own["payload"] or {}).get("findings") or [], 1):
            one = same(finding)
            if n not in follow:
                kept = [item for item in kept if not (item[0] == one and item[1] < index)]
            elif reviews.outcome(dismissed, judged, round_no, n) in ("dismissed", "fixed"):
                continue
            elif not any(item[0] == one and item[1] < index for item in kept):
                kept.append((one, index, finding))
    return pr_url, [finding for _, _, finding in kept]


def _where(finding: dict[str, Any]) -> str:
    return f"`{finding['path']}`" + (f" line {finding['line']}" if finding.get("line") else "")


def _lines(findings: list[dict[str, Any]]) -> list[str]:
    lines = []
    for finding in findings:
        text = str(finding.get("body") or "").strip()
        lines.append(f"- {_where(finding)}: {text}" if finding.get("path") else f"- {text}")
    return lines


def body(pr_url: str, findings: list[dict[str, Any]]) -> str:
    """The issue's text: where the findings came from, then each one with its file and line."""
    said = f"The review of {pr_url} left these findings as follow-ups. They did not block its merge."
    return "\n".join([said, "", *_lines(findings)])


def ending(findings: list[dict[str, Any]]) -> str:
    """What a goal needs to take the issue in, after its findings: an acceptance check for each finding, and the
    paths they name."""
    checks = []
    for finding in findings:
        if finding.get("path"):
            checks.append(f"- The finding on {_where(finding)} no longer applies.")
        else:
            words = " ".join(str(finding.get("body") or "").split())
            checks.append(f'- The finding "{words[:80]}{"..." if len(words) > 80 else ""}" no longer applies.')
    paths = list(dict.fromkeys(str(f["path"]).strip("/") for f in findings if f.get("path")))
    return "\n".join(["## Acceptance checks", "", *checks, *([f"\nPaths: {', '.join(paths)}"] if paths else [])])


def again(pr_url: str, findings: list[dict[str, Any]]) -> str:
    """The comment that adds findings raised again to the open issue that holds them."""
    which = "this finding" if len(findings) == 1 else "these findings"
    said = f"The review of {pr_url} raised {which} again, as a follow-up. It did not block that merge."
    return "\n".join([said, "", *_lines(findings)])


async def _changed(repo: str, pr_url: str) -> list[str]:
    """The paths the pull request changed; [] when they cannot be read, and the findings' own paths decide."""
    if code_hosts.is_local(repo):
        return []
    try:
        name, number = code_hosts.pr_number(pr_url)
        return [str(f["path"]) for f in await code_hosts.of().pull_request_files(name, number)]
    except code_hosts.CodeHostError as err:
        log.warning(
            "the files of %s could not be read, so its follow-ups take their theme from their own files: %s",
            pr_url,
            err,
            extra={"problem": "outside"},
        )
        return []


async def by_theme(repo: str, pr_url: str, findings: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The findings by the theme label each is filed under, in the order of their first findings: the theme of
    the finding's own file, else the one that covers most of the pull request's changed files. "" holds the
    findings of a repo with no themes."""
    own = {id(f): themes.of(repo, str(f.get("path") or "")) for f in findings}
    rest = ""
    if not all(own.values()):
        changed = await _changed(repo, pr_url) if themes.themed(repo) else []
        rest = themes.label_for(repo, changed or [str(f["path"]) for f in findings if f.get("path")])
    grouped: dict[str, list[dict[str, Any]]] = {}
    for finding in findings:
        grouped.setdefault(own[id(finding)] or rest, []).append(finding)
    return grouped


def _by_ref(tracker: Any, writer: Any, ref: str) -> Any:
    """The tracker that holds the issue at REF, which may be another goal's."""
    return tracker.for_ref(ref) if hasattr(tracker, "for_ref") else writer


async def _checked(text: str, where: str, kind: str, goal: dict, events: Any) -> outbound.Checked:
    """The findings' words after the writing pass, with its record emitted."""
    checked = await outbound.for_tracker(text, where, kind, outbound.GENERATED)
    if payload := writing.record(kind, outbound.writing_outcomes([checked]), goal_id=goal["id"]):
        events.emit("writing_checked", payload, actor="planner", tags={"goal_id": goal["id"]})
    return checked


async def _add(
    goal: dict, link: dict, ref: str, pr_url: str, findings: list[dict], tracker: Any, writer: Any, events: Any
) -> None:
    """Adds findings raised again to the open issue that holds them, as a comment.

    Raises:
        TrackerError: The tracker refused the comment.
    """
    checked = await _checked(again(pr_url, findings), ref, outbound.COMMENT, goal, events)
    signed = provenance.Provenance(provenance.COMMENT, goal=goal["id"], task=link["task_id"])
    text = await outbound.for_tracker(str(checked), ref, outbound.COMMENT, outbound.FIXED, provenance=signed)
    await _by_ref(tracker, writer, ref).comment(ref, text)


async def _file_theme(
    goal: dict, link: dict, label: str, pr_url: str, findings: list[dict], writer: Any, events: Any, several: bool
) -> Any:
    """Files one issue for the findings of one theme, under its label, and moves it to its project's pick-up
    status. Returns the issue.

    Raises:
        TrackerError: The tracker refused the issue.
        ValueError: The tracker has no place for it.
    """
    where = getattr(writer, "scheme", "") or link["ref"]
    key = f"follow-ups:{link['ref']}" + (f":{label}" if label else "")
    signed = provenance.Provenance(provenance.ISSUE, goal=goal["id"], task=link["task_id"], filing=filings.mark(key))
    checked = await _checked(body(pr_url, findings), where, outbound.BODY, goal, events)
    whole = f"{checked}\n\n{ending(findings)}"
    text = await outbound.for_tracker(whole, where, outbound.BODY, outbound.FIXED, provenance=signed)
    named = f"Follow-ups from: {link['title']}" + (f" ({label})" if several and label else "")
    title = await outbound.for_tracker(named[:200], where, outbound.TITLE, outbound.FIXED)
    labels = [label] if label else []
    create = functools.partial(writer.create_issue, link["repo"], title, text, labels)
    made = await filings.once(key, writer, link["repo"], text, create, goal["id"], label or None)
    settled = await filings.settle(writer, made.ref)
    if settled.moved is not None:
        # Most often the project's workflow has no move to its pick-up status, a tracker setting.
        log.warning(
            "goal %s: the planner filed %s for follow-ups but could not move it to its project's pick-up status: %s",
            goal["id"],
            made.ref,
            settled.moved,
            extra={"problem": "setup", "fix_at": "config:trackers"},
        )
    return made


async def _file_link(goal: dict, link: dict, tracker: Any, writer: Any, events: Any) -> tuple[str, list[str]]:
    """Files the follow-ups of one merged pull request. Returns the first issue filed or added to ("" for none)
    and the refs of the issues filed.

    Raises:
        TrackerError: The tracker refused, or could not be read. The next sweep tries again, and nothing done
            before the refusal is done twice.
        ValueError: The tracker has no place for the issue.
    """
    found = await asyncio.to_thread(events.read, 0, 2000, task_id=link["task_id"], event_type=EVENT_TYPES)
    pr_url, findings = left(found.get("events") or [])
    if not findings:
        return "", []
    repo = link["repo"]
    keys = [key(repo, f) for f in findings]
    # This pull request's own record of each finding: where an earlier try of this sweep put it.
    marks = [f"follow-up:{link['ref']}:{k}" for k in keys]
    reader = tracker if hasattr(tracker, "for_ref") else writer
    held = await filings.holding(reader, keys + marks)
    touched = [held[m] for m in marks if m in held]
    again_on: dict[str, list[int]] = {}
    fresh: list[int] = []
    for n, (k, m) in enumerate(zip(keys, marks)):
        if m in held:
            continue
        if k in held:
            again_on.setdefault(held[k], []).append(n)
        else:
            fresh.append(n)
    for ref, picked in again_on.items():
        await _add(goal, link, ref, pr_url, [findings[n] for n in picked], tracker, writer, events)
        await filings.hold([marks[n] for n in picked], repo, ref)
        touched.append(ref)
        log.info("goal %s: added %d follow-ups of %s to %s", goal["id"], len(picked), pr_url, splits.short(ref))
    grouped = await by_theme(repo, pr_url, [findings[n] for n in fresh])
    filed: list[str] = []
    for label, group in grouped.items():
        made = await _file_theme(goal, link, label, pr_url, group, writer, events, len(grouped) > 1)
        ids = {id(finding) for finding in group}
        picked = [n for n in fresh if id(findings[n]) in ids]
        await filings.hold([keys[n] for n in picked] + [marks[n] for n in picked], repo, made.ref)
        events.emit(
            "follow_ups_filed",
            {"ref": made.ref, "from_ref": link["ref"], "goal_id": goal["id"], "pr_url": pr_url, "findings": len(group)},
            task_id=link["task_id"],
            actor="planner",
            tags={"goal_id": goal["id"]},
        )
        log.info(
            "goal %s: filed %s for the %d follow-ups of %s", goal["id"], splits.short(made.ref), len(group), pr_url
        )
        filed.append(made.ref)
    return next(iter([*filed, *touched]), ""), filed


async def file(goal: dict, tracker: Any, events: Any, errors: list[str]) -> list[str]:
    """Files the follow-ups of each merged pull request of the goal: one issue for each theme they touch, and a
    comment on the open issue of each finding filed before. Returns the refs of the issues filed. A tracker or
    event service that does not answer is reported, and the next sweep looks again."""
    filed: list[str] = []
    if not hasattr(events, "read"):
        return filed
    writer = goal_tracker(tracker, goal)
    for link in await asyncio.to_thread(_unfiled, goal["id"]):
        try:
            first, made = await _file_link(goal, link, tracker, writer, events)
        except (TrackerError, ValueError) as err:
            errors.append(f"{link['ref']}: its follow-ups could not be filed: {err}")
            continue
        except Exception as err:  # noqa: BLE001 - an event service that did not answer: the next sweep looks again
            log.warning(
                "goal %s: the reviews of %s could not be read: %s",
                goal["id"],
                link["ref"],
                err,
                extra={"problem": "outside"},
            )
            continue
        await asyncio.to_thread(_remember, link["ref"], first)
        filed += made
    return filed
