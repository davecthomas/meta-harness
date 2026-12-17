# Created by the meta-harness in run t-dbf9b5290b93:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""A split's parts in a tracker with no parents: GitHub and the own tracker create them as they always did.

A Jira split's parts go under the original's parent (tests/planner/test_planning.py and tests/trackers/
test_jira.py prove that, and a refused parent). Here the original has no parent to pass on, so no adapter is
asked for one, and an adapter given one anyway creates the same issue.
"""

import contextlib
from types import SimpleNamespace

import psycopg
import pytest

from meta_harness import db, migrations
from meta_harness.planner import closing, issue_builder, split_issue, splits, sweep
from meta_harness.trackers.base import DONE, TrackerError
from meta_harness.trackers.router import WithOwn
from meta_harness.trackers import GitHubTracker, OwnTracker

from .test_goal_met import Tasks, _check, _goal, _issue, store  # noqa: F401 - a fixture
from .test_planner import Events

REPO = "o/r"
GOAL = {"id": "g-split-no-parent", "label": "meta-harness:goal-split"}
BODY = "Build {}.\n\nPaths: console\n\n## Acceptance checks\n\n- make test\n"
PARTS = [(title, BODY.format(title)) for title in ("One", "Two")]


class Apps:
    """GitHub as the adapter calls it: the original issue 7, and each issue created after it numbered on."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.next = 7

    async def call(self, repo, permissions, method, path, **kwargs):
        self.calls.append((method, path, kwargs.get("json")))
        if method == "POST" and path == f"/repos/{repo}/issues":
            self.next += 1
            return {"number": self.next, "title": kwargs["json"]["title"], "body": "", "state": "open", "labels": []}
        if method == "GET" and path == f"/repos/{repo}/issues/7":
            return {"number": 7, "title": "Too big", "body": "", "state": "open", "labels": []}
        return {}


class Recording:
    """An adapter, with the keyword arguments each create_issue call was given."""

    def __init__(self, adapter) -> None:
        self.adapter = adapter
        self.asked: list[dict] = []

    def __getattr__(self, name):
        return getattr(self.adapter, name)

    async def create_issue(self, repo, title, body, labels, **kwargs):
        self.asked.append(kwargs)
        return await self.adapter.create_issue(repo, title, body, labels, **kwargs)


@pytest.fixture
def split(monkeypatch):
    """split_issue with the split's claim and record kept in memory."""
    recorded: list[list[str]] = []
    # Only split_issue's own connections: the own tracker keeps its issues in Postgres.
    monkeypatch.setattr(split_issue, "db", SimpleNamespace(session=lambda *_, **kw: contextlib.nullcontext(None)))
    # No database here: each filing is made at once (test_filings.py covers filing once).
    monkeypatch.setattr(issue_builder.filings, "once", lambda key, writer, repo, text, create, *a, **k: create())
    monkeypatch.setattr(split_issue.store, "claim_split", lambda conn, goal_id, ref, failed_task=None: True)
    monkeypatch.setattr(split_issue.store, "record_split", lambda conn, ref, created, reason: recorded.append(created))

    async def run(original: str, tracker) -> tuple[list[str], Events]:
        events = Events()
        link = {"ref": original, "repo": REPO, "split_into": None}
        made = await split_issue.split_issue(GOAL, link, PARTS, tracker, events, "dave")
        assert recorded == [made]
        return made, events

    return run


async def test_a_github_split_creates_its_parts_with_no_parent_as_before(split):
    apps = Apps()
    tracker = Recording(GitHubTracker(apps))

    made, events = await split("github:o/r#7", tracker)

    assert made == ["github:o/r#8", "github:o/r#9"]
    assert tracker.asked == [{}, {}], "no parent is passed on when the original has none"
    created = [json for method, path, json in apps.calls if (method, path) == ("POST", "/repos/o/r/issues")]
    assert [sorted(fields) for fields in created] == [["body", "labels", "title"]] * 2
    assert [fields["title"] for fields in created] == ["One", "Two"]
    assert "issue_parent_refused" not in events.types()


@pytest.fixture
def own_db():
    # Only a database that cannot be reached skips this: any other failure is the test's to show.
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except psycopg.OperationalError as err:
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.mark.db
async def test_an_own_tracker_split_creates_its_parts_with_no_parent_as_before(own_db, split, unchecked_text):
    own = OwnTracker()
    original = await own.create_issue(REPO, "Too big", BODY.format("it all"), [])
    tracker = Recording(own)

    made, events = await split(original.ref, tracker)

    assert tracker.asked == [{}, {}], "no parent is passed on when the original has none"
    parts = [await own.read(ref) for ref in made]
    assert [(p.title, p.repo, p.parent) for p in parts] == [("One", REPO, None), ("Two", REPO, None)]
    assert "issue_parent_refused" not in events.types()


@pytest.mark.db
async def test_the_own_tracker_ignores_a_parent_it_is_given(own_db, unchecked_text):
    own = OwnTracker()

    plain = await own.create_issue(REPO, "One", BODY.format("one"), ["x"])
    under = await own.create_issue(REPO, "One", BODY.format("one"), ["x"], parent="mh:i-000000000000")

    assert under.parent is None is plain.parent
    keep = ("repo", "title", "body", "labels", "state", "checks", "paths", "parent")
    assert [getattr(under, k) for k in keep] == [getattr(plain, k) for k in keep]


class Fake:
    """A GitHub-like adapter that records its writes and can refuse them."""

    scheme = "github"
    writes_progress = False

    def __init__(self, fail: str = "", scheme: str = "github") -> None:
        self.scheme = scheme
        self.sent: list[tuple] = []
        self.fail = fail

    async def comment(self, ref, body):
        if self.fail == "comment":
            raise TrackerError("refused")
        self.sent.append(("comment", ref))
        return "url"

    async def set_status(self, ref, status):
        if self.fail == "close":
            raise TrackerError("refused")
        self.sent.append(("status", ref, status))
        return True


def _links() -> list[dict]:
    return [
        {"ref": "github:o/r#7", "state": "open", "split_into": ["github:o/r#8"], "goal_id": "g"},
        {"ref": "github:o/r#8", "state": "closed", "split_into": None},
    ]


def _keeps(monkeypatch, links: list[dict]) -> list[tuple]:
    """The closing comments kept on the links, as closing.py keeps them in the database."""
    kept: list[tuple] = []

    def keep(ref, said):
        kept.append((ref, said))
        for link in links:
            if link["ref"] == ref:
                link["closing_said"] = said

    monkeypatch.setattr(closing, "_keep", keep)
    return kept


async def test_a_replaced_issue_is_commented_then_closed_on_github_for_a_withown_goal():
    adapter = Fake()
    tracker = WithOwn(adapter, Fake(scheme="own"))

    closed = await splits.close_done(tracker, _links())

    assert closed == ["github:o/r#7"]
    assert adapter.sent == [("comment", "github:o/r#7"), ("status", "github:o/r#7", DONE)]


async def test_a_failed_comment_leaves_the_split_open_and_the_next_sweep_comments_and_closes_it(monkeypatch):
    links = _links()
    kept = _keeps(monkeypatch, links)
    adapter = Fake("comment")
    tracker = WithOwn(adapter, Fake(scheme="own"))

    assert await splits.close_done(tracker, links) == []
    assert adapter.sent == [] and kept == [], "the issue was not closed, so the next sweep finds it open"

    adapter.fail = ""
    assert await splits.close_done(tracker, links) == ["github:o/r#7"]
    assert adapter.sent == [("comment", "github:o/r#7"), ("status", "github:o/r#7", DONE)]


async def test_a_close_refused_after_the_comment_is_tried_again_without_the_comment(monkeypatch):
    links = _links()
    kept = _keeps(monkeypatch, links)
    adapter = Fake("close")
    tracker = WithOwn(adapter, Fake(scheme="own"))

    assert await splits.close_done(tracker, links) == []
    assert adapter.sent == [("comment", "github:o/r#7")]
    assert kept == [("github:o/r#7", "Closed: the issues it was split into are all done (#8).")]

    adapter.fail = ""
    assert await splits.close_done(tracker, links) == ["github:o/r#7"]
    assert adapter.sent == [("comment", "github:o/r#7"), ("status", "github:o/r#7", DONE)], "commented once"


async def test_a_split_is_announced_on_github_for_a_withown_goal():
    adapter = Fake()
    tracker = WithOwn(adapter, Fake(scheme="own"))

    await splits.announce(tracker, "github:o/r#7", ["github:o/r#8", "github:o/r#9"], goal_id="g", by="dave")

    assert adapter.sent == [("comment", "github:o/r#7")]


class Board(Fake):
    """The adapter with an open list: the split issue 7 stays listed until a close reaches it."""

    def __init__(self, fail: str = "") -> None:
        super().__init__(fail)
        self.open = [_issue(7)]
        self.open[0].ref = "github:o/r#7"

    async def set_status(self, ref, status):
        done = await super().set_status(ref, status)
        self.open = [i for i in self.open if i.ref != ref]
        return done

    async def list_open(self, repo, label):
        return self.open


def _held(part_state: str) -> list[dict]:
    return [
        {"ref": "github:o/r#7", "state": "open", "split_into": ["github:o/r#8"], "goal_id": "g-test"},
        {"ref": "github:o/r#8", "state": part_state, "split_into": None, "goal_id": "g-test"},
    ]


def _sweep_links(state):
    state["others"] = {link["ref"]: link for link in state["links"]}


async def test_a_goal_whose_only_open_issue_is_a_finished_split_is_met_and_the_split_is_closed(store):  # noqa: F811
    store["links"] = _held("closed")
    _sweep_links(store)
    adapter = Board()

    assert await splits.close_done(adapter, store["links"]) == ["github:o/r#7"]
    result, _ = await _check(_goal(), tracker=adapter)

    assert result.met and store["updates"] == ["g-test"]
    assert ("status", "github:o/r#7", DONE) in adapter.sent and adapter.open == []


async def test_a_split_with_an_open_part_keeps_its_goal_active(store):  # noqa: F811
    store["links"] = _held("open")
    _sweep_links(store)
    adapter = Board()

    assert await splits.close_done(adapter, store["links"]) == []
    result, _ = await _check(_goal(), tracker=adapter)

    assert not result.met and store["updates"] == []


async def test_a_failed_comment_leaves_the_split_open_in_its_tracker_for_the_next_sweep(store, monkeypatch):  # noqa: F811
    store["links"] = _held("closed")
    _sweep_links(store)
    kept = _keeps(monkeypatch, store["links"])
    adapter = Board("comment")

    assert await splits.close_done(adapter, store["links"]) == []
    assert [i.ref for i in adapter.open] == ["github:o/r#7"] and kept == [], "no close without its comment"

    adapter.fail = ""
    assert await splits.close_done(adapter, store["links"]) == ["github:o/r#7"]
    assert adapter.sent == [("comment", "github:o/r#7"), ("status", "github:o/r#7", DONE)] and adapter.open == []


async def test_a_refused_close_leaves_the_goal_met_and_the_next_sweep_tries_again(store, monkeypatch):  # noqa: F811
    store["links"] = _held("closed")
    _sweep_links(store)
    _keeps(monkeypatch, store["links"])
    adapter = Board("close")
    adapter.open = [_issue(7)]
    adapter.open[0].ref = "github:o/r#7"

    assert await splits.close_done(adapter, store["links"]) == []
    result, _ = await _check(_goal(), tracker=adapter)
    assert result.met and adapter.open, "the tracker still lists the split issue open"

    adapter.fail = ""
    saved = []
    monkeypatch.setattr(sweep, "_close_link", lambda ref: saved.append(ref) or "2026-12-11T10:00:00+00:00")

    async def nothing(*args, **kwargs):
        return []

    monkeypatch.setattr(sweep, "_watch_canceled_pull_requests", nothing)
    monkeypatch.setattr(sweep.tracker_progress, "write", nothing)
    adapter.read = lambda ref: _read(adapter, ref)
    met = {**_goal("met")}
    for link in store["links"]:
        link["task_id"] = None

    follow = await sweep.follow_up_goal(met, adapter, Tasks(), Events())

    assert adapter.open == [] and adapter.sent == [("comment", "github:o/r#7"), ("status", "github:o/r#7", DONE)]
    assert follow.closed == ["github:o/r#7"] and saved == ["github:o/r#7"]


async def _read(adapter, ref):
    return SimpleNamespace(ref=ref, state="open" if adapter.open else "closed", title="t", labels=[])
