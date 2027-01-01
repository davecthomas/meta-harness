"""Completing an issue: drafting the parts it lacks (its acceptance checks, its `Paths:` line, its testable outcome)
as the text of the sections the planner reads. Fix with AI's routes (fix_issue.py) and the issue builder
(issue_builder.py), before it files an issue, draft with it the same way (`complete`).

Which parts to draft is what the issue's sizing marks missing or doubted (`marked_parts`, sizing.py), or, for an
issue to be filed, what its text lacks. One model call drafts them (`draft_fix`), recorded as `issue_fix_drafted`
with its cost. It reads the issue's text, the paths the goal's other issues in the same repo name
(`known_paths`), the repo registry's default checks, and the repo's files nearest the issue's words
(`code_hosts.of(work).tree`, cut to `body_chars`), and answers each part as the text of a section. Its answer's schema
holds the parts asked for and no other (`schema_for`). Its model and limits are config/planner.json's `issue_fixing`
(`settings`). A path the model drafts that is not in the repo's tree is dropped (`existing`). An answer that leaves a
part with nothing is asked for again, told why (`ai.ask`). When no answer gives a path the repo has, an issue that
lacks its paths gets the ones its own text names (`named_paths`).

What a goal's plan adds to an issue needs no model: `plan_adds` gives the checks and paths Muxxy does not read in the
issue yet, as the same sections. Each part is written under the heading the planner reads when the issue lacks both
the part and that heading, else under another (`heading_for`), as the person's text (`section_text`) or the model's
(`draft_text`).

Environment: GATEWAY_URL and GATEWAY_API_KEY, the HTTP Gateway the meta-harness calls.
"""

import asyncio
import json
import logging
import re
from collections.abc import Collection, Iterable
from functools import cache
from typing import Any

import httpx

from meta_harness import ai, charter, code_hosts, db, errors, issue_text, outbound, prompts, work
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import repos, sizing, store
from meta_harness.planner.tracker import Issue, acceptance_checks, issue_paths
from meta_harness.run_service import writing
from meta_harness.trackers.base import has_section

log = logging.getLogger("meta_harness.planner")

PARTS = sizing.MISSING
# The heading each part is written under: the one the planner reads when the part is missing, and another
# when the issue has that part or that heading already (a description takes each heading once).
HEADINGS = {
    "acceptance_checks": ("Acceptance checks", "More acceptance checks"),
    "paths": ("Paths", "More paths"),
    "testable_outcome": ("Outcome", "Outcome"),
}
MAX_CHECKS = 10
MAX_PATHS = 20
# The most paths of the goal's other issues shown to the model.
MAX_KNOWN_PATHS = 60
# Each part as the model answers it: the one definition of its field.
PART_SCHEMAS: dict[str, dict[str, Any]] = {
    "acceptance_checks": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Shell commands that pass only when the issue is done, such as its tests.",
    },
    "paths": {
        "type": "array",
        "items": {"type": "string"},
        "description": "The files or directories the issue's change touches.",
    },
    "testable_outcome": {
        "type": "string",
        "description": "One sentence: the result a reviewer can see or run once the issue is done.",
    },
}
# What comes between the words of an issue's text, any of which may be a path: a space, a comma, a quote, a code span's
# backtick, a link's `](`, a mark for bold, and the mark before a line's number (src/a.py:12, src/a.py#L12).
BETWEEN_WORDS = re.compile(r"""\]\(|[\s`'"\u2018\u2019\u201c\u201d,;:#|<>*]+""")


def schema_for(parts: Collection[str]) -> dict[str, Any]:
    """The schema of the answer to a call that asks for PARTS: those parts and no other, each required. A field the
    call does not want, with word to leave it empty, had the model leave the wanted one empty too."""
    asked = [part for part in PARTS if part in parts]
    return {
        "type": "object",
        "properties": {part: PART_SCHEMAS[part] for part in asked},
        "required": asked,
        "additionalProperties": False,
    }


FIX_SCHEMA = schema_for(PARTS)


class FixError(errors.OutsideError, RuntimeError):
    """A fix could not be drafted. `what` says why. `do` is what to do when the failure names its own next step (a
    setting, a spend limit), else "": each caller says its own, since Fix with AI and the issue builder differ."""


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
    """The heading a part is written under: the planner's own for a part the issue lacks, else the other. An issue
    may have the planner's own heading over a sentence and still lack the part. It takes that heading once, so the
    part goes under the other."""
    has = {"acceptance_checks": bool(issue.checks), "paths": bool(issue.paths)}.get(part, False)
    first, other = HEADINGS[part]
    return other if has or has_section(issue.body, first) else first


def section_text(part: str, text: str) -> str:
    """The operator's text for a part as the section's body the planner reads: checks as list items, paths on
    a `Paths:` line. Raises ValueError saying what the part needs when the text gives none of it."""
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines:
        raise ValueError(f"{part} is empty: write it, or leave the part out")
    if part == "acceptance_checks":
        items = [line if line[:2] in ("- ", "* ") else f"- {line}" for line in lines]
        body = "\n".join(items)
        if not acceptance_checks("\n".join(issue_text.checks_section([body]))):
            raise ValueError("acceptance_checks needs at least one command, one per line")
        return body
    if part == "paths":
        if issue_paths(text):
            return text.strip()
        named = [p.strip() for line in lines for p in line.split(",") if p.strip()]
        return issue_text.paths_line(named)
    return text.strip()


def draft_text(part: str, data: dict[str, Any]) -> str:
    """A part of the model's answer as the text of its section; "" when the model gave none."""
    if part == "acceptance_checks":
        checks = _cleaned_checks(data.get("acceptance_checks") or [])
        return "\n".join(issue_text.check_items(dict.fromkeys(checks[:MAX_CHECKS])))
    if part == "paths":
        paths = _cleaned(data.get("paths") or [])
        return issue_text.paths_line(dict.fromkeys(paths[:MAX_PATHS])) if paths else ""
    return " ".join(str(data.get("testable_outcome") or "").split())


def plan_adds(issue: Issue, checks: list[str], paths: list[str]) -> dict[str, str]:
    """The checks and paths a goal's plan worked out for the issue that the issue does not hold yet, each part as
    the text of its section (draft_text), in PARTS' order. A part with nothing left to add is left out.

    The issue holds what Muxxy reads in it (issue.checks, issue.paths), and each command in backticks in one of its
    checks, such as "`make test` passes". One that only a sentence elsewhere names is still lacking
    (issue_text.lacking), so it is added. The plan's are compared as they read back once written, so an approval that
    runs again adds nothing twice where the tracker gives a text back as it was written."""
    listed = "\n".join(issue_text.checks_as_written(issue.body or ""))
    held = {*issue.checks, *_cleaned_checks(writing.CODE_SPAN.findall(listed))}
    checks = [check for check in _cleaned_checks(checks) if check not in held]
    paths = [path for path in issue_paths(issue_text.paths_line(paths)) if path not in issue.paths]
    adds = (("acceptance_checks", {"acceptance_checks": checks}), ("paths", {"paths": paths}))
    return {part: text for part, data in adds if (text := draft_text(part, data))}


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
    words, and only the paths it drafts that are in the tree count.

    Raises:
        FixError: The gateway is not set, cannot be reached after its retries or refused, the model did not finish,
            or each of its answers left a marked part empty or named only paths the repo does not have.
    """
    config = settings()

    def unusable(data: dict[str, Any]) -> str | None:
        """What is wrong with an answer (ai.Check): a part it leaves with nothing."""
        named = _cleaned(data.get("paths") or [])
        if tree is not None and (dropped := set(named) - set(existing(named, tree))):
            log.info("dropped drafted paths that are not in the repo's tree: %s", ", ".join(sorted(dropped)))
        left = [part for part in parts if part not in _drafted(parts, data, tree)]
        return _why_left(left, data) if left else None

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
            schema_for(parts),
            max_tokens=int(config["max_response_tokens"]),
            transport=transport,
            check=unusable,
        )
        drafts = _drafted(parts, answer.data, tree)
    except ai.UnusableAnswer as err:
        answer = err.answer
        # An issue that lacks its paths gets the ones its own text names. One whose paths are doubted does not: its text
        # names the very paths the doubt is about.
        own = [] if parts.get("paths") else named_paths(f"{issue.title}\n{issue.body or ''}", tree)
        drafts = _drafted(parts, answer.data, tree, own)
        if left := [part for part in parts if part not in drafts]:
            raise FixError(_why_left(left, answer.data)) from err
    except errors.MuxxyError as err:
        raise FixError(err.what, "" if isinstance(err, ai.AiError) else err.do) from err
    # The outcome is prose the operator reads and accepts; the checks and the paths are code and stay exact.
    if outcome := drafts.get("testable_outcome"):
        [plain] = await outbound.plain([outcome], reader=outbound.ENGINEER)
        drafts["testable_outcome"] = " ".join(str(plain).split()) or outcome
    return drafts, f"{config['engine']}:{config['model']}", answer.usd


def _drafted(
    parts: Iterable[str], data: dict[str, Any], tree: list[str] | None, instead: Iterable[str] = ()
) -> dict[str, str]:
    """The text of each of PARTS an answer holds. With a TREE, only the paths the repo has count, and with none of
    them the paths are the ones given INSTEAD."""
    held = data if tree is None else {**data, "paths": existing(data.get("paths") or [], tree) or list(instead)}
    return {part: text for part in parts if (text := draft_text(part, held))}


def _why_left(left: list[str], answered: dict[str, Any]) -> str:
    """Why the parts in LEFT have no draft, as a person reads it: the model left them empty, or the repo has none of
    the paths it ANSWERED."""
    dropped = "paths" in left and bool(_cleaned(answered.get("paths") or []))
    empty = [part.replace("_", " ") for part in left if not (dropped and part == "paths")]
    said = [f"The model left the {' and '.join(empty)} empty."] if empty else []
    return " ".join([*said, "The repo has none of the paths the model named."] if dropped else said)


async def complete(issue: Issue, parts: dict[str, str], goal_id: str, events: Any, actor: str) -> dict[str, str]:
    """Drafts the PARTS of the issue, each "" when missing or the reason it is doubted, with one model call, and
    records it as `issue_fix_drafted` with its cost under GOAL_ID ("" for none) and the issue's ref. It reads what
    Fix with AI and the issue builder both give the model: the paths the goal's other issues in the repo name, the
    repo's default checks, and the repo's files when paths are asked. Returns the text of each part.

    Raises:
        FixError: The model could not draft them. Its `do` is "" unless the failure names its own next step.
    """
    known = await asyncio.to_thread(known_paths, goal_id, issue.repo, issue.ref) if goal_id else []
    checks = repos.settings(issue.repo).default_checks
    tree = await repo_tree(issue.repo) if "paths" in parts else None
    drafts, model, cost = await draft_fix(issue, parts, known, checks, tree=tree)
    events.emit(
        "issue_fix_drafted",
        {"goal_id": goal_id, "ref": issue.ref, "parts": list(drafts), "model": model, "usd_cost": cost},
        actor=actor,
        tags={"goal_id": goal_id},
    )
    return drafts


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


def _cleaned(paths: Iterable[Any]) -> list[str]:
    """Paths as a model or a person writes them, without backticks, a leading `./` or a closing slash. A blank one is
    left out."""
    cleaned = (str(path).strip().strip("`").strip().removeprefix("./").rstrip("/") for path in paths)
    return [path for path in cleaned if path]


def _cleaned_checks(checks: Iterable[Any]) -> list[str]:
    """Checks as a model or a plan writes them, each as acceptance_checks reads it back once written: on one line,
    without backticks around it. A blank one is left out."""
    cleaned = (" ".join(str(check).split()).strip("` ") for check in checks)
    return [check for check in cleaned if check]


def existing(paths: Iterable[Any], tree: list[str]) -> list[str]:
    """The paths that are in the repo: a file, or a folder some file lies under."""
    have = {"/".join(p.split("/")[:i]) for p in tree for i in range(1, len(p.split("/")) + 1)}
    return [path for path in _cleaned(paths) if path in have]


def named_paths(text: str, tree: list[str] | None) -> list[str]:
    """The paths of the repo an issue's text names, in a code span or bare in a sentence, in its order and once each,
    MAX_PATHS at most. The tree tells a path from a word, so with none the text gives nothing. A word with no slash
    counts only as a file, since "tests" in a sentence is seldom the folder."""
    files = set(tree or [])
    words = (word.lstrip("([{").rstrip(".!?)]}") for word in BETWEEN_WORDS.split(text))
    found = existing((word for word in words if "/" in word or word in files), tree or [])
    return list(dict.fromkeys(found))[:MAX_PATHS]


async def repo_tree(repo: str) -> list[str] | None:
    """Every path on the repo's default branch, or None when the code host cannot list them (the draft then
    goes without the file list and keeps the paths it names)."""
    try:
        listed = await code_hosts.of(work.current()).tree(repo)
    except (code_hosts.CodeHostError, errors.MuxxyError) as err:
        log.warning("could not list %s's files for a fix draft: %s", repo, err, extra={"problem": "outside"})
        return None
    return [str(e["path"]) for e in (listed or {}).get("tree") or [] if e.get("path")] or None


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
