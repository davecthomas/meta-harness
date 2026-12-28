"""What people decided about a repo, and the rule each decision puts into its root rules file
(docs/specs/repo-decisions.md).

A decision comes from Agent Chat, where the ADR agent wrote it and a person saved it. It has a title, what stands now,
why, and one rule for the file. The rule is one of the repo's rules (planner/repo_rules.py), so it goes the way a
learned rule goes, with three differences: it is a rule from the moment it is saved, every run is given it until the
file says it, and a run that skips it never ends it.

A decision can take the place of another one, or of a line of the file. The other decision's rule then reaches no run,
and the run that writes the new rule takes the old line out.

A decision names no goal and no task, so the row rules hold no part of it: decisions_api.py checks who may read or
make one, and this module reads and writes as the deployment.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import call_provenance, db, errors, work
from meta_harness.planner import repo_rules

# Every page that shows decisions reads them again at this event. It says only which repo.
CHANGED = "repo_decision_changed"
# Where a decision's rule is, by the rule's status.
PLACES = {
    repo_rules.WAITING: "waiting",
    repo_rules.PROPOSED: "pull_request",
    repo_rules.KEPT: "in_file",
    repo_rules.REMOVED: "taken_out",
}
REPLACED = "replaced"
# The file a repo with none is given.
FILE = "AGENTS.md"
TAKEN = "Another decision already took the place of one you chose to replace. Ask the ADR agent to look again."
NO_LINE = "{file} no longer has a line you chose to replace. Ask the ADR agent to look again."


@dataclass(frozen=True)
class New:
    """A decision a person saved. key: the save it came from. said_by: the line of the file that says the rule already,
    when the ADR agent named one. replaces: the decisions it takes the place of. lines: the file's lines it does.
    post: the post in the person's room it was made from. made_by: the model call that wrote it."""

    key: str
    repo: str
    title: str
    stands: str
    why: str
    rule: str
    decided_by: str
    heading: str = ""
    said_by: str = ""
    replaces: Sequence[str] = ()
    lines: Sequence[str] = ()
    post: str = ""
    made_by: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Standing:
    """What the ADR agent weighs a new decision against. file: the name of the repo's root rules file. text: what it
    said when a coding run last read it, or None when none has. decisions: the current ones, newest first."""

    file: str
    text: str | None
    decisions: list[dict[str, Any]]


def _session() -> Connection:
    return db.session(work.Work.for_deployment("the decisions people made for a repo"))


def _rows(conn: Connection, query: Any, *args: object) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(query, args).fetchall()


def changed(events: Any, repo: str) -> None:
    """Tells every open page that the repo's decisions, or where their rules are, changed."""
    events.emit(CHANGED, {"repo": repo})


def unlink_posts(conn: Connection, owner: str, posts: list[str]) -> None:
    """Keep repo decisions and their rules when the owner deletes the private discussion they link to."""
    conn.execute(
        "UPDATE planner.repo_decision SET post = '' WHERE decided_by = %s AND post = ANY(%s)",
        (owner, posts),
    )


def places(conn: Connection, repo: str) -> list[tuple]:
    """Where the rule of each of the repo's decisions is, to tell whether any moved."""
    return conn.execute(
        "SELECT d.id, r.status, r.proposed_task FROM planner.repo_decision d "
        "JOIN planner.repo_rule r ON r.id = d.rule_id WHERE d.repo = %s ORDER BY d.id",
        (repo,),
    ).fetchall()


def _old_lines(old: dict[str, Any]) -> list[str]:
    """What the file says, or may soon say, because of a decision that is being replaced: its rule once a run was asked
    to write it, and the lines that rule has yet to take the place of."""
    if old["status"] == repo_rules.KEPT:
        return [old["rule"]]
    if old["status"] == repo_rules.PROPOSED:
        return [old["rule"], *old["lines"]]
    return list(old["lines"]) if old["status"] == repo_rules.WAITING else []


def save(new: New) -> str:
    """Keeps the decision and its rule, and returns its id. The same save sent again returns the decision it made.

    Raises:
        errors.NotNow: A decision or a line it takes the place of is no longer there."""
    with _session() as conn:
        # One save at a time for a repo, so two never replace the same decision.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('repo_decision:' || %s, 0))", (new.repo,))
        before = conn.execute(
            "SELECT id FROM planner.repo_decision WHERE decided_by = %s AND key = %s", (new.decided_by, new.key)
        ).fetchone()
        if before:
            return before[0]
        kept = conn.execute("SELECT text, path FROM planner.repo_guidance WHERE repo = %s", (new.repo,)).fetchone()
        file, name = kept or ("", "")
        old = _rows(
            conn,
            "SELECT d.id, d.lines, d.rule_id, r.text AS rule, r.status FROM planner.repo_decision d "
            "JOIN planner.repo_rule r ON r.id = d.rule_id "
            "WHERE d.repo = %s AND d.id = ANY(%s) AND d.replaced_by IS NULL",
            new.repo,
            list(new.replaces),
        )
        if len(old) != len(set(new.replaces)):
            raise errors.NotNow(TAKEN)
        if not all(repo_rules.says(file, line) for line in new.lines):
            raise errors.NotNow(NO_LINE.format(file=name or FILE))
        old_lines = [line for one in old for line in _old_lines(one)]
        lines = [line for line in dict.fromkeys([*new.lines, *old_lines]) if line != new.rule]
        said = repo_rules.says(file, new.rule) or bool(new.said_by and repo_rules.says(file, new.said_by))
        rule_id = repo_rules.decide(conn, new.repo, new.rule, said=said and not lines, replaces=bool(lines))
        made = uuid4().hex
        conn.execute(
            "INSERT INTO planner.repo_decision "
            "(id, key, repo, title, stands, why, rule_id, heading, lines, decided_by, post, made_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                made,
                new.key,
                new.repo,
                new.title,
                new.stands,
                new.why,
                rule_id,
                new.heading,
                lines,
                new.decided_by,
                new.post,
                Jsonb(dict(new.made_by)),
            ),
        )
        conn.execute(
            "UPDATE planner.repo_decision SET replaced_by = %s WHERE id = ANY(%s)", (made, [o["id"] for o in old])
        )
        # A rule two decisions share goes on while either one stands.
        left = conn.execute(
            "SELECT DISTINCT rule_id FROM planner.repo_decision WHERE rule_id = ANY(%s) AND replaced_by IS NULL",
            ([o["rule_id"] for o in old],),
        ).fetchall()
        repo_rules.remove(conn, {o["rule_id"] for o in old} - {row[0] for row in left})
    return made


def behind(conn: Connection, rule_ids: Collection[int]) -> dict[int, dict[str, Any]]:
    """What a run is told of the decision behind each rule: which one it is, the heading its rule goes under and the
    lines it takes the place of. The newest, when several decisions have the same rule."""
    rows = _rows(
        conn,
        "SELECT DISTINCT ON (rule_id) rule_id, id AS decision, title, heading, lines FROM planner.repo_decision "
        "WHERE rule_id = ANY(%s) AND replaced_by IS NULL ORDER BY rule_id, decided_at DESC",
        list(rule_ids),
    )
    return {row.pop("rule_id"): row for row in rows}


def _outside(conn: Connection, repo: str) -> list[dict[str, Any]]:
    """The repo's decided rules the file is not known to say yet, oldest first, each with its decision."""
    rules = _rows(
        conn,
        "SELECT id, text, origin FROM planner.repo_rule "
        "WHERE repo = %s AND origin = 'decision' AND status IN ('rule', 'proposed') ORDER BY id",
        repo,
    )
    decided = behind(conn, [rule["id"] for rule in rules])
    return [{**rule, **decided[rule["id"]]} for rule in rules if rule["id"] in decided]


def in_force(repo: str) -> list[dict[str, Any]]:
    """The rules every run in the repo is given, since people decided them and the file does not say them yet."""
    with _session() as conn:
        return _outside(conn, repo)


def note_file(repo: str, text: str) -> bool:
    """Marks each decided rule that the file, as a run just read it, says word for word: no run is asked to add it, and
    no model is asked whether it is there. Whether any was."""
    with _session() as conn:
        said = [r["id"] for r in _outside(conn, repo) if repo_rules.settled(text, r["text"], r["lines"])]
        repo_rules.keep(conn, said)
    return bool(said)


def unfinished(conn: Connection, rule_ids: Collection[int], text: str) -> set[int]:
    """The rules whose old lines the file still says, whatever else it says: their run did half of what it was asked."""
    return {
        rule_id
        for rule_id, decision in behind(conn, rule_ids).items()
        if any(repo_rules.says(text, line) for line in decision["lines"])
    }


def standing(repo: str) -> Standing:
    """The repo's rules file and its current decisions. The caller has checked that the person may start a goal there."""
    with _session() as conn:
        kept = conn.execute(
            "SELECT text, path FROM planner.repo_guidance WHERE lower(repo) = lower(%s)", (repo,)
        ).fetchone()
    text, path = kept or (None, "")
    found = listed([repo.lower()], "")
    return Standing(path or FILE, text, found[0]["decisions"] if found else [])


def listed(readable: Collection[str] | None, person: str, replaced: bool = False) -> list[dict[str, Any]]:
    """Each repo that has decisions, by name, with its decisions, newest first. readable: the repos the person may
    read, lowercased, or None for every repo. replaced: with the decisions another one took the place of.

    `task_id` is the task whose pull request holds the rule, for the caller to turn into the pull request."""
    with _session() as conn:
        rows = _rows(
            conn,
            "SELECT d.id, d.repo, d.title, d.stands, d.why, r.text AS rule, d.heading, d.lines, d.decided_by, "
            "d.decided_at, d.post, d.made_by, d.replaced_by, r.status, r.proposed_task, "
            "coalesce(nullif(g.path, ''), %s) AS file "
            "FROM planner.repo_decision d JOIN planner.repo_rule r ON r.id = d.rule_id "
            "LEFT JOIN planner.repo_guidance g ON g.repo = d.repo "
            "WHERE %s::text[] IS NULL OR lower(d.repo) = ANY(%s) ORDER BY lower(d.repo), d.decided_at DESC, d.id",
            FILE,
            None if readable is None else list(readable),
            None if readable is None else list(readable),
        )
    titles = {row["id"]: row["title"] for row in rows}
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row["replaced_by"] and not replaced:
            continue
        by = row["replaced_by"]
        held = found.setdefault(row["repo"], {"repo": row["repo"], "file": row["file"], "decisions": []})
        held["decisions"].append(
            {
                **{key: row[key] for key in ("id", "title", "stands", "why", "rule", "heading", "lines", "decided_by")},
                "decided_at": row["decided_at"].isoformat(),
                "place": REPLACED if by else PLACES[row["status"]],
                "task_id": row["proposed_task"] if not by and row["status"] == repo_rules.PROPOSED else None,
                "replaces": [{"id": o["id"], "title": o["title"]} for o in rows if o["replaced_by"] == row["id"]],
                "replaced_by": {"id": by, "title": titles[by]} if by else None,
                "provenance": call_provenance.shown(row["made_by"]),
                # The room it was made in is private to the person who made it.
                "post": row["post"] if row["decided_by"] == person else "",
            }
        )
    return list(found.values())
