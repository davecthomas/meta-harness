"""Splitting an issue into smaller ones, from first draft to the original's close.

An issue too large for one pull request is split into parts that run in its place. Each part is an issue the
system holds to the same bar as any other: it says what to change, the outcome a reviewer checks, the paths it
changes and the commands that prove it done. So the parts are drafted by a model call from the original
(`draft`), the operator edits them, and a split refuses a part that lacks checks or paths (`lacking`).

The tracker shows the split both ways: each part's body says `Split from <original>`, and the original gets a
comment naming its parts (`announce`). The parts keep the order drafted: each part's issue has a `Depends on:`
line naming the earlier parts it waits for (`order`). The original then needs nothing from anyone. Once every part
is closed, the sweep closes it with a comment (`close_done`), and a goal counts it done from then on even where the
tracker has no state to move it to (`replaced_done`).

A person may take a split back (undo_split.py). Whether a split issue offers that, and what its card and confirm
say, is decided here once (`undo_offer`, `part_stands`), for the Board and the route alike.
"""

import asyncio
import json
import logging
import re
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial
from typing import Any

import httpx

from meta_harness import issue_text, shown
from meta_harness import outbound
from meta_harness import charter
from meta_harness import prompts
from meta_harness.outbound import rules as writing_rules
from meta_harness.health import authorization
from meta_harness.planner import assignees, closing, own_edits, remedy_permission, split_rule
from meta_harness.issue_text import acceptance_checks, issue_paths
from meta_harness.run_service.provenance import COMMENT, Provenance
from meta_harness.scheduler.admission import areas_for, conflicts
from meta_harness.trackers.base import DONE, Issue, Tracker, TrackerError, post_decision
from meta_harness import errors
from meta_harness import ai, work

log = logging.getLogger("meta_harness.planner")

# What a drafted issue says, whoever asked for it: a part of a split, or the change another issue needs first
# (first_changes.py). `compose` writes its body.
ISSUE_FIELDS: dict[str, Any] = {
    "title": {"type": "string", "description": "What the issue changes, under 80 characters."},
    "what": {"type": "string", "description": "What to change and why, in two to five plain sentences."},
    "outcome": {
        "type": "string",
        "description": "The result a reviewer can see or run when the issue is done, in one sentence.",
    },
    "paths": {
        "type": "array",
        "items": {"type": "string"},
        "description": "The files or directories this issue changes, from the original's.",
    },
    "checks": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Shell commands that pass only when the issue is done, such as its tests.",
    },
}

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "parts": {
            "type": "array",
            "description": "The smaller issues, in the order they should run.",
            "items": {
                "type": "object",
                "properties": {
                    **ISSUE_FIELDS,
                    "needs": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "The numbers, counting from 1, of the earlier parts that must merge before "
                        "this part can start. One that adds code this part calls is such a part. Empty for none.",
                    },
                    "stands_alone": {
                        "type": "boolean",
                        "description": "True only when this part can run before or beside every earlier part. It "
                        "needs none of their changes, even where it changes the same files.",
                    },
                },
                "required": [*ISSUE_FIELDS, "needs", "stands_alone"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["parts"],
    "additionalProperties": False,
}


def draft_prompt() -> prompts.Prompt:
    """What the split model is told (config/prompts/split-issue.txt): the task, and the planner's rule for how
    finely work divides (split_rule.py), so a Split draft divides work as the planner and the sizer do."""
    return prompts.render(
        "split-issue", split_rule=prompts.joined(" ", split_rule.prompt_lines(split_rule.max_parts()))
    )


class SplitError(errors.OutsideError, RuntimeError):
    """A split's parts could not be drafted. `what` says why, and `do` what a person who pressed Split does."""


def short(ref: str) -> str:
    """An issue's ref as a person writes it: github:o/r#12 as #12, jira:VL-1 as VL-1, mh:i-3 as mh:i-3."""
    kind, _, rest = ref.partition(":")
    if kind == "github":
        return "#" + rest.rsplit("#", 1)[-1]
    return rest if kind == "jira" else ref


# How a split's held_reason starts and goes on: one place writes it (reason, plan_reason) and reads it back.
SPLIT = "split into"
BY_PLAN = "the plan split it"
IN_PLACE = "which run in its place"


def reason(parts: list[str]) -> str:
    """Why a split original has no task of its own: its parts run in its place."""
    return f"{SPLIT} {', '.join(short(p) for p in parts)}, {IN_PLACE}. It closes once they are done"


def plan_reason(parts: int, why: str = "") -> str:
    """Why an issue an approved plan split has no task of its own, with the plan's reason when it gave one. That
    reason had its writing pass when the plan was saved (planning.plain_plan), so its tracker is told it as this
    code's own text (tracker_replies.py)."""
    said = f"{BY_PLAN} into {parts} smaller task{'' if parts == 1 else 's'}, {IN_PLACE}"
    return f"{said}: {why}" if why else said


def unfinished(link: dict) -> bool:
    """Whether some of the issue's parts are filed and another could not be: it is held for its size with the parts it
    has, until a Split files the rest or it runs as one (taking_in.py)."""
    return bool(link.get("split_into")) and link.get("held_kind") == "size"


def was_split(link: dict) -> bool:
    """Whether the plan or the operator already split the issue, so nothing is left to choose about its split."""
    from meta_harness.supervisor import failures

    if unfinished(link):
        return False
    return bool(link.get("split_into")) or failures.hold_of(link) in ("split", "by_plan")


def view(link: dict) -> dict[str, Any]:
    """What the goal's page says of the issue's split, decided here so that the page and the operator's needs
    agree. replaced: its parts run in its place, so nothing about it is asked of anyone. split_for_size:
    whether its size was the reason. split_why: the reason recorded, if one was."""
    from meta_harness.supervisor import failures

    held = str(link.get("held_reason") or "")
    by_plan = failures.hold_of(link) == "by_plan"
    split = was_split(link)
    for_size = split and not by_plan and link.get("size") == "large"
    why = held.partition(f"{IN_PLACE}: ")[2] if by_plan else ""
    if for_size:
        why = " ".join((link.get("sizing") or {}).get("reasons") or [])
    return {
        "was_split": split,
        # One with no record of its parts is asked about only for a task of its own (actions.needed).
        "replaced": is_replaced(link) or (split and not link.get("run_anyway") and not link.get("task_id")),
        "split_for_size": for_size,
        "split_why": why.strip() or None,
    }


# A split's parts keep their order through the Depends on: line every tracker reads (trackers/*.py depends_on).
DEPENDS = "Depends on:"
PART = "part"
# The line and one blank line after it, so taking it out leaves the body's spacing as it was.
DEPENDS_LINE = re.compile(r"^[ \t]*depends on:[ \t]*(.*)\n?(?:[ \t]*\n)?", re.IGNORECASE | re.MULTILINE)
PART_ITEM = re.compile(rf"^{PART}\s+(\d+)$", re.IGNORECASE)


def compose(
    what: str,
    outcome: str,
    paths: list[str],
    checks: list[str],
    original: str,
    after: list[int] | None = None,
    origin: str = "",
) -> str:
    """A part's body in the sections the planner reads: what to change, the outcome, Paths:, the earlier parts it
    waits for (`after`, by place from 0), the acceptance checks, and where it came from. The earlier parts have no
    issue yet, so the Depends on: line names them as "part N"; `split_issue` and the issue builder write each as the
    issue it became. ORIGIN: the line that says where it came from, for an original that is no issue (`origin_line`);
    by default it names the original's ref."""
    lines = [what.strip(), "", "## Outcome", "", outcome.strip(), "", issue_text.paths_line(paths), ""]
    if after:
        lines += [f"{DEPENDS} {', '.join(f'{PART} {place + 1}' for place in after)}", ""]
    lines += [*issue_text.checks_section(issue_text.check_items(c.strip() for c in checks if c.strip())), ""]
    return "\n".join(lines) + f"\n{origin or origin_of(original)}\n"


def origin_of(ref: str) -> str:
    """The `Split from` line of a part, naming the issue REF it was split from."""
    return f"Split from {short(ref)}"


def origin_line(title: str) -> str:
    """The `Split from` line of a part the issue builder split from a draft it never filed, which has no ref: it
    names the draft by its title. A part is told by this line (`is_part`), so it is not split again."""
    return f'Split from "{title}", which was too large for one run.'


def order(parts: list[dict[str, Any]], paths: list[list[str]]) -> list[list[int]]:
    """For each drafted part, the earlier parts it waits for, by place from 0: those the model names, and every
    earlier part whose paths it shares, so two parts that change the same files run in the order drafted. A part
    the model says stands alone waits for none. The model counts from 1; a number that is not an earlier part's is
    dropped. A part whose checks need an earlier part's change cannot pass before that change merges. Paths
    overlap by the rule admission locks by (`conflicts`)."""
    areas = [areas_for({"paths": own}) for own in paths]
    waits: list[list[int]] = []
    for place, part in enumerate(parts):
        if part.get("stands_alone") is True:
            waits.append([])
            continue
        named = {n - 1 for n in part.get("needs") or [] if isinstance(n, int) and 1 <= n <= place}
        shared = {earlier for earlier in range(place) if conflicts(areas[place], areas[earlier])}
        waits.append(sorted(named | shared))
    return waits


def take_depends(body: str) -> tuple[str, list[str]]:
    """A part's body without its Depends on: lines, and what those lines name, each as written. The lines are
    taken out before the writing pass and put back after it, so the pass never rewords a name."""
    named = [item.strip() for line in DEPENDS_LINE.findall(body) for item in line.split(",") if item.strip()]
    return DEPENDS_LINE.sub("", body), named


def depends_names(named: list[str], created: list[str]) -> list[str]:
    """What a part's Depends on: line names once its earlier parts exist: "part N" as the issue part N became
    (`created`, the refs of the parts filed before this one, in order), anything else as the person wrote it. A
    part number with no issue yet (this part, or a later one) is dropped."""
    names: list[str] = []
    for item in named:
        if match := PART_ITEM.match(item):
            number = int(match[1])
            if not 1 <= number <= len(created):
                continue
            item = short(created[number - 1])
        if item not in names:
            names.append(item)
    return names


def _kept_waits(waits: list[list[int]], kept: list[int]) -> list[list[int]]:
    """The waits of the parts kept (`kept`, their places among all drafted), by their places among the kept. A
    part waiting on one dropped for having no title waits on what that one waited on instead."""
    new = {old: place for place, old in enumerate(kept)}

    def through(old: int) -> set[int]:
        found: set[int] = set()
        for earlier in waits[old]:
            found |= {new[earlier]} if earlier in new else through(earlier)
        return found

    return [sorted(through(old)) for old in kept]


def with_depends(body: str, names: list[str]) -> str:
    """The body with a Depends on: line naming `names`, or as it is when there are none."""
    return f"{body.rstrip()}\n\n{DEPENDS} {', '.join(names)}\n" if names else body


def with_origin(body: str, original: str) -> str:
    """The body with a `Split from` line naming the original, unless it has one."""
    line = origin_of(original)
    return body if line in body else f"{body.rstrip()}\n\n{line}\n"


# What a part lacks (issue_text.lacking), in the words a refused split says it with (split_issue.py).
LACKING_SAID = {"acceptance_checks": "an acceptance check under '## Acceptance checks'", "paths": "a 'Paths:' line"}


def lacking(body: str) -> list[str]:
    """What a part's body lacks to be an issue the planner runs: acceptance checks, a Paths: line."""
    return [LACKING_SAID[part] for part in issue_text.lacking(acceptance_checks(body), issue_paths(body))]


PART_LINE = re.compile(r"^\s*split from\s+\S+", re.IGNORECASE | re.MULTILINE)


def is_part(body: str) -> bool:
    """Whether the issue is a part of a split, by its `Split from` line. A part is not held for its size: it
    was cut to size already, and splitting it again is busywork."""
    return bool(PART_LINE.search(body or ""))


def is_replaced(link: dict) -> bool:
    """Whether the issue was split and its parts run in its place (not run anyway as one, with every part filed)."""
    return bool(link.get("split_into")) and not link.get("run_anyway") and not unfinished(link)


def replaced_done(link: dict, by_ref: dict[str, dict]) -> bool:
    """Whether a split issue's parts are all closed, so the issue is done whatever the tracker says of it."""
    return is_replaced(link) and all((by_ref.get(p) or {}).get("state") == "closed" for p in link["split_into"])


def settled(
    link: dict, by_ref: dict[str, dict], without: Callable[[dict], bool], path: frozenset[str] = frozenset()
) -> bool:
    """Whether a split issue has no part left for its goal to do: each is closed, was itself split and is settled, or is
    one the goal goes on without (without). Its tracker closes the issue only once every part is (replaced_done)."""
    if not is_replaced(link) or link["ref"] in path:
        return False
    parts = [by_ref.get(ref) for ref in link["split_into"]]
    return all(
        part is not None
        and (part.get("state") == "closed" or without(part) or settled(part, by_ref, without, path | {link["ref"]}))
        for part in parts
    )


def part_stands(part: dict) -> str:
    """How one part of a split issue stands for an undo of the split, from its row as the Board has it (task_status,
    pr_url, state, replaced): done (its work is finished and stays), at_work (its run or pull request is under
    way, so the split waits), split (it was split itself, so its own split is undone first), or back (it has not
    started, or it stopped, so the original takes its work back)."""
    # Here, not at the top: board reads this module to offer the undo.
    from meta_harness.planner import board

    if board.finished(part):
        return "done"
    # Its run is going or it is in review, or it has a pull request with work in it: taking it back would throw
    # that work away.
    status = part.get("task_status") or ""
    if board.row_stage(part) in (shown.RUNNING, shown.REVIEW) or (
        status and status not in shown.OVER and part.get("pr_url")
    ):
        return "at_work"
    if part.get("replaced") and part.get("state") != "closed":
        return "split"
    return "back"


def wait_for(part: str) -> str:
    """What a split issue's card says while one of its parts is at work, and why the undo is refused."""
    return f"Wait for {short(part)} to finish, or cancel it."


def undo_offer(row: dict, by_ref: dict[str, dict]) -> dict[str, Any] | None:
    """Whether an open split issue offers Undo split, and what its card says: {offered, says}. Offered while no
    part is at work, with the confirm's sentence; not offered, with what to do, while one is. None when no part
    is left to take back. Parts removed from the goal are no longer its own and count for nothing. None too for
    an issue whose own task ended other than failed or canceled: that task is never made over (undo_split.py)."""
    if (row.get("task_status") or "failed") not in ("failed", "canceled"):
        return None
    parts = [by_ref[p] for p in row.get("split_into") or [] if p in by_ref]
    stands = {part["ref"]: part_stands(part) for part in parts}
    busy = [ref for ref, stand in stands.items() if stand == "at_work"]
    if busy:
        return {"offered": False, "says": wait_for(busy[0])}
    nested = [ref for ref, stand in stands.items() if stand == "split"]
    if nested:
        return {"offered": False, "says": f"{short(nested[0])} was split too. Undo its split first."}
    back = [part for part in parts if stands[part["ref"]] == "back"]
    if not back:
        return None
    return {"offered": True, "says": undo_sentence(row["ref"], back)}


def undo_sentence(original: str, back: list[dict]) -> str:
    """The confirm's sentence: the original takes back its parts that are not done. Said as not started only
    when none of them has a task that ended."""
    count = len(back)
    started = any((part.get("task_status") or "") in ("failed", "canceled") for part in back)
    which = "are not done" if started else "have not started"
    if count == 1:
        which = "is not done" if started else "has not started"
    return f"Undo the split: {short(original)} takes back its {count} part{'' if count == 1 else 's'} that {which}."


def taken_back(original: str) -> str:
    """The comment a part gets as it closes: the original does its work now."""
    return f"Taken back into {short(original)}, which does this work as one issue."


def undone(back: list[str], done: list[str]) -> str:
    """The comment the original gets once its split is undone: the parts it took back, and the ones done. BACK is empty
    for an unfinished split whose filed parts are all done."""
    does = f"takes back {_names(back)} and does their work" if back else "does the rest of its work"
    said = f"Undid the split: this issue {does} as one task."
    if done:
        said += (
            f" {_names(done)} {'is' if len(done) == 1 else 'are'} done already, and its task leaves that work as it is."
        )
    return said


def _names(refs: list[str]) -> str:
    """Issues named as a person writes them: "A", "A and B", "A, B and C"."""
    names = [short(ref) for ref in refs]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def with_done_parts(brief: str, done: list[dict] | None) -> str:
    """A task's brief, with the parts of its undone split that were done already, so it does not do them again.
    The brief as it is for an issue with no undone split, or one whose parts were none of them done."""
    if not done:
        return brief
    lines = [f"- {short(part['ref'])}: {part.get('title') or 'no title read'}" for part in done]
    note = (
        "## Already done\n\nThis issue was split, and the split was undone. These parts of it were done as their "
        "own issues and are finished. Leave their work as it is and do the rest:\n\n"
    )
    return f"{brief.rstrip()}\n\n{note}" + "\n".join(lines) + "\n"


async def announce(tracker: Any, original: str, parts: list[str], goal_id: str = "", by: str = "") -> None:
    """Tell the original's readers where its work went. A comment that cannot be written is logged: the
    parts carry `Split from` lines, and the goal's page shows the split. The comment names the goal and the
    operator who split it as its provenance."""
    names = ", ".join(short(p) for p in parts)
    said = f"Split into {names}. They run in place of this issue, and it closes once they are all done."
    try:
        body = await outbound.for_tracker(
            said, original, outbound.COMMENT, outbound.FIXED, provenance=Provenance(COMMENT, goal=goal_id, by=by)
        )
        await authorization.before()
        await post_decision(tracker, original, body)
    # Refused, or a tracker that cannot write to that issue: the split stands either way, so it is only logged.
    except (TrackerError, ValueError, AttributeError) as err:
        # Most often the tracker refused or failed the comment.
        log.warning(
            "could not tell %s it was split into %s: %s. The parts name it",
            original,
            names,
            err,
            extra={"problem": "outside"},
        )


async def close_done(tracker: Tracker, links: list[dict], goal: dict | None = None, events: Any = None) -> list[str]:
    """Close each open split issue whose parts are all closed, with a comment saying so. The comment goes first
    and the close after it, on every tracker, GitHub too (closing.py). Returns those whose comment the tracker
    took and that are done there now. With the goal and the events, an original with no assignee is assigned to
    the goal's person first (`assignees.assign_original`); a refusal is reported and the close goes on. One whose
    comment was skipped or failed stays open, and the next sweep tries again. So does one whose close failed
    after the comment, and the next sweep does not post the comment twice. One the tracker has no done state
    for stays open there and still counts as done."""
    by_ref = {link["ref"]: link for link in links}
    closed = []
    for link in links:
        if link["state"] != "open" or not replaced_done(link, by_ref):
            continue
        if goal is not None and events is not None:
            await assignees.assign_original(goal, tracker, link["ref"], events)
        ref = link["ref"]
        names = ", ".join(short(p) for p in link["split_into"])
        said = f"Closed: the issues it was split into are all done ({names})."
        signed = Provenance(COMMENT, goal=str(link.get("goal_id") or ""))
        try:
            # A skipped comment is not a close: the issue stays open here and the next sweep tries again.
            if not await closing.close_with_reason(
                tracker,
                link,
                said,
                partial(outbound.for_tracker, said, ref, outbound.COMMENT, outbound.FIXED, provenance=signed),
                partial(own_edits.move, tracker, ref, DONE),
            ):
                continue
        except TrackerError as err:
            log.warning(
                "could not close %s, whose parts are all done: %s. The next sweep tries again",
                link["ref"],
                err,
                extra={"problem": "outside"},
            )
            continue
        closed.append(link["ref"])
    return closed


async def write(
    told: prompts.Prompt,
    given: prompts.Prompt,
    schema: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
    again: str = "Try Split again",
    check: ai.Check | None = None,
) -> tuple[dict[str, Any], str, str]:
    """One call to the model that writes issues. Returns what it wrote, the model and what it cost. again: what
    happens next, or what a person does, when the call failed. check: what makes an answer one the caller can use
    (ai.ask).

    Raises:
        SplitError: The model could not be asked, did not finish, or gave no answer the check accepts.
    """
    # Here, not at the top: updates reads this module to tell a split issue apart.
    from meta_harness.planner import updates

    from meta_harness.config import ai_models

    # Writing an issue's parts is the "Write goals and issues" job; files name no model for it, so a
    # deployment that reads files uses the status update model.
    model = ai_models.first_model("write") or updates.settings()["model"]
    engine, _, name = model.partition(":")
    try:
        answer = await ai.ask(
            work.current(),
            "write",
            f"{engine}:{name}",
            writing_rules.after(charter.after(told)),
            given,
            schema,
            max_tokens=4000,
            transport=transport,
            timeout=120,
            check=check,
        )
    except errors.MuxxyError as err:
        raise SplitError(err.what, again if isinstance(err, ai.CALL_FAILED) else err.do) from err
    return answer.data, model, answer.usd


async def plain(parts: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """Each drafted issue's title, what and outcome after the writing pass, since a person reads them. What `compose`
    puts around them (paths, checks, the origin) is fixed and stays exact."""
    titles, whats, outcomes = await asyncio.gather(
        outbound.plain([_title(p)[:200] for p in parts], outbound.TITLE),
        outbound.plain([str(p.get("what") or "") for p in parts], outbound.BODY, outbound.ENGINEER),
        outbound.plain([str(p.get("outcome") or "") for p in parts], outbound.BODY, outbound.ENGINEER),
    )
    return [(str(t).strip(), str(w).strip(), str(o).strip()) for t, w, o in zip(titles, whats, outcomes, strict=True)]


def named(part: dict[str, Any], field: str, otherwise: list[str]) -> list[str]:
    """A drafted issue's paths or checks, less the empty ones, or the original's when it names none."""
    return [str(each).strip() for each in part.get(field) or [] if str(each).strip()] or otherwise


async def draft(
    issue: Issue, titles: list[str], transport: httpx.AsyncBaseTransport | None = None, origin: str = ""
) -> tuple[list[dict[str, str]], str, str]:
    """One model call that drafts a held issue's parts, each a complete issue body. Returns the drafts as
    {title, body}, the model and what it cost. ORIGIN: each part's `Split from` line for an issue not filed yet
    (`origin_line`), as the issue builder splits a draft; by default the line names the issue's ref."""
    # The builder already supplies the permission for its unfiled draft. A person's split starts here.
    async with nullcontext() if origin else remedy_permission.remedy(issue.ref):
        return await _draft(issue, titles, transport, origin)


def _unusable(data: dict[str, Any]) -> str | None:
    """What is wrong with the parts a model drafted (ai.Check): too many, or none with a title."""
    parts = data.get("parts") or []
    if len(parts) > (most := split_rule.max_parts()):
        return f"It has {len(parts)} parts, and one issue can become at most {most}."
    return None if any(_title(part) for part in parts) else "It has no part with a title."


def _title(part: dict[str, Any]) -> str:
    """A drafted part's title on one line, "" for none."""
    return " ".join(str(part.get("title") or "").split())


async def _draft(
    issue: Issue, titles: list[str], transport: httpx.AsyncBaseTransport | None, origin: str
) -> tuple[list[dict[str, str]], str, str]:
    shown = {
        "title": issue.title,
        "body": issue.body[:20000],
        "paths": issue.paths,
        "checks": issue.checks,
        "suggested_titles": titles,
    }
    given = prompts.render("split-issue-input", issue=json.dumps(shown, indent=1))
    try:
        data, model, cost = await write(draft_prompt(), given, DRAFT_SCHEMA, transport, check=_unusable)
    except SplitError as err:
        if not isinstance(err.__cause__, ai.UnusableAnswer):
            raise
        raise SplitError(
            err.what, "Try Split again, run the issue as one, or raise the planner's Most tasks from one issue setting"
        ) from err.__cause__
    drafts = []
    drafted = data["parts"]
    paths_of = [named(part, "paths", issue.paths) for part in drafted]
    waits = order(drafted, paths_of)
    kept = [place for place, part in enumerate(drafted) if _title(part)]
    parts = [drafted[place] for place in kept]
    after = _kept_waits(waits, kept)
    # The operator reads the parts before they are filed.
    await authorization.before()
    words = await plain(parts)
    for place, part, (title, what, outcome), waits_for in zip(kept, parts, words, after, strict=True):
        checks = named(part, "checks", issue.checks)
        drafts.append(
            {"title": title, "body": compose(what, outcome, paths_of[place], checks, issue.ref, waits_for, origin)}
        )
    return drafts, model, cost
