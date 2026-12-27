"""The rules Muxxy keeps for a repo's root rules file, AGENTS.md or CLAUDE.md, and every change of one
(docs/technical-design.md, "Repository guidance").

A rule comes from one of three places: Muxxy learned it from work in the repo (planner/lessons.py), it is one of
Muxxy's standard rules, or a person decided it (planner/decisions.py). Wherever it came from, it goes one way:

    candidate   seen in some work, and not yet often enough to be a rule
    rule        waiting for the next coding run in the repo that may write the file
    proposed    in the pull request of the task whose run was asked to add it
    kept        the file says it
    removed     a person took it out of the file, or another decision replaced it. No run gets it again

Each function works on the caller's connection, which reads as the deployment: a rule takes the goal of the task that
added it, and the row rules would hide it from a person who may not read that goal.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

CANDIDATE, WAITING, PROPOSED, KEPT, REMOVED = "candidate", "rule", "proposed", "kept", "removed"
LEARNED, STANDARD, DECIDED = "learned", "standard", "decision"
# A rule Muxxy chose is removed when this many merged pull requests in a row lack it. One a person decided is not.
MAX_MISSES = 2
_MARKER = r"(?:[-*+]|\d+[.)])[ \t]+"
# A line that starts something of its own, whatever comes before it: a list item, a heading, a table's row or a fence.
_STARTS = re.compile(rf"{_MARKER}|#{{1,6}}[ \t]|\||```")
# What may stand between a sentence's words and the space around it.
_OPENS, _CLOSES = r"[\"'*_(]*", r"[\"'*_)]*"


def _parts(file: str) -> list[str]:
    """Each paragraph, list item, heading and row of the file on one line, without its list marker, so a sentence that
    goes on over several lines is read whole."""
    parts: list[str] = []
    goes_on = False
    for line in map(str.strip, file.splitlines()):
        if goes_on and line and not _STARTS.match(line):
            parts[-1] += f" {line}"
        elif line:
            parts.append(re.sub(rf"^{_MARKER}", "", line))
        # A heading or a row ends with its line.
        goes_on = bool(line) and not line.startswith(("#", "|"))
    return [" ".join(part.split()) for part in parts]


def sentences(file: str) -> list[str]:
    """The file one sentence at a time, each one as `says` finds it. A heading or a table's row stays whole."""
    found: list[str] = []
    for part in _parts(file):
        whole = part.startswith(("#", "|"))
        found += [part] if whole else re.sub(rf"([.!?]{_CLOSES})\s+", r"\1\n", part).split("\n")
    return found


def says(file: str, words: str) -> bool:
    """Whether the file says these words as they are, as a whole sentence, or several, of its own. Where its lines
    break does not matter. The start or the end of a longer sentence is not the rule: it may say something else."""
    wanted = " ".join(re.sub(rf"^\s*{_MARKER}", "", words).split())
    if not wanted:
        return False
    ends = (
        rf"{_CLOSES}(?:\s|$)" if re.search(rf"[.!?]{_CLOSES}$", wanted) else rf"(?:[.!?]{_CLOSES}(?:\s|$)|{_CLOSES}$)"
    )
    whole = re.compile(rf"(?:^|[.!?]{_CLOSES}\s){_OPENS}{re.escape(wanted)}{ends}")
    return any(whole.search(part) for part in _parts(file))


def settled(file: str, words: str, lines: Iterable[str] = ()) -> bool:
    """Whether the file says the rule and none of the lines it takes the place of."""
    return says(file, words) and not any(says(file, line) for line in lines)


def _found(conn: Connection, query: Any, *args: object) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(query, args).fetchall()


def every(conn: Connection, repo: str) -> list[dict[str, Any]]:
    """Each rule of the repo, whatever its status, oldest first."""
    return _found(
        conn,
        "SELECT id, text, status, origin, events, tasks, proposed_task FROM planner.repo_rule WHERE repo = %s "
        "ORDER BY id",
        repo,
    )


def offer(conn: Connection, repo: str, standard: Collection[tuple[str, str]]) -> None:
    """Offers the repo each standard rule once, by its key. One it was offered before keeps the status it has, and
    one still waiting takes the rule's current words."""
    keys, texts = [key for key, _ in standard], [words for _, words in standard]
    conn.execute(
        "INSERT INTO planner.repo_rule (repo, text, status, origin, rule_key) "
        "SELECT %s, rule.words, 'rule', 'standard', rule.key "
        "FROM unnest(%s::text[], %s::text[]) AS rule(key, words) ON CONFLICT DO NOTHING",
        (repo, keys, texts),
    )
    conn.execute(
        "UPDATE planner.repo_rule AS r SET text = rule.words, updated_at = now() "
        "FROM unnest(%s::text[], %s::text[]) AS rule(key, words) "
        "WHERE r.repo = %s AND r.rule_key = rule.key AND r.origin = 'standard' AND r.status = 'rule' "
        "AND r.text <> rule.words "
        "AND NOT EXISTS (SELECT 1 FROM planner.repo_rule o WHERE o.repo = r.repo AND o.text = rule.words)",
        (keys, texts, repo),
    )


def waiting(conn: Connection, repo: str, task_id: str, keys: Collection[str]) -> list[dict[str, Any]]:
    """The rules waiting to go into the file, with the ones already proposed with this task, since a later run of it
    may start again from the base. keys: the standard rules Muxxy still has. One it dropped is not offered."""
    return _found(
        conn,
        "SELECT id, text FROM planner.repo_rule WHERE repo = %s "
        "AND (status = 'rule' OR (status = 'proposed' AND proposed_task = %s)) "
        "AND (origin <> 'standard' OR rule_key = ANY(%s)) ORDER BY id",
        repo,
        task_id,
        list(keys),
    )


def take(conn: Connection, repo: str, task_id: str, ids: Collection[int]) -> list[dict[str, Any]]:
    """Proposes these waiting rules with the task whose run adds them to the file. Returns the ones it took, with
    the ones already proposed with this task: a rule another task took first is not taken twice."""
    rows = _found(
        conn,
        "UPDATE planner.repo_rule SET status = 'proposed', proposed_task = %s, updated_at = now() "
        "WHERE repo = %s AND id = ANY(%s) AND (status = 'rule' OR (status = 'proposed' AND proposed_task = %s)) "
        "RETURNING id, text, tasks, origin",
        task_id,
        repo,
        list(ids),
        task_id,
    )
    return sorted(rows, key=lambda row: row["id"])


def add_candidate(conn: Connection, repo: str, text: str, tasks: Collection[str], events: int, goal_id: str) -> None:
    """Keeps a rule some work pointed to. One the repo already has, in any status, stays as it is."""
    conn.execute(
        "INSERT INTO planner.repo_rule (repo, text, events, tasks, goal_id) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (repo, text) DO NOTHING",
        (repo, text, events, sorted(tasks), goal_id),
    )


def support(conn: Connection, rule_id: int, tasks: Collection[str]) -> None:
    """Counts new evidence under a rule, one task for each event."""
    conn.execute(
        "UPDATE planner.repo_rule SET events = events + %s, tasks = ARRAY(SELECT DISTINCT unnest(tasks || "
        "%s::text[])), updated_at = now() WHERE id = %s",
        (len(tasks), list(tasks), rule_id),
    )


def promote(conn: Connection, repo: str, events: int, tasks: int) -> None:
    """Makes a rule of each candidate seen in this many events across this many tasks."""
    conn.execute(
        "UPDATE planner.repo_rule SET status = 'rule', updated_at = now() WHERE repo = %s AND status = 'candidate' "
        "AND events >= %s AND cardinality(tasks) >= %s",
        (repo, events, tasks),
    )


def decide(conn: Connection, repo: str, text: str, *, said: bool, replaces: bool) -> int:
    """Keeps a rule a person decided, and returns its id. It waits for a coding run, or is kept when the file says it
    (said). The repo may hold the same words from before, learned, standard or taken out: that rule becomes this one.
    One in a pull request or in the file stays there, unless the decision takes the place of other lines (replaces),
    which only a run asked for this decision takes out."""
    held = _found(conn, "SELECT id, status FROM planner.repo_rule WHERE repo = %s AND text = %s FOR UPDATE", repo, text)
    status = KEPT if said else WAITING
    if held and held[0]["status"] in (PROPOSED, KEPT) and not said and not replaces:
        status = held[0]["status"]
    row = conn.execute(
        "INSERT INTO planner.repo_rule (repo, text, status, origin) VALUES (%s, %s, %s, 'decision') "
        "ON CONFLICT (repo, text) DO UPDATE SET status = EXCLUDED.status, origin = EXCLUDED.origin, misses = 0, "
        "proposed_task = CASE WHEN EXCLUDED.status = 'proposed' THEN repo_rule.proposed_task END, updated_at = now() "
        "RETURNING id",
        (repo, text, status),
    ).fetchone()
    assert row is not None
    return row[0]


def give_back(conn: Connection, rule_id: int) -> None:
    """A task ended without merging, so the rule it proposed waits again."""
    conn.execute(
        "UPDATE planner.repo_rule SET status = 'rule', proposed_task = NULL, updated_at = now() "
        "WHERE id = %s AND status = 'proposed'",
        (rule_id,),
    )


def paid_by(conn: Connection, rule_id: int, goal_id: str) -> None:
    """A rule that names no goal takes the goal of the task that added it, which pays for checking it."""
    conn.execute(
        "UPDATE planner.repo_rule SET goal_id = %s, updated_at = now() WHERE id = %s AND goal_id IS NULL",
        (goal_id, rule_id),
    )


def keep(conn: Connection, ids: Collection[int]) -> None:
    """The file says these rules."""
    conn.execute(
        "UPDATE planner.repo_rule SET status = 'kept', misses = 0, updated_at = now() WHERE id = ANY(%s)", (list(ids),)
    )


def miss(conn: Connection, rule_id: int) -> None:
    """A merged pull request lacks the rule it was asked to add. It may only have skipped it, so the rule waits for the
    next run, and one Muxxy chose is removed at MAX_MISSES. A person's decision waits every time: only a person takes
    it back."""
    conn.execute(
        "UPDATE planner.repo_rule SET misses = misses + 1, updated_at = now(), "
        "status = CASE WHEN misses + 1 >= %(most)s AND origin <> 'decision' THEN 'removed' ELSE 'rule' END, "
        "proposed_task = CASE WHEN misses + 1 >= %(most)s AND origin <> 'decision' THEN proposed_task END "
        "WHERE id = %(id)s",
        {"most": MAX_MISSES, "id": rule_id},
    )


def remove(conn: Connection, ids: Collection[int]) -> None:
    """A person took these rules out of the file, or replaced them. No run gets one again."""
    conn.execute("UPDATE planner.repo_rule SET status = 'removed', updated_at = now() WHERE id = ANY(%s)", (list(ids),))
