# Created by the meta-harness in run t-ab2c67f94b85:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""Fix with AI: the planner drafts what a goal's issue lacks, and writes it to the tracker once accepted.

A goal's board marks an issue with what its sizing found missing or doubted (sizing.py): acceptance checks, a
`Paths:` line, a testable outcome. These routes let an operator fill those in without writing them by hand:

    POST /v1/goals/{id}/issues/fix-draft   {ref}: one model call drafts each marked part. Nothing is written
    POST /v1/goals/{id}/issues/fix-accept  {ref, parts: [{part, text}]}: the operator's edited text, written

The draft reads the issue's text, its sizing, the paths the goal's other issues in the same repo name and the
repo registry's default checks, and the repo's files nearest the issue's words (`code_hosts.of(work).tree`, cut to
`body_chars`), and answers each part as the text of a section. Its model and limits are
config/planner.json's `issue_fixing`; the call is recorded as `issue_fix_drafted` with its cost, a planning
cost of the goal (costs/model_source.py).

When the goal's plan added checks or paths to the issue that it does not hold yet (`plan_view.added`), fix-draft
offers those first with no model call, and asks the model only for the parts they leave. A path the model drafts that
is not in the repo's tree is dropped.

Accepting writes each part as a section at the end of the issue's description (`Tracker.add_section`): a
missing part under the heading the planner reads (`Acceptance checks`, `Paths`, `Outcome`), a doubted one
under `More acceptance checks` or `More paths`, as the issue has the first heading already. The text goes
through `outbound.prepare` as a person's words, with the goal and operator as its provenance. The issue is
then labeled as the meta-harness's and sized again, so its card shows what it lacks now.

An issue whose task has not ended is left as it is (409, `IssueInRun`) by both routes: its run read the issue
already, so a change would not reach it. An accept refused so keeps the operator's draft on the issue's link
(issue_fix.py), and once the task ends fix-draft offers that draft again with no model call, for the next run. An
accept that writes the issue clears it. A draft the model cannot give answers 502, and nothing changes.

Environment: GATEWAY_URL and GATEWAY_API_KEY, the HTTP Gateway the meta-harness calls.
"""

from meta_harness import spend
from meta_harness import shown
from meta_harness import inbound
import asyncio
import json
import logging
import re
from functools import cache
from typing import Any, Callable

import httpx
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import passes
from meta_harness import charter, code_hosts, db, outbound
from meta_harness import prompts
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import copies, issue_fix, plan_view, plans, repos, sizing, store
from meta_harness.planner.sweep import goal_tracker
from meta_harness.planner.tracker import Issue, acceptance_checks, issue_paths
from meta_harness.run_service.provenance import ISSUE, Provenance
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError, check_section
from meta_harness import errors
from meta_harness import ai, work

log = logging.getLogger("meta_harness.planner")


class IssueInRun(errors.NotNow):
    """The issue's task has not ended, so the issue is left as it is: its run read the issue already. A caller
    tells it from the routes' other 409s by its code (errors.code), never by its words, so the class keeps its
    name."""


PARTS = sizing.MISSING
# The heading each part is written under: the one the planner reads when the part is missing, and another
# when the issue has that part and the sizing doubts it (a description takes each heading once).
HEADINGS = {
    "acceptance_checks": ("Acceptance checks", "More acceptance checks"),
    "paths": ("Paths", "More paths"),
    "testable_outcome": ("Outcome", "Outcome"),
}
MAX_CHECKS = 10
MAX_PATHS = 20
# The most paths of the goal's other issues shown to the model.
MAX_KNOWN_PATHS = 60
FIX_SCHEMA = {
    "type": "object",
    "properties": {
        "acceptance_checks": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Shell commands that pass only when the issue is done, such as its tests. Empty unless asked.",
        },
        "paths": {
            "type": "array",
            "items": {"type": "string"},
            "description": "The files or directories the issue's change touches. Empty unless asked.",
        },
        "testable_outcome": {
            "type": "string",
            "description": "One sentence: the result a reviewer can see or run once the issue is done. Empty unless asked.",
        },
    },
    "required": ["acceptance_checks", "paths", "testable_outcome"],
    "additionalProperties": False,
}


class FixError(errors.OutsideError, RuntimeError):
    """A fix could not be drafted. The message says why and what to do."""


@cache
def _filed() -> dict[str, Any]:
    return json.loads(sizing.PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))["issue_fixing"]


def settings() -> dict[str, Any]:
    """config/planner.json's issue_fixing, with the model the AI models configuration names for this job
    where services read configuration from the database (config/ai_models.py)."""
    from meta_harness.config import ai_models

    return ai_models.with_model("write", _filed())


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's issue_fixing."""
    name = sizing.PLANNER_CONFIG_PATH.name
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{name}: no issue_fixing settings ({err})") from err
    for key in ("engine", "model"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise RuntimeError(f"{name}: issue_fixing.{key} must name one")
    for key in ("max_response_tokens", "body_chars"):
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{name}: issue_fixing.{key} must be a positive whole number")


def marked_parts(sized: dict | None) -> dict[str, str]:
    """What the sizing marks on the issue: each part missing ("") or doubted (the doubt's reason), in order."""
    sized = sized or {}
    missing = [str(m) for m in sized.get("missing") or []]
    doubted = {
        str(d.get("part")): str(d.get("reason") or "").strip() or "Muxxy's size check doubts it"
        for d in sized.get("doubts") or []
        if d.get("part")
    }
    return {p: ("" if p in missing else doubted[p]) for p in PARTS if p in missing or p in doubted}


def heading_for(part: str, issue: Issue) -> str:
    """The heading a part is written under: the planner's own for a part the issue lacks, else the other."""
    has = {"acceptance_checks": bool(issue.checks), "paths": bool(issue.paths)}.get(part, False)
    first, other = HEADINGS[part]
    return other if has else first


def section_text(part: str, text: str) -> str:
    """The operator's text for a part as the section's body the planner reads: checks as list items, paths on
    a `Paths:` line. Raises ValueError saying what the part needs when the text gives none of it."""
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines:
        raise ValueError(f"{part} is empty: write it, or leave the part out")
    if part == "acceptance_checks":
        items = [line if line[:2] in ("- ", "* ") else f"- {line}" for line in lines]
        body = "\n".join(items)
        if not acceptance_checks(f"## Acceptance checks\n{body}"):
            raise ValueError("acceptance_checks needs at least one command, one per line")
        return body
    if part == "paths":
        if issue_paths(text):
            return text.strip()
        named = [p.strip() for line in lines for p in line.split(",") if p.strip()]
        return f"Paths: {', '.join(named)}"
    return text.strip()


def draft_text(part: str, data: dict[str, Any]) -> str:
    """A part of the model's answer as the text of its section; "" when the model gave none."""
    if part == "acceptance_checks":
        checks = [c for c in (" ".join(str(c).split()).strip("` ") for c in data.get("acceptance_checks") or []) if c]
        return "\n".join(f"- `{c}`" for c in dict.fromkeys(checks[:MAX_CHECKS]))
    if part == "paths":
        paths = [p for p in (str(p).strip().strip("`").strip() for p in data.get("paths") or []) if p]
        return f"Paths: {', '.join(dict.fromkeys(paths[:MAX_PATHS]))}" if paths else ""
    return " ".join(str(data.get("testable_outcome") or "").split())


def fix_prompt(
    issue: Issue,
    parts: dict[str, str],
    known_paths: list[str],
    checks: list[str],
    chars: int,
    files: list[str] | None = None,
) -> prompts.Prompt:
    """The prompt: what to draft and why, then the issue and the repo's known paths and checks as data
    (config/prompts/fix-issue-input.txt)."""
    body = (issue.body or "").strip()
    if len(body) > chars:
        body = body[:chars] + " [cut]"
    asked = prompts.joined(
        "",
        (
            (
                prompts.render("fix-issue-part-doubted", part=part, reason=reason)
                if reason
                else prompts.render("fix-issue-part-missing", part=part)
            )
            + "\n"
            for part, reason in parts.items()
        ),
    )
    shown: dict[str, Any] = {"repo": issue.repo, "paths_known_in_repo": known_paths, "repo_default_checks": checks}
    if files is not None:
        # The repo's files near the issue's words, so the model names paths that exist.
        shown["files_in_repo"] = files
    return prompts.render(
        "fix-issue-input",
        parts=asked,
        title=issue.title,
        body=body or prompts.render("fix-issue-no-body"),
        repo=json.dumps(shown, indent=1),
    )


async def draft_fix(
    issue: Issue,
    parts: dict[str, str],
    known_paths: list[str],
    checks: list[str],
    transport: httpx.AsyncBaseTransport | None = None,
    tree: list[str] | None = None,
) -> tuple[dict[str, str], str, str]:
    """One model call that drafts each marked part of the issue. Returns the text per part, the model and what
    it cost.

    tree is every path in the repo; None when it could not be read. The model sees the files near the issue's
    words, and a drafted path that is not in the tree is dropped.

    Raises:
        FixError: The gateway is not set, cannot be reached after its retries, refused, or the model left a
            marked part empty.
    """
    config = settings()
    try:
        answer = await ai.ask(
            work.current(),
            "write",
            f"{config['engine']}:{config['model']}",
            writing_rules.after(charter.after(prompts.render("fix-issue"))),
            fix_prompt(
                issue,
                parts,
                known_paths,
                checks,
                int(config["body_chars"]),
                None if tree is None else near_files(tree, issue, int(config["body_chars"])),
            ),
            FIX_SCHEMA,
            max_tokens=int(config["max_response_tokens"]),
            transport=transport,
        )
    except errors.MuxxyError as err:
        raise FixError(ai.then(err, "Try Fix with AI again.")) from err
    result = answer.raw
    data = result.get("data")
    if result.get("finish_reason") != "complete" or not isinstance(data, dict):
        raise FixError(f"the model did not finish ({result.get('finish_reason')}). Try Fix with AI again")
    if tree is not None:
        data = {**data, "paths": existing(data.get("paths") or [], tree)}
    drafts = {part: text for part in parts if (text := draft_text(part, data))}
    # The outcome is prose the operator reads and accepts; the checks and the paths are code and stay exact.
    if outcome := drafts.get("testable_outcome"):
        [plain] = await outbound.plain([outcome], reader=outbound.ENGINEER)
        drafts["testable_outcome"] = " ".join(str(plain).split()) or outcome
    if not drafts:
        raise FixError("the model drafted none of the parts. Try Fix with AI again, or write them in the tracker")
    if left := [part for part in parts if part not in drafts]:
        raise FixError(f"the model left {', '.join(left)} empty. Try Fix with AI again, or write them in the tracker")
    return drafts, f"{config['engine']}:{config['model']}", str(result.get("usd_cost") or "0")


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) >= 3}


def near_files(tree: list[str], issue: Issue, chars: int) -> list[str]:
    """The repo's paths that share the most words with the issue's title and text, as many as fit in chars."""
    words = _words(f"{issue.title} {issue.body or ''}")

    def score(path: str) -> int:
        return len(words & _words(path))

    ranked = sorted(tree, key=lambda path: (-score(path), path))
    near: list[str] = []
    used = 0
    for path in ranked:
        if score(path) == 0 or used + len(path) + 4 > chars:
            break
        near.append(path)
        used += len(path) + 4
    return near


def existing(paths: list[Any], tree: list[str]) -> list[str]:
    """The drafted paths that are in the repo: a file, or a folder some file lies under."""
    have = set(tree)
    folders = {"/".join(p.split("/")[:i]) for p in tree for i in range(1, len(p.split("/")))}
    kept = []
    for path in (str(p).strip().strip("`").strip().rstrip("/") for p in paths):
        if path in have or path in folders:
            kept.append(path)
        else:
            log.info("dropped drafted path %s: it is not in the repo's tree", path)
    return kept


async def repo_tree(repo: str) -> list[str] | None:
    """Every path on the repo's default branch, or None when the code host cannot list them (the draft then
    goes without the file list and keeps the paths it names)."""
    try:
        listed = await code_hosts.of(work.current()).tree(repo)
    except (code_hosts.CodeHostError, errors.MuxxyError) as err:
        log.warning("could not list %s's files for a fix draft: %s", repo, err, extra={"problem": "outside"})
        return None
    return [str(e["path"]) for e in (listed or {}).get("tree") or [] if e.get("path")] or None


def planned_parts(goal_id: str, issue: Issue, parts: dict[str, str]) -> dict[str, str]:
    """The marked parts the goal's plan already worked out for the issue and the issue lacks, as section text."""
    with db.session(autocommit=True) as conn:
        plan = plans.latest(conn, goal_id)
    body = issue.body or ""
    offered: dict[str, str] = {}
    for item in plan_view.added(plan) if plan else []:
        if item["ref"] != issue.ref:
            continue
        checks = [c for c in item["checks"] if f"`{c}`" not in body and c not in body]
        paths = [p for p in item["paths"] if p not in issue.paths and p not in body]
        for part, data in (("acceptance_checks", {"acceptance_checks": checks}), ("paths", {"paths": paths})):
            if part in parts and (text := draft_text(part, data)):
                offered[part] = text
    return offered


def known_paths(goal_id: str, repo: str, ref: str) -> list[str]:
    """The paths the goal's other issues in the repo name, as their sizings recorded them."""
    with db.session(autocommit=True) as conn:
        links = store.links(conn, goal_id)
    found: list[str] = []
    for link in links:
        if link["ref"] == ref or str(link.get("repo") or "").lower() != repo.lower():
            continue
        for path in (link.get("sizing") or {}).get("paths") or []:
            if path not in found:
                found.append(str(path))
    return found[:MAX_KNOWN_PATHS]


def written(added: list[str]) -> str:
    return f"; added before it stopped: {', '.join(added)}" if added else "; nothing was added"


class Fixer:
    """What Fix with AI and an approved plan share to change an issue: read it, leave it when its task has not
    ended, write sections to it, and size it again so its card shows what it lacks now."""

    def __init__(self, tracker: Any, tasks: Any, events: Any, sizer: sizing.Sizer | None) -> None:
        self.tracker, self.tasks, self.events, self.sizer = tracker, tasks, events, sizer

    async def running(self, link: dict) -> str | None:
        """Why the issue is left as it is when its task has not ended (its run read the issue already), else
        None. 502 when the task cannot be read."""
        task_id = link.get("task_id")
        if not task_id:
            return None
        try:
            task = await asyncio.to_thread(self.tasks.get, task_id)
        except TaskApiError as err:
            if err.status == 404:
                return None
            raise errors.OutsideError(f"could not read task {task_id}: {err}. Try again") from err
        if task.get("status") in shown.OVER:
            return None
        return (
            f"{link['ref']}'s task {task_id} is {task.get('status')}, and its run has the issue's text already, "
            "so the issue is left as it is"
        )

    async def open_issue(self, goal: dict, ref: str) -> Issue:
        """The issue as the tracker has it now. 502 when it cannot be read, 409 when it is closed."""
        with inbound.reading(ref, "Try again"):
            issue = await goal_tracker(self.tracker, goal).read(ref)
        if issue.state != "open":
            raise errors.NotNow(
                f"{ref} is closed, and only an open issue can be changed. Reopen it in its tracker first"
            )
        return issue

    async def write(
        self, goal: dict, ref: str, sections: list[tuple[str, str]], source: str, signed: Provenance
    ) -> list[str]:
        """Add each (heading, text) section to the issue, then label it as the meta-harness's. Returns the
        headings added. Raises YoursToFix when the writing pass blocks one and OutsideError when the tracker
        refuses; each says what was added before it stopped."""
        writer = goal_tracker(self.tracker, goal)
        added: list[str] = []
        try:
            for heading, text in sections:
                title = await outbound.for_tracker(heading, ref, outbound.TITLE, outbound.FIXED)
                said = await outbound.for_tracker(text, ref, outbound.BODY, source, provenance=signed)
                await writer.add_section(ref, title, said)
                added.append(heading)
            await writer.mark(ref)
        except outbound.Blocked as err:
            raise errors.YoursToFix(f"{err}{written(added)}") from err
        except TrackerError as err:
            raise errors.OutsideError(f"the tracker refused the change: {err}{written(added)}") from err
        return added

    async def add_planned(self, goal: dict, item: dict[str, Any]) -> list[str]:
        """Write the checks and paths a plan's kept issue carries to the issue, as Muxxy's words with the goal as
        provenance, then size it again. Returns the headings added; empty when the issue is left as it is: its
        task has not ended, it is closed or gone from the goal, or it holds what the plan adds already."""
        ref = item["ref"]

        def read() -> dict | None:
            with db.session(autocommit=True) as conn:
                return store.link(conn, ref)

        link = await asyncio.to_thread(read)
        if link is None or link["goal_id"] != goal["id"] or link.get("dropped") or link["state"] != "open":
            return []
        if await self.running(link):
            return []
        issue = await self.open_issue(goal, ref)
        body = issue.body or ""
        checks = [c for c in item.get("checks") or [] if f"`{c}`" not in body and c not in body]
        paths = [p for p in item.get("paths") or [] if p not in issue.paths and p not in body]
        sections: list[tuple[str, str]] = []
        try:
            for part, data in (("acceptance_checks", {"acceptance_checks": checks}), ("paths", {"paths": paths})):
                if text := draft_text(part, data):
                    heading = heading_for(part, issue)
                    check_section(ref, issue.body, heading)
                    sections.append((heading, section_text(part, text)))
        except (ValueError, TrackerError) as err:
            log.warning("could not add the plan's parts to %s: %s", ref, err, extra={"problem": "outside"})
            return []
        if not sections:
            return []
        added = await self.write(goal, ref, sections, outbound.GENERATED, Provenance(ISSUE, goal=goal["id"]))
        await self.size_again(goal, link, ref)
        return added

    async def size_again(self, goal: dict, link: dict, ref: str) -> tuple[dict | None, str | None]:
        """Size the changed issue and record it on its link, with `issue_sized`. Returns the new sizing, or
        None with why; a sizing that fails leaves the one the link had. A sizing of an issue that left the goal
        meanwhile is not saved, and its `issue_sized` is recorded all the same, since it was paid for."""
        if self.sizer is None:
            return None, None
        try:
            issue = await goal_tracker(self.tracker, goal).read(ref)
            sized = await self.sizer(issue)
        except Exception as err:  # noqa: BLE001 - the sections are written; the old sizing stays, saying so
            # Most often the tracker read or the sizer's model call failed.
            log.warning("could not size %s again after its fix: %s", ref, err, extra={"problem": "outside"})
            return None, f"the sections were added, but Muxxy could not check the issue's size again: {err}"
        if sized is None:
            return None, None
        record = {
            **sized.record(issue),
            "updated_at": issue.updated_at,
            "text_hash": copies.text_hash(issue.title, issue.body),
        }

        def save() -> bool:
            with db.session(autocommit=True) as conn:
                return store.save_sizing(
                    conn,
                    ref,
                    goal["id"],
                    link["repo"],
                    issue.depends_on,
                    sized.size,
                    record,
                    issue.title[:300],
                    list(dict.fromkeys(issue.labels)),
                )

        try:
            saved = await asyncio.to_thread(save)
        finally:
            # The goal paid for the sizing whether or not it still holds the issue, or the save failed, so its
            # cost is recorded either way. After the save, so a page the event sends to read again finds the size.
            sizing.emit_sized(self.events, ref, goal["id"], sized)
        if not saved:
            return (
                None,
                "the sections were added, but the issue is no longer in the goal, so its earlier size check stays",
            )
        return record, None


class FixDraftIn(BaseModel):
    ref: str = Field(min_length=1, max_length=300)
    # True: draft again with the model, past a draft kept while the issue's task ran.
    fresh: bool = False


class FixPartIn(BaseModel):
    part: str = Field(pattern="^(acceptance_checks|paths|testable_outcome)$")
    text: str = Field(min_length=1, max_length=20000)


class FixAcceptIn(BaseModel):
    ref: str = Field(min_length=1, max_length=300)
    parts: list[FixPartIn] = Field(min_length=1, max_length=len(PARTS))


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: Callable[[str], dict],
    events: Any,
    tracker: Any,
    tasks: Any,
    sizer: sizing.Sizer | None,
    swept: Callable[[dict], Any],
) -> None:
    """Adds the Fix with AI routes. sizer sizes the issue again once it is changed; swept(goal) sweeps an active
    goal at once, so an issue a strict goal held for what it lacked can run now."""

    fixer = Fixer(tracker, tasks, events, sizer)
    running, open_issue, size_again = fixer.running, fixer.open_issue, fixer.size_again

    def held_link(goal_id: str, ref: str) -> tuple[dict, dict]:
        """The open goal and its link for ref. 404 when the goal does not hold it, 409 when it is not open."""
        goal = load(goal_id)
        if goal["status"] in ("met", "canceled"):
            raise errors.NotNow(f"the goal is {goal['status']}: reopen it first")
        with db.session(autocommit=True) as conn:
            link = store.link(conn, ref)
        if link is None or link["goal_id"] != goal_id or link.get("dropped"):
            raise errors.NotThere(f"{ref} is not one of this goal's issues. Reload the page to see the issues it has")
        if link["state"] != "open":
            raise errors.NotNow(
                f"{ref} is {link['state']}, and only an open issue can be changed. Reopen it in its tracker first"
            )
        return goal, link

    @app.post("/v1/goals/{goal_id}/issues/fix-draft")
    @spend.records("issue_fix_drafted")
    async def fix_draft(goal_id: str, body: FixDraftIn, who: str = Depends(operator)) -> dict:
        """Each part the issue's sizing marks missing or doubted, as a model drafts it, for the operator to edit.
        Writes nothing to the tracker."""
        goal, link = await asyncio.to_thread(held_link, goal_id, body.ref)
        parts = marked_parts(link.get("sizing"))
        kept = await asyncio.to_thread(issue_fix.kept, goal_id, body.ref)
        if not parts and not (kept and not body.fresh):
            raise errors.NotNow(
                f"Muxxy found nothing missing or unclear in {body.ref}, so there is nothing to fix. Reload the page"
            )
        if why := await running(link):
            later = "Its kept draft is offered once the task ends" if kept else "Fix with AI once the task ends"
            raise IssueInRun(f"{why}. {later}")
        issue = await open_issue(goal, body.ref)
        if kept and not body.fresh:
            return {
                "ref": body.ref,
                "kept": True,
                "drafts": [
                    {
                        "part": given["part"],
                        "heading": heading_for(given["part"], issue),
                        "doubted": bool(parts.get(given["part"])),
                        "reason": parts.get(given["part"], ""),
                        "text": given["text"],
                    }
                    for given in kept["parts"]
                    if given.get("part") in HEADINGS
                ],
            }
        offered = await asyncio.to_thread(planned_parts, goal_id, issue, parts)
        drafts = dict(offered)
        if asked := {part: reason for part, reason in parts.items() if part not in offered}:
            repo = issue.repo or link["repo"]
            paths = await asyncio.to_thread(known_paths, goal_id, repo, body.ref)
            checks = repos.settings(repo).default_checks
            tree = await repo_tree(repo) if "paths" in asked else None
            more, model, cost = await draft_fix(issue, asked, paths, checks, tree=tree)
            drafts.update(more)
            drafts = {part: drafts[part] for part in parts if part in drafts}
            events.emit(
                "issue_fix_drafted",
                {"goal_id": goal_id, "ref": body.ref, "parts": list(more), "model": model, "usd_cost": cost},
                actor=who,
                tags={"goal_id": goal_id},
            )
        return {
            "ref": body.ref,
            "kept": False,
            "drafts": [
                {
                    "part": part,
                    "heading": heading_for(part, issue),
                    "doubted": bool(parts[part]),
                    "reason": parts[part],
                    "text": text,
                }
                for part, text in drafts.items()
            ],
        }

    @app.post("/v1/goals/{goal_id}/issues/fix-accept")
    async def fix_accept(goal_id: str, body: FixAcceptIn, who: str = Depends(operator)) -> dict:
        """Write each part the operator accepted to the issue, label it as the meta-harness's and size it again."""
        goal, link = await asyncio.to_thread(held_link, goal_id, body.ref)
        if len({p.part for p in body.parts}) != len(body.parts):
            raise errors.YoursToFix("each part may be given once")
        try:
            for given in body.parts:
                section_text(given.part, given.text)
        except ValueError as err:
            raise errors.YoursToFix(str(err)) from err
        if why := await running(link):
            parts = [{"part": p.part, "text": p.text} for p in body.parts]
            await asyncio.to_thread(issue_fix.keep, goal_id, body.ref, parts, who)
            raise IssueInRun(
                f"{why}. The draft is kept: once the task ends, Fix with AI offers it again and you can accept it"
            )
        issue = await open_issue(goal, body.ref)
        sections: list[tuple[str, str]] = []
        try:
            for given in body.parts:
                heading = heading_for(given.part, issue)
                check_section(body.ref, issue.body, heading)
                sections.append((heading, section_text(given.part, given.text)))
        except ValueError as err:
            raise errors.YoursToFix(str(err)) from err
        except TrackerError as err:
            raise errors.NotNow(str(err)) from err
        added = await fixer.write(goal, body.ref, sections, outbound.PERSON, Provenance(ISSUE, goal=goal_id, by=who))
        await asyncio.to_thread(issue_fix.clear, goal_id, body.ref)
        sized, error = await size_again(goal, link, body.ref)
        if goal["status"] == "active":
            passes.once("sweep of one goal", swept(goal))
        return {"goal_id": goal_id, "ref": body.ref, "added": added, "sizing": sized, "sizing_error": error}
