"""Telling two issues of one goal that are the same work.

A goal builds a task for every issue it takes in. On 2026-11-22 a plan's sixteen new tasks were created three
times over, and nothing noticed: the goal built most of its work two or three times, and the last copies
conflicted with their own work on the base. So each issue a goal takes in is given a hash of what its work
is, and one whose hash another issue of the goal already has is held as a copy, naming the first.

Two issues are the same work when their titles match and either they were made from the same plan (their
provenance lines name the same goal and planning task) or their bodies match. The line saying what an issue
waits on and its provenance line are left out of the body: copies made one after another differ in both.

`words_hash` tells whether an issue a tracker gives back says what Muxxy wrote, so a sizing kept when it was
filed stands (planner/issue_builder.py). `issue_words` tells whether an issue has been edited since its task's text was
sent, or since Muxxy's own last edit of it.
"""

import hashlib
import re

from meta_harness.run_service import provenance

# The least text, under its title, an issue not made from a plan needs before it can be called a copy.
LEAST_TEXT = 40
_LEFT_OUT = re.compile(r"^(?:Provenance:|Depends on:|Split from )", re.IGNORECASE)


def _plain(text: str) -> str:
    return " ".join((text or "").lower().split())


def content_hash(title: str, body: str) -> str:
    """The hash two issues share when they are the same work. Empty for an issue with too little text to say:
    two issues titled alike with nothing under the title are not known to be one piece of work."""
    made_by = next(
        (
            f"plan {said.get('goal', '')} {said.get('task', '')}"
            for said in provenance.parse(body or "")
            if said.get("kind") == provenance.ISSUE and said.get("task")
        ),
        "",
    )
    kept = _plain("\n".join(line for line in (body or "").splitlines() if not _LEFT_OUT.match(line.strip())))
    if not made_by and len(kept) < LEAST_TEXT:
        return ""
    return hashlib.sha256(f"{_plain(title)}\n{made_by or kept}".encode()).hexdigest()


def text_hash(title: str, body: str) -> str:
    """A hash of everything an issue says, its hidden text included: what an operator read when they let an
    outsider's issue run. A change of any character changes it."""
    return hashlib.sha256(f"{title or ''}\n{body or ''}".encode()).hexdigest()


_WORD = re.compile(r"[^\W_]+")
# A line naming the issue's repo: Jira adds one to an issue it files for a goal with several repos.
_REPO_LINE = re.compile(r"^\s*repo:", re.IGNORECASE)


def words_hash(title: str, body: str) -> str:
    """A hash of an issue's words, in order, with its provenance and repo lines left out: the same for the text
    Muxxy wrote and for that text as a tracker gives it back. Jira converts a description to its markup and back,
    which changes list marks, code marks and escapes but no word, and adds a repo line for a goal with several
    repos."""
    lines = (body or "").splitlines()
    kept = [line for line in lines if not provenance.LINE.fullmatch(line.strip()) and not _REPO_LINE.match(line)]
    words = _WORD.findall("\n".join([title or "", *kept]).lower())
    return hashlib.sha256(" ".join(words).encode()).hexdigest()


# The mark of a checkbox at the start of a line, after any list mark. Jira can give its brackets back escaped.
_CHECKBOX = re.compile(r"^(\s*(?:(?:[-*+#]+|\d+[.)])\s+)?)\\?\[[ xX]\\?\]", re.MULTILINE)


def issue_words(title: str, body: str) -> str:
    """A hash of an issue's words as its tracker gives them back (words_hash), with checkbox marks left out: a check
    ticked as the work goes on changes nothing about what the issue asks for."""
    return words_hash(title, _CHECKBOX.sub(r"\1", body or ""))
