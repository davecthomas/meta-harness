"""A Muxxy dev's change to Muxxy's own repo, for the tests of who may merge it: the people, a pull request whose commits
a fake code host holds, and the planner's own answer on whose change it is, worked out from the database."""

import asyncio
import uuid
from typing import Any

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import clients, code_hosts, db
from meta_harness.planner import change_authors, muxxy_devs, trust
from meta_harness.run_service import activities, change_gate
from meta_harness.run_service.shared import ApprovalDue, ApprovalRequest, MergeRequest, MergeResult
from meta_harness.tasks import approvals, pushes
from meta_harness.work import Work

from tests import goal_rows
from tests.planner.test_change_authors import NOT_DRAWN, OWN, Jira
from tests.planner.test_trust import PAT, ROOT_USER, SAM, _record

WORKS = Work.for_deployment("the tests of who may merge a Muxxy dev's change")
READ, NOT_READ = "src/meta_harness/display.py", "src/meta_harness/planner/titles.py"
PROTECTED = "src/meta_harness/planner/muxxy_devs.py"


class Host:
    """The pull request's commits: each is the change it makes, by file."""

    def __init__(self) -> None:
        self.commits: dict[str, dict[str, str]] = {}
        self.parents: dict[str, str] = {}
        self.renamed: dict[str, str] = {}
        self.head = self.commit({READ: "+one"})
        self.state = "open"
        self.merges: list[str] = []
        self.fails: str | None = None
        # The commit bringing the base in makes, when the base moved.
        self.base_in: str | None = None

    def commit(self, change: dict[str, str], on: str = "") -> str:
        """A commit whose whole change is this, on another. It is not on the pull request until `head` names it."""
        sha = uuid.uuid4().hex + uuid.uuid4().hex[:8]
        self.commits[sha], self.parents[sha] = change, on
        return sha

    def push(self, change: dict[str, str]) -> str:
        """A commit pushed to the pull request, by anyone."""
        self.head = self.commit(change, self.head)
        return self.head

    def _reads(self, what: str) -> None:
        if self.fails == what:
            raise code_hosts.CodeHostError(f"GitHub answered 502 for {what}")

    async def read_pull_request(self, repo: str, number: int) -> code_hosts.PullRequest:
        self._reads("the pull request")
        url = f"https://github.com/{repo}/pull/{number}"
        return code_hosts.PullRequest(repo, number, url, self.state, self.head, "", base="main")

    async def pull_request_files(self, repo: str, number: int) -> list[dict]:
        self._reads("the files")
        return [
            {"path": path, "previous_path": self.renamed.get(path), "status": "modified", "additions": 1, "deletions": 0}
            for path in sorted(self.commits[self.head])
        ]  # fmt: skip

    async def moved_files(self, repo: str, base: str, before: str, after: str) -> list[str] | None:
        if self.fails == "the diff" or before not in self.commits:
            return None
        old, new = self.commits[before], self.commits[after]
        return sorted(path for path in old.keys() | new.keys() if old.get(path) != new.get(path))

    async def parent_of(self, repo: str, sha: str) -> str:
        return self.parents[sha]

    async def merge_pull_request(self, repo, number, head_sha, base=None, kind="", provenance=None):
        if self.base_in:
            self.head, self.base_in = self.base_in, None
            return "head_changed", "", self.head, f"{code_hosts.BROUGHT} main into the branch: 1 new commits"
        if head_sha != self.head:
            return "head_changed", "", self.head, "pushed after"
        self.merges.append(head_sha)
        self.state = "merged"
        return "merged", "m" * 40, head_sha, ""


class World:
    """One Muxxy dev's change, and everyone who may press on it."""

    def __init__(self, conn: Any, host: Host, jira: Jira) -> None:
        self.conn, self.host, self.jira = conn, host, jira
        self.events: list[tuple[str, dict]] = []
        self.planner_fails: Exception | None = None

    def task(self, owner: str | None = PAT, author: str = PAT, ref: str = "", **more: Any) -> str:
        """A task whose reviewed pull request is on Muxxy's repo, pushed by Muxxy, from an issue this person wrote."""
        ref = ref or self.jira.add(author)
        self.ref = ref
        goal = None
        if owner is not None:
            goal = "g-" + uuid.uuid4().hex[:12]
            goal_rows.insert(self.conn, owner, goal_id=goal, repos=[OWN], label=goal, **more)
            self.conn.execute(
                "INSERT INTO planner.issue_link (ref, goal_id, repo, state, depends_on) VALUES (%s, %s, %s, 'open', '{}')",
                (ref, goal, OWN),
            )
        task = "t-" + uuid.uuid4().hex[:12]
        self.conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, name, "
            "description, acceptance_checks, status, pr_url, head_sha) VALUES (%s, %s, %s, %s, 'bug', %s, 0, 'Fix it', "
            "'fix', 'Do it.', '[]', 'ready', %s, %s)",
            (task, task, ref, OWN, goal, self.url(task), self.host.head),
        )
        self.goal = goal
        self.muxxy_pushed(task)
        return task

    @staticmethod
    def url(task: str) -> str:
        return f"https://github.com/{OWN}/pull/{int(task[2:8], 16) % 90_000 + 1}"

    def muxxy_pushed(self, task: str) -> None:
        """Muxxy itself pushed the head the pull request has."""
        pushes.keep(self.conn, task, self.host.head, self.host.parents[self.host.head])

    def fix(self, task: str, change: dict[str, str]) -> str:
        """A fix run of Muxxy's pushed this change."""
        head = self.host.push(change)
        self.muxxy_pushed(task)
        return head

    def approve(self, task: str, who: str = ROOT_USER, as_: str = approvals.SYSADMIN, yolo: bool = False) -> None:
        """Records this person's approval of the change as it is now, as their press does."""
        with WORKS.run():
            standing = change_gate.ask_standing(task)
            change = asyncio.run(change_gate.change_facts.read(self.url(task)))
            need = asyncio.run(change_gate.need_of(task, standing, change))
        approver = approvals.Approver(who, as_)
        words, authors = standing.words, standing.authors
        approvals.approve(self.conn, task, approver, change.shown, words, need.who, need.why, authors, yolo)

    def merge(self, task: str, **fields: Any) -> MergeResult:
        """What the merge activity answers for the change at the head it has now."""
        request = MergeRequest(
            **{
                "task_id": task,
                "repo": OWN,
                "pr_url": self.url(task),
                "branch": "mh/t",
                "base": "main",
                "head_sha": self.host.head,
                "kind": "fix",
                "goal_id": self.goal or "",
                **fields,
            }
        )
        return asyncio.run(ActivityEnvironment().run(activities.merge_pr, request))

    def due(self, task: str) -> ApprovalDue:
        """What the workflow is told once the change's review passed."""
        request = ApprovalRequest(task_id=task, pr_url=self.url(task))
        return asyncio.run(ActivityEnvironment().run(change_gate.approval_due, request))

    def row(self, task: str) -> dict[str, Any]:
        found = approvals.get(self.conn, task)
        assert found is not None
        return found

    def entries(self, dev: str = PAT) -> list[tuple[str, bool]]:
        """The dev's trust record, oldest first: each outcome and whether it was a YOLO."""
        rows = self.conn.execute(
            "SELECT outcome, yolo FROM planner.trust_record WHERE dev = %s ORDER BY id", (dev,)
        ).fetchall()
        return [(row[0], bool(row[1])) for row in rows]

    def told(self, kind: str) -> list[dict]:
        return [payload for name, payload in self.events if name == kind]


@pytest.fixture
def world(people, monkeypatch) -> World:
    """Muxxy's own repo is OWN, PAT and SAM are new Muxxy devs, and nothing is drawn for a spot check."""
    host, jira = Host(), Jira()
    jira.adapter = lambda scheme: jira if scheme == "jira" else None  # type: ignore[attr-defined]
    made = World(people, host, jira)

    class Planner:
        def change_standing(self, task_id: str) -> dict:
            if made.planner_fails:
                raise made.planner_fails
            with db.session(WORKS, autocommit=True) as conn:
                task = change_authors.task_of(conn, task_id)
            assert task is not None, f"no task {task_id}"
            return asyncio.run(change_authors.standing(task, jira)).as_answer()

        def get(self, goal_id: str) -> dict:
            row = people.execute("SELECT autonomy FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
            return {"id": goal_id, "autonomy": row[0]}

    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    monkeypatch.setattr(muxxy_devs, "_edited", {})
    monkeypatch.setattr(trust, "spot_check", NOT_DRAWN)
    monkeypatch.setattr(clients, "planner", lambda strict=False: Planner())
    for name in ("read_pull_request", "pull_request_files", "moved_files", "parent_of", "merge_pull_request"):
        monkeypatch.setattr(code_hosts.GitHub, name, staticmethod(getattr(host, name)))
    monkeypatch.setattr(activities.events, "emit", lambda kind, payload=None, **k: made.events.append((kind, payload)))
    people.execute("DELETE FROM planner.github_connection")
    return made


__all__ = ["NOT_READ", "OWN", "PAT", "PROTECTED", "READ", "ROOT_USER", "SAM", "Host", "World", "_record", "world"]
