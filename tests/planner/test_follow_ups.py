"""A merged pull request's follow-up findings become issues ready to pick up, one for each theme, and a finding
filed before goes on its open issue. No tracker, database, code host or event service is called."""

import asyncio
import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import code_hosts, fallback, issue_text, outbound
from meta_harness.planner import completing, filings, follow_ups, issue_builder, sizing, splits, themes, wakes
from meta_harness.trackers.base import MOVED, THERE, UNSET, Issue, Ready, TrackerError

from .test_issue_builder import spied
from .test_planner import Events as Recorded

PR = "https://github.com/o/r/pull/9"
# The pull request a task's new work opened after the first one merged, or after it was closed.
SECOND = "https://github.com/o/r/pull/12"
AT = datetime(2026, 12, 1, tzinfo=UTC)
LATER = {"path": "lib.py", "line": 4, "body": "`load` reads the file twice."}
FINDINGS = [
    {"path": "app.py", "line": 3, "body": "Off by one."},
    {"path": "app.py", "line": 9, "body": "One more case the rule misses."},
    {"path": None, "line": None, "body": "The README does not say this."},
]
THEMES = {
    "security_alerts": "muxxy-health-security",
    "repos": {
        "o/r": {
            "default": "muxxy-planner",
            "themes": [
                {"label": "muxxy-console", "paths": ["console"]},
                {"label": "muxxy-planner", "paths": ["src/planner", "app.py"]},
                {"label": "muxxy-runs", "paths": ["src/runs"]},
            ],
        }
    },
}


def _events(follow: list[int], merged: bool = True) -> list[dict]:
    found = [
        {"position": 1, "event_type": "review_submitted", "payload": {"findings": [FINDINGS[0]]}},
        {"position": 2, "event_type": "pull_request_reviewed", "payload": {"round": 1, "follow_ups": []}},
        {"position": 3, "event_type": "review_submitted", "payload": {"findings": FINDINGS}},
        {"position": 4, "event_type": "pull_request_reviewed", "payload": {"round": 2, "follow_ups": follow}},
    ]
    if merged:
        found.append({"position": 5, "event_type": "pull_request_merged", "payload": {"pr_url": PR}})
    return found


def _rounds(*rounds: tuple[list[dict], list[int]], pr_url: str = PR, also: tuple[dict, ...] = ()) -> list[dict]:
    """A review of several rounds, each its findings and which of them (from 1) are follow-ups, then the merge."""
    found, at = [], 0
    for n, (findings, follow) in enumerate(rounds, 1):
        found += [
            {"position": at + 1, "event_type": "review_submitted", "payload": {"findings": findings}},
            {"position": at + 2, "event_type": "pull_request_reviewed", "payload": {"round": n, "follow_ups": follow}},
        ]
        at += 2
    return [*found, *also, {"position": at + 1, "event_type": "pull_request_merged", "payload": {"pr_url": pr_url}}]


def _pull(
    pr_url: str, start: int, finding: dict, round_no: int, hours: int, end: str | None = "pull_request_merged"
) -> list[dict]:
    """One pull request of a task, from position START and HOURS after AT: its opening, a review round that left
    FINDING as a follow-up, and its end, if it had one recorded (a start over closes it with none)."""
    at = (AT + timedelta(hours=hours)).isoformat()
    found = [
        {"position": start, "event_type": "pull_request_opened", "payload": {"pr_url": pr_url}, "time_utc": at},
        {"position": start + 1, "event_type": "review_submitted", "payload": {"findings": [finding]}, "time_utc": at},
        {
            "position": start + 2,
            "event_type": "pull_request_reviewed",
            "payload": {"round": round_no, "follow_ups": [1]},
            "time_utc": at,
        },
    ]
    if end:
        found.append({"position": start + 3, "event_type": end, "payload": {"pr_url": pr_url}, "time_utc": at})
    return found


def test_each_merged_pull_request_of_a_task_has_only_its_own_rounds_follow_ups():
    """A task reopened after its first pull request merged opens a second one, and each one's rounds are its own."""
    reopened = [*_pull(PR, 1, FINDINGS[0], 1, 0), *_pull(SECOND, 5, LATER, 2, 3)]

    assert follow_ups.merged(reopened) == [PR, SECOND]
    assert follow_ups.left(reopened, PR) == (PR, [FINDINGS[0]])
    assert follow_ups.left(reopened, SECOND) == (SECOND, [LATER])
    assert follow_ups.left(reopened) == (SECOND, [LATER]), "by default, the latest"
    assert follow_ups.merged(reopened, AT + timedelta(hours=2)) == [SECOND], "only those merged since"
    # With no record of either opening, a pull request's rounds start after the end of the one before it.
    unopened = [e for e in reopened if e["event_type"] != "pull_request_opened"]
    assert (follow_ups.left(unopened, PR), follow_ups.left(unopened, SECOND)) == (
        (PR, [FINDINGS[0]]),
        (SECOND, [LATER]),
    )


@pytest.mark.parametrize("first_end", ["pull_request_closed", None])
def test_a_restarted_tasks_merged_pull_request_leaves_out_the_closed_ones_rounds(first_end):
    """Started over, the task's first pull request was closed, by a person or by the start over, and its code is
    gone. Only the second one's rounds are the follow-ups of its merge."""
    restarted = [*_pull(PR, 1, FINDINGS[0], 1, 0, end=first_end), *_pull(SECOND, 5, LATER, 2, 3)]

    assert follow_ups.merged(restarted) == [SECOND]
    assert follow_ups.left(restarted) == (SECOND, [LATER])


def test_the_follow_ups_are_the_ones_the_reviews_left_on_a_pull_request_that_merged():
    assert follow_ups.left(_events([2, 3])) == (PR, [FINDINGS[1], FINDINGS[2]])
    assert follow_ups.left(_events([])) == (PR, [])
    assert follow_ups.left(_events([2, 3], merged=False)) == ("", []), "nothing is filed for an unmerged one"


def test_a_follow_up_raised_only_in_the_first_of_three_rounds_is_kept_once():
    """PR #992's round 2 raised a finding that round 3 did not repeat, and only the last round's were filed."""
    board = {"path": "src/board.py", "line": 442, "body": "`waiting_for` drops a task that has two holds."}
    reworded = {"path": "src/board.py", "line": 450, "body": "When a task has two holds, `waiting_for` loses one."}
    blocking = {"path": "src/api.py", "line": 7, "body": "The route returns 500."}
    later = {"path": "src/api.py", "line": 30, "body": "`limit` is never checked."}

    found = follow_ups.left(_rounds(([blocking, board], [2]), ([reworded], [1]), ([later], [1])))

    assert found == (PR, [board, later]), "a finding raised again is kept once, as first raised"


def test_a_follow_up_raised_again_as_blocking_or_dismissed_is_left_out():
    """The merge waited for the blocking one, so it was fixed or set aside; an operator dismissed the other."""
    first = {"path": "src/a.py", "line": 3, "body": "`parse` swallows the error."}
    other = {"path": "src/b.py", "line": 8, "body": "No test covers `retry`."}
    dismissed = {"position": 2.5, "event_type": "finding_dismissed", "payload": {"round": 1, "finding": 2}}

    found = follow_ups.left(_rounds(([first, other], [1, 2]), ([first], []), also=(dismissed,)))

    assert found == (PR, [])


def test_a_security_reviews_verdict_is_no_rounds_whenever_it_came():
    """It is submitted the same way. Counting the submissions once gave each round another's findings."""
    other = {"event_type": "review_submitted", "payload": {"findings": [{"path": "ci.yml", "body": "A secret."}]}}
    for at in (0.5, 2.5, 4.5):
        assert follow_ups.left([*_events([2, 3]), {**other, "position": at}]) == (PR, [FINDINGS[1], FINDINGS[2]])


def test_one_finding_is_matched_by_its_file_and_the_code_it_names_however_it_is_worded():
    one = {"path": "src/board.py", "line": 442, "body": "`waiting_for` drops a task with two `holds`."}
    reworded = {"path": "/src/board.py", "line": 470, "body": "A task with two `holds` loses one in `waiting_for`."}
    another = {"path": "src/board.py", "line": 442, "body": "`waiting_for` has no test."}
    elsewhere = {**one, "path": "src/other.py"}

    assert follow_ups.key("O/R", one) == follow_ups.key("o/r", reworded)
    assert follow_ups.key("o/r", one) != follow_ups.key("o/r", another), "other names: another finding"
    assert follow_ups.key("o/r", one) != follow_ups.key("o/r", elsewhere), "another file: another finding"
    assert follow_ups.key("o/r", one) != follow_ups.key("o/s", one), "another repo: another finding"
    plain = {"path": "src/board.py", "line": 12, "body": "This loop never ends."}
    assert follow_ups.same(plain) == "src/board.py:line:12", "with no code named, its line tells it"
    assert follow_ups.same({**plain, "path": None}) == follow_ups.same({"body": "this loop, never ends"})


def test_the_issue_says_where_the_findings_came_from_and_names_each_ones_file_and_line():
    assert follow_ups.body(PR, [FINDINGS[1], FINDINGS[2]]) == (
        f"The review of {PR} left these findings as follow-ups. They did not block its merge.\n\n"
        "- `app.py` line 9: One more case the rule misses.\n"
        "- The README does not say this."
    )


def test_the_issue_ends_with_a_check_for_each_finding_and_its_paths_so_a_goal_can_take_it_in():
    ending = follow_ups.ending([FINDINGS[1], FINDINGS[2], {"path": "src/x.py", "body": "Y."}])

    assert issue_text.acceptance_checks(ending) == [
        "The finding on `app.py` line 9 no longer applies.",
        'The finding "The README does not say this." no longer applies.',
        "The finding on `src/x.py` no longer applies.",
    ]
    assert issue_text.issue_paths(ending) == ["app.py", "src/x.py"]


class Tracker:
    scheme = "github"

    def __init__(self, refuses: bool = False, stuck: bool = False, unset: bool = False) -> None:
        self.created, self.refuses, self.stuck, self.unset = [], refuses, stuck, unset
        self.ready: list[str] = []
        self.comments: list[tuple[str, str]] = []
        self.issues: dict[str, Issue] = {}

    async def create_issue(self, repo, title, body, labels):
        if self.refuses:
            raise TrackerError("403", retryable=False, status=403)
        number = 50 + len(self.created)
        made = Issue(
            ref=f"github:{repo}#{number}", repo=repo, number=number, title=str(title), body=str(body),
            labels=list(labels), state="open",
        )  # fmt: skip
        self.created.append((repo, str(title), str(body), labels))
        self.issues[made.ref] = made
        return made

    async def make_ready(self, ref):
        if self.stuck:
            raise TrackerError("the workflow has no move to Ready for Development", retryable=False, status=400)
        if self.unset:
            return Ready(UNSET, "trackers.jira.projects.VL.pickup_status", "The Jira project VL has no pick-up status")
        self.ready.append(ref)
        return Ready(MOVED, "trackers.jira.projects.VL.pickup_status")

    async def comment(self, ref, body):
        self.comments.append((ref, str(body)))
        return ""

    async def read(self, ref):
        return self.issues[ref]


class Events:
    def __init__(self, found: list[dict]) -> None:
        self.found, self.emitted = found, []
        # Each emitted event's envelope fields, such as its task and tags, in the order emitted.
        self.fields: list[dict] = []

    def read(self, from_position, limit, **filters):
        assert filters["task_id"] == "t-1"
        return {"events": self.found}

    def emit(self, event_type, payload=None, **fields):
        self.emitted.append((event_type, payload))
        self.fields.append(fields)


@pytest.fixture
def world(monkeypatch, filed_without_a_database):
    remembered: list = []
    link = {"ref": "github:o/r#1", "repo": "o/r", "task_id": "t-1", "title": "Fix the bug"}
    monkeypatch.setattr(follow_ups, "_unfiled", lambda goal_id: [link])
    monkeypatch.setattr(follow_ups, "_remember", lambda ref, filed: remembered.append((ref, filed)))
    monkeypatch.setattr(follow_ups, "goal_tracker", lambda tracker, goal: tracker)
    monkeypatch.setattr(themes, "settings", lambda: {"security_alerts": "", "repos": {}})

    async def passed(text, where, kind, source, provenance=None):
        return outbound.Checked(str(text), outbound.Context(outbound.destination_of(where), kind, source, provenance))

    monkeypatch.setattr(follow_ups.outbound, "for_tracker", passed)
    monkeypatch.setattr(follow_ups.outbound, "writing_outcomes", lambda checked: [])
    monkeypatch.setattr(issue_builder.writing, "record", lambda *a, **k: None)
    # No database here: each filing is made at once, and what each issue holds is kept in memory (filings.py has
    # its own tests). A drafted Paths line reads no other issue of the goal: on a fresh test database that read
    # failed, and nothing was filed.
    monkeypatch.setattr(completing, "known_paths", lambda goal_id, repo, ref: [])
    held: dict[str, str] = {}

    async def holding(reader, keys):
        found = {}
        for key in keys:
            if key in held and (await reader.read(held[key])).state == "open":
                found[key] = held[key]
        return found

    async def hold(keys, repo, ref):
        held.update(dict.fromkeys(keys, ref))

    monkeypatch.setattr(follow_ups.filings, "holding", holding)
    monkeypatch.setattr(follow_ups.filings, "hold", hold)
    return remembered


def test_a_merged_pull_request_with_follow_ups_gets_one_issue_ready_to_pick_up_with_no_goal_label(world):
    tracker, events, errors = Tracker(), Events(_events([2, 3])), []

    filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, events, errors))

    assert filed == ["github:o/r#50"] and errors == [] and world == [("github:o/r#1", "github:o/r#50")]
    ((repo, title, body, labels),) = tracker.created
    assert (repo, title, labels) == ("o/r", "Follow-ups from: Fix the bug", []), "a repo with no themes: no label"
    assert "`app.py` line 9" in body and PR in body and "## Acceptance checks" in body and "Paths: app.py" in body
    assert tracker.ready == ["github:o/r#50"], "moved to its project's pick-up status"
    assert events.emitted[-1] == (
        "follow_ups_filed",
        {"ref": "github:o/r#50", "from_ref": "github:o/r#1", "goal_id": "g-1", "pr_url": PR, "findings": 2},
    )


def test_a_follow_up_too_large_for_one_run_is_filed_as_its_parts_and_each_is_recorded(world, monkeypatch):
    """A finding raised again goes on the last part, which holds them all."""

    async def size_issue(issue, transport=None, **how):
        size = "small" if splits.is_part(issue.body) else "large"
        return sizing.parse({"size": size, "reasons": [], "missing": [], "split": []}, issue, "test:sizer", "0")

    monkeypatch.setattr(sizing, "size_issue", size_issue)
    tracker, events, errors = Tracker(), Events(_events([2, 3])), []

    filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, events, errors))

    assert filed == ["github:o/r#50", "github:o/r#51"] and errors == [] and tracker.ready == filed
    assert [p["ref"] for kind, p in events.emitted if kind == "follow_ups_filed"] == filed
    other = {"ref": "github:o/r#2", "repo": "o/r", "task_id": "t-1", "title": "Another fix"}
    monkeypatch.setattr(follow_ups, "_unfiled", lambda goal_id: [other])
    again = Events(_rounds(([{"path": "app.py", "line": 9, "body": "The rule misses a case."}], [1])))
    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, again, errors))
    assert [ref for ref, _ in tracker.comments] == ["github:o/r#51"]


class Outbox(Events):
    """An event client whose last events wait in its outbox, unread, until it is flushed."""

    def __init__(self, found: list[dict], waiting: list[dict]) -> None:
        super().__init__(found)
        self.waiting = waiting

    def flush(self, timeout=10.0):
        self.found, self.waiting = [*self.found, *self.waiting], []
        return True


def test_a_merge_the_same_pass_recorded_is_read_before_the_link_is_looked_at(world):
    """The hourly look records a canceled task's late merge, then files at once. Read before the merge reached the
    event service, the link would be remembered as leaving nothing and never looked at again."""
    tracker, recorded = Tracker(), _events([2])

    filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Outbox(recorded[:-1], recorded[-1:]), []))

    assert filed == ["github:o/r#50"] and world == [("github:o/r#1", "github:o/r#50")]


def test_a_pull_request_with_no_follow_ups_files_nothing_and_is_not_looked_at_again(world):
    tracker = Tracker()

    assert asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([])), [])) == []
    assert tracker.created == [] and world == [("github:o/r#1", "")]


def test_a_tracker_that_refuses_is_reported_and_the_next_sweep_tries_again(world):
    errors: list[str] = []

    assert asyncio.run(follow_ups.file({"id": "g-1"}, Tracker(refuses=True), Events(_events([2])), errors)) == []
    assert world == [] and errors[0].startswith("github:o/r#1: its follow-ups could not be filed")


def test_an_issue_that_cannot_be_moved_is_kept_and_logged_as_setup(world, caplog):
    tracker = Tracker(stuck=True)

    with caplog.at_level("WARNING"):
        filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2])), []))

    assert filed == ["github:o/r#50"] and world == [("github:o/r#1", "github:o/r#50")]
    (record,) = [r for r in caplog.records if "pick-up status" in r.getMessage()]
    assert record.problem == "setup" and record.fix_at == "config:trackers"


def test_an_issue_filed_where_the_project_has_no_pickup_status_is_kept_and_logged_as_setup_once(
    world, monkeypatch, caplog
):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    tracker = Tracker(unset=True)

    with caplog.at_level("WARNING"):
        filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2])), []))

    assert filed == ["github:o/r#50"] and tracker.ready == []
    (record,) = [r for r in caplog.records if "pick-up status" in r.getMessage()]
    assert "The Jira project VL has no pick-up status" in record.getMessage()
    assert record.problem == "setup" and record.fix_at == "config:trackers"
    assert list(fallback.DEFAULTED) == ["trackers.jira.projects.VL.pickup_status"]


PICKUP = "trackers.jira.projects.VL.pickup_status"


class Pickup(Tracker):
    """A tracker whose projects have statuses, as Jira's do: a new issue starts in Draft, and make_ready moves it to
    the project's pick-up status. pickup: that status, "" while the project names none. error: what make_ready
    raises instead."""

    def __init__(self, pickup: str = "Ready for Development", error: Exception | None = None) -> None:
        super().__init__()
        self.pickup, self.error = pickup, error
        self.status: dict[str, str] = {}

    async def create_issue(self, repo, title, body, labels):
        made = await super().create_issue(repo, title, body, labels)
        self.status[made.ref] = "Draft"
        return made

    async def make_ready(self, ref):
        if self.error is not None:
            raise self.error
        if not self.pickup:
            return Ready(UNSET, PICKUP, "The Jira project VL has no pick-up status")
        if self.status[ref] == self.pickup:
            return Ready(THERE, PICKUP)
        self.status[ref] = self.pickup
        return Ready(MOVED, PICKUP)


@pytest.fixture
def recorded(monkeypatch):
    """Where filings.move records an issue it could not move, as the planner installs it, with no project
    listed as naming no pick-up status yet."""
    events = Recorded()
    monkeypatch.setattr(filings, "_events", events)
    # No goal holds a task for an issue filed here, and no database says so.
    monkeypatch.setattr(filings, "_begun", lambda refs: set())
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    return events


def _pickups(events: Recorded) -> list[tuple[str, str]]:
    return [(p["ref"], p["state"]) for t, p in events.events if t == filings.PICKUP_EVENT]


def test_a_follow_up_filed_in_a_project_with_a_pickup_status_moves_there(world, recorded, monkeypatch):
    tracker = Pickup()
    drafts = spied(monkeypatch)

    filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2])), []))

    assert [d.key.split(":")[0] for d in drafts] == ["follow-ups"], "filed by the issue builder"
    assert filed == ["github:o/r#50"] and tracker.status == {"github:o/r#50": "Ready for Development"}
    assert _pickups(recorded) == [], "nothing to ask anyone about"


def test_a_follow_up_filed_before_its_project_named_a_pickup_status_moves_once_it_names_one(world, recorded):
    """About 40 follow-ups stayed in Draft in the Jira project VL (VL-16078 to VL-16365). The move was tried once,
    as each was filed, and nothing tried again once the project named its pick-up status."""
    tracker = Pickup(pickup="")
    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2])), []))
    assert tracker.status == {"github:o/r#50": "Draft"} and _pickups(recorded) == [("github:o/r#50", "unset")]

    tracker.pickup = "Ready for Development"
    moved = asyncio.run(filings.recheck(tracker, recorded))

    assert moved == ["github:o/r#50"] and tracker.status == {"github:o/r#50": "Ready for Development"}
    assert _pickups(recorded)[-1] == ("github:o/r#50", "ready")
    assert asyncio.run(filings.recheck(tracker, recorded)) == [], "nothing left to look at"


def test_a_move_that_fails_with_an_unexpected_error_still_files_the_follow_up_and_is_recorded(world, recorded, caplog):
    """An error from the move that was no TrackerError escaped settle after the issue was filed. The issue was
    left unremembered, and the sweep logged that the reviews could not be read."""
    tracker = Pickup(error=KeyError("fields"))
    events = Events(_events([2]))

    with caplog.at_level("WARNING"):
        filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, events, []))

    assert filed == ["github:o/r#50"] and world == [("github:o/r#1", "github:o/r#50")]
    assert events.emitted[-1][0] == "follow_ups_filed"
    assert _pickups(recorded) == [("github:o/r#50", "untried")]
    (record,) = [r for r in caplog.records if "pick-up status" in r.getMessage()]
    assert "fields" in record.getMessage() and not [r for r in caplog.records if "reviews" in r.getMessage()]


def test_a_follow_up_that_could_not_be_filed_names_what_failed(world, caplog, monkeypatch):
    monkeypatch.setattr(wakes, "_unfinished", set())

    class Unread(Events):
        def read(self, from_position, limit, **filters):
            raise ConnectionError("the event service did not answer")

    with caplog.at_level("WARNING"):
        asyncio.run(follow_ups.file({"id": "g-1"}, Tracker(), Unread([]), []))

    (record,) = caplog.records
    assert record.getMessage() == (
        "goal g-1: the follow-ups of github:o/r#1 were not filed: ConnectionError: the event service did not answer"
    )
    assert world == [], "the next sweep looks again"
    assert wakes.waits_for_timer("g-1"), "the timer's sweep, however many events name the goal before it"


def test_a_pull_request_spanning_themes_files_one_issue_for_each_with_its_own_findings(world, monkeypatch):
    monkeypatch.setattr(themes, "settings", lambda: THEMES)
    console = {"path": "console/src/App.tsx", "line": 4, "body": "`useNow` runs on every render."}
    planner = {"path": "src/planner/sweep.py", "line": 8, "body": "`sweep_one` holds its lock too long."}
    tracker = Tracker()

    filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_rounds(([console, planner], [1, 2]))), []))

    assert filed == ["github:o/r#50", "github:o/r#51"] and tracker.ready == filed
    (_, first, body_one, labels_one), (_, second, body_two, labels_two) = tracker.created
    assert (labels_one, labels_two) == (["muxxy-console"], ["muxxy-planner"])
    assert (first, second) == (
        "Follow-ups from: Fix the bug (muxxy-console)",
        "Follow-ups from: Fix the bug (muxxy-planner)",
    )
    assert "useNow" in body_one and "sweep_one" not in body_one and "Paths: console/src/App.tsx" in body_one
    assert "sweep_one" in body_two and "useNow" not in body_two


def test_a_finding_with_no_file_takes_the_theme_of_most_of_the_pull_requests_files(world, monkeypatch):
    monkeypatch.setattr(themes, "settings", lambda: THEMES)

    async def files(self, repo, number):
        assert (repo, number) == ("o/r", 9)
        return [{"path": "src/runs/a.py"}, {"path": "src/runs/b.py"}, {"path": "console/x.ts"}]

    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", files)
    tracker = Tracker()

    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([3])), []))

    ((_, _, _, labels),) = tracker.created
    assert labels == ["muxxy-runs"]


def test_a_follow_up_whose_findings_name_no_file_gets_a_paths_line_before_it_is_filed(world):
    """A goal holds an issue with no Paths: line as incomplete: the issue builder drafts one, as Fix with AI does."""
    tracker, events = Tracker(), Events(_events([3]))

    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, events, []))

    ((_, _, body, _),) = tracker.created
    assert issue_text.issue_paths(body) == ["src"] and "## Paths" in body
    [drafted] = [payload for kind, payload in events.emitted if kind == "issue_fix_drafted"]
    assert drafted["parts"] == ["paths"] and drafted["goal_id"] == "g-1"


def test_a_finding_open_in_another_follow_up_is_added_to_it_once_and_not_filed_again(world, monkeypatch):
    other = {"ref": "github:o/r#2", "repo": "o/r", "task_id": "t-1", "title": "Another fix"}
    tracker = Tracker()
    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2])), []))
    reworded = {"path": "app.py", "line": 9, "body": "The rule misses one more case."}
    events = Events(_rounds(([reworded, {"path": "lib.py", "line": 2, "body": "`x` is unused."}], [1, 2])))
    monkeypatch.setattr(follow_ups, "_unfiled", lambda goal_id: [other])

    filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, events, []))
    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, events, []))

    assert filed == ["github:o/r#51"] and len(tracker.created) == 2, "only the new finding is filed"
    assert "lib.py" in tracker.created[1][2] and "rule misses" not in tracker.created[1][2]
    ((ref, comment),) = tracker.comments
    assert ref == "github:o/r#50" and "raised this finding again" in comment and PR in comment
    assert "The rule misses one more case." in comment, "once, though the sweep ran twice"


def test_a_finding_added_to_an_open_follow_up_records_it_for_the_goal(world, monkeypatch):
    """The goal's page lists every follow-up that holds its findings. Muxxy used to record nothing when it only
    added a goal's findings to an open follow-up as a comment, so the page could never list that issue."""
    tracker = Tracker()
    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2])), []))
    other = {"ref": "github:o/r#2", "repo": "o/r", "task_id": "t-1", "title": "Another fix"}
    monkeypatch.setattr(follow_ups, "_unfiled", lambda goal_id: [other])
    events = Events(_rounds(([{"path": "app.py", "line": 9, "body": "The rule misses one more case."}], [1])))

    asyncio.run(follow_ups.file({"id": "g-2"}, tracker, events, []))
    asyncio.run(follow_ups.file({"id": "g-2"}, tracker, events, []))

    assert [ref for ref, _ in tracker.comments] == ["github:o/r#50"]
    added = [(event, fields) for event, fields in zip(events.emitted, events.fields) if event[0] == follow_ups.ADDED]
    assert added == [
        (
            (
                "follow_ups_added",
                {"ref": "github:o/r#50", "from_ref": "github:o/r#2", "goal_id": "g-2", "pr_url": PR, "findings": 1},
            ),
            {"task_id": "t-1", "actor": "planner", "tags": {"goal_id": "g-2"}},
        )
    ], "once, though the sweep ran twice, and named by its goal as the console's reads need"
    assert not [event for event in events.emitted if event[0] == follow_ups.FILED], "Muxxy filed no new issue"


def test_a_pull_request_whose_every_finding_is_open_files_nothing_and_remembers_the_issue(world, monkeypatch):
    tracker = Tracker()
    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2, 3])), []))
    other = {"ref": "github:o/r#2", "repo": "o/r", "task_id": "t-1", "title": "Another fix"}
    monkeypatch.setattr(follow_ups, "_unfiled", lambda goal_id: [other])

    filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2, 3])), []))

    assert filed == [] and len(tracker.created) == 1 and world[-1] == ("github:o/r#2", "github:o/r#50")
    assert [ref for ref, _ in tracker.comments] == ["github:o/r#50"]


def test_a_finding_whose_issue_closed_since_is_filed_again(world, monkeypatch):
    tracker = Tracker()
    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2])), []))
    tracker.issues["github:o/r#50"] = Issue(
        ref="github:o/r#50", repo="o/r", number=50, title="", body="", labels=[], state="closed"
    )
    other = {"ref": "github:o/r#2", "repo": "o/r", "task_id": "t-1", "title": "Another fix"}
    monkeypatch.setattr(follow_ups, "_unfiled", lambda goal_id: [other])

    assert asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_events([2])), [])) == ["github:o/r#51"]
    assert tracker.comments == []


def _filed_once(monkeypatch) -> dict[str, Issue]:
    """filings.once in memory: the issue each key filed, which a later try gets back while it is open."""
    filed: dict[str, Issue] = {}

    async def once(key, writer, repo, create, *args, **kwargs):
        made = filed.get(key)
        if made is not None and writer.issues[made.ref].state == "open":
            return made
        filed[key] = await create()
        return filed[key]

    monkeypatch.setattr(filings, "once", once)
    return filed


def _reopened(since_hours: int) -> dict:
    """The closed issue's link, opened again SINCE_HOURS after AT, once its follow-ups were looked at."""
    since = AT + timedelta(hours=since_hours)
    return {"ref": "github:o/r#1", "repo": "o/r", "task_id": "t-1", "title": "Fix the bug", "since": since}


def test_a_reopened_tasks_second_merged_pull_request_gets_an_issue_of_its_own_for_its_follow_ups(world, monkeypatch):
    """The issue closed when the first pull request merged, and its follow-ups were filed. Opened again, it went back
    to work, and the second pull request merged too. Its follow-ups get an issue of their own while the first one's
    is still open, and the first one's are not looked at again."""
    keys = _filed_once(monkeypatch)
    tracker = Tracker()
    first = _pull(PR, 1, FINDINGS[0], 1, 0)
    assert asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(first), [])) == ["github:o/r#50"]
    monkeypatch.setattr(follow_ups, "_unfiled", lambda goal_id: [_reopened(2)])

    both = Events([*first, *_pull(SECOND, 5, LATER, 2, 3)])
    filed = asyncio.run(follow_ups.file({"id": "g-1"}, tracker, both, []))

    assert filed == ["github:o/r#51"] and tracker.comments == []
    assert list(keys) == ["follow-ups:github:o/r#1", f"follow-ups:github:o/r#1@{SECOND}"]
    body = tracker.created[1][2]
    assert SECOND in body and "lib.py" in body and "app.py" not in body, "only the second one's findings"
    assert world == [("github:o/r#1", "github:o/r#50"), ("github:o/r#1", "github:o/r#51")]


def test_an_issue_opened_again_never_files_the_follow_ups_it_filed_before_its_reopen(world, monkeypatch):
    """Its first follow-up issue was fixed and closed. Opened again, the issue was closed by hand, with nothing new
    merged: the first pull request's follow-ups were filed already, and are not filed again."""
    _filed_once(monkeypatch)
    tracker = Tracker()
    first = Events(_pull(PR, 1, FINDINGS[0], 1, 0))
    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, first, []))
    tracker.issues["github:o/r#50"] = dataclasses.replace(tracker.issues["github:o/r#50"], state="closed")
    monkeypatch.setattr(follow_ups, "_unfiled", lambda goal_id: [_reopened(2)])

    assert asyncio.run(follow_ups.file({"id": "g-1"}, tracker, first, [])) == []
    assert len(tracker.created) == 1 and world[-1] == ("github:o/r#1", "")


def test_each_finding_comes_through_the_writing_pass_whole_with_its_file_and_line(monkeypatch):
    """The pass once left out each sentence that names code: a finding naming a function lost its file, its line
    and its first sentence, and one whose every sentence named code was gone from the issue."""
    from meta_harness.run_service import writing

    async def as_asked(text, *args, **kwargs):
        return text, "0"

    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "key")
    monkeypatch.setattr(writing, "enabled", lambda: True)
    monkeypatch.setattr(writing, "rewrite", as_asked)
    findings = [
        {"path": "src/meta_harness/planner/repo_health.py", "line": 302, "body": "No test runs renew_one."},
        {"path": "src/meta_harness/planner/store.py", "line": 40, "body": "It raises ValueError on an empty list."},
        {"path": "src/meta_harness/planner/store.py", "line": 88, "body": "The log line drops {err}."},
    ]

    for where in ("jira", "github", "mh"):
        filed = asyncio.run(
            outbound.for_tracker(follow_ups.body(PR, findings), where, outbound.BODY, outbound.GENERATED)
        )

        assert "- `src/meta_harness/planner/repo_health.py` line 302: No test runs renew_one." in filed
        assert "- `src/meta_harness/planner/store.py` line 40: It raises ValueError on an empty list." in filed
        assert "- `src/meta_harness/planner/store.py` line 88: The log line drops {err}." in filed


def test_the_filed_issue_keeps_each_finding_whole_and_ends_with_its_checks_and_paths(world, monkeypatch):
    """Through the real pipeline: the writing pass reads the findings, and the checks and Paths: line come after
    it, as written, so a goal can size the issue."""
    from meta_harness.run_service import writing

    async def as_asked(text, *args, **kwargs):
        return text, "0"

    async def prepared(text, where, kind, source, provenance=None):
        return await outbound.prepare(text, outbound.Context(outbound.destination_of(where), kind, source, provenance))

    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "key")
    monkeypatch.setattr(writing, "enabled", lambda: True)
    monkeypatch.setattr(writing, "rewrite", as_asked)
    monkeypatch.setattr(follow_ups.outbound, "for_tracker", prepared)
    named = {"path": "src/meta_harness/planner/store.py", "line": 40, "body": "It raises ValueError on an empty list."}
    tracker = Tracker()

    asyncio.run(follow_ups.file({"id": "g-1"}, tracker, Events(_rounds(([named], [1]))), []))

    ((_, _, body, _),) = tracker.created
    assert "- `src/meta_harness/planner/store.py` line 40: It raises ValueError on an empty list." in body
    assert issue_text.acceptance_checks(body) == [
        "The finding on `src/meta_harness/planner/store.py` line 40 no longer applies."
    ]
    assert issue_text.issue_paths(body) == ["src/meta_harness/planner/store.py"]
