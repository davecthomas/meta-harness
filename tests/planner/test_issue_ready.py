"""Every issue Muxxy files is complete and sized before it is filed (planner/issue_builder.py), paid for once.

Muxxy filed issues it would not pick up itself: a follow-up with no Paths: line, a security alert's issue with no
acceptance checks. A goal took one in only to hold it as incomplete or too large, and a person was asked."""

import asyncio
import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from meta_harness import db
from meta_harness.issue_text import acceptance_checks, issue_paths
from meta_harness.planner import completing, copies, filings, goal_issue, issue_builder, sizing, store
from meta_harness.trackers import TrackerError, github, jira, own
from meta_harness.trackers.base import NO_STATUS, Issue
from meta_harness.trackers.base import Pickup as PickupState

from .test_assignees import OWNER, _split, _sweep
from .test_issue_builder import Pickup, _approved, _goal, muxxy  # noqa: F401
from .test_planner import Events, migrated, registry  # noqa: F401
from .test_planning import REPO, WritingTracker, draft

COMPLETE = "Fix the build.\n\nPaths: src\n\n## Acceptance checks\n\n- `make test`\n"
# What the model drafts for each part, in the form completing.draft_text gives it.
DRAFTED = {
    "acceptance_checks": "- `make test`",
    "paths": "Paths: src",
    "testable_outcome": "The change shows in the tests.",
}


class Calls:
    """The model calls the builder made: each part list it asked to draft, and each issue it sized. FAIL: what the
    drafting raises; SIZE: what each sizing answers ("" raises)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, size: str = "small", missing: tuple[str, ...] = ()) -> None:
        self.drafted: list[list[str]] = []
        self.read: list[str] = []
        self.sized: list[str] = []
        self.fail: Exception | None = None
        self.size, self.missing = size, list(missing)
        monkeypatch.setattr(completing, "draft_fix", self.draft_fix)
        monkeypatch.setattr(sizing, "size_issue", self.size_issue)

    async def draft_fix(self, issue, parts, known_paths, checks, transport=None, tree=None):
        self.drafted.append(list(parts))
        self.read.append(issue.body)
        if self.fail is not None:
            raise self.fail
        return {part: DRAFTED[part] for part in parts}, "test:drafter", "0.0010"

    async def size_issue(self, issue, transport=None, **how):
        self.sized.append(issue.body)
        if not self.size:
            raise sizing.SizingError("the gateway did not answer")
        answer = {"size": self.size, "reasons": [], "missing": self.missing, "split": []}
        return sizing.parse(answer, issue, "test:sizer", "0.0002")


@pytest.fixture
def calls(migrated, monkeypatch) -> Calls:  # noqa: F811
    return Calls(monkeypatch)


def _draft(body: str = "Fix the build.", **fields: Any) -> issue_builder.Draft:
    return issue_builder.Draft(f"test:{uuid.uuid4()}", REPO, "Fix the build", body, ("mh:test",), **fields)


def _write(draft: issue_builder.Draft, tracker: Any, events: Events) -> Any:
    [issue] = asyncio.run(issue_builder.write(draft, tracker, events)).issues
    return issue


def _due(key: str, minutes: int) -> None:
    """Moves the next paid try of the filing KEY to MINUTES from now."""
    failed = filings.kept(key)["not_completed"]
    filings.keep(key, not_completed={**failed, "next_at": (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()})


def _of(events: Events, kind: str) -> list[dict]:
    return [payload for event_type, payload in events.events if event_type == kind]


def test_a_draft_that_lacks_nothing_is_sized_and_filed_with_no_call_to_complete_it(calls):
    tracker, events, draft = WritingTracker(), Events(), _draft(COMPLETE)

    issue = _write(draft, tracker, events)

    assert calls.drafted == [] and len(calls.sized) == 1
    [sized] = _of(events, "issue_sized")
    assert (sized["ref"], sized["goal_id"], sized["size"]) == (f"draft:{draft.key}", "", "small")
    assert filings.kept(draft.key)["sizing"]["size"] == "small" and issue.body.startswith("Fix the build.")


def test_a_draft_lacking_its_checks_and_paths_is_completed_before_it_is_filed(calls):
    tracker, events, draft = WritingTracker(), Events(), _draft()

    issue = _write(draft, tracker, events)

    assert calls.drafted == [["acceptance_checks", "paths"]]
    assert (acceptance_checks(issue.body), issue_paths(issue.body)) == (["make test"], ["src"])
    assert "## Acceptance checks\n\n- `make test`" in issue.body and "## Paths\n\nPaths: src" in issue.body
    [fixed] = _of(events, "issue_fix_drafted")
    assert (fixed["ref"], fixed["goal_id"], fixed["parts"]) == (
        f"draft:{draft.key}",
        "",
        ["acceptance_checks", "paths"],
    )
    assert fixed["usd_cost"] == "0.0010", "its cost is recorded"
    assert "make test" in calls.sized[0], "what is sized is the completed draft"


def test_an_issue_an_earlier_try_filed_is_neither_completed_nor_sized_again(calls):
    tracker, events, draft = WritingTracker(), Events(), _draft()

    first = _write(draft, tracker, events)
    again = _write(draft, tracker, events)

    assert again.ref == first.ref and len(tracker.created) == 1
    assert len(calls.drafted) == 1 and len(calls.sized) == 1


def test_a_retry_after_the_tracker_refused_pays_for_nothing_again(calls):
    """The drafted parts and the sizing were paid for: they are kept on the filing, and the retry uses them."""
    tracker, events, draft = WritingTracker(), Events(), _draft()
    tracker.refuse_at = 1

    with pytest.raises(TrackerError):
        _write(draft, tracker, events)
    assert len(_of(events, "issue_fix_drafted")) == 1 and len(_of(events, "issue_sized")) == 1, "recorded all the same"
    issue = _write(draft, tracker, events)

    assert len(calls.drafted) == 1 and len(calls.sized) == 1
    assert len(_of(events, "issue_fix_drafted")) == 1 and len(_of(events, "issue_sized")) == 1
    assert issue_paths(issue.body) == ["src"]


def test_a_draft_that_cannot_be_completed_is_not_filed_and_its_next_paid_try_waits(calls, caplog):
    tracker, events, draft = WritingTracker(), Events(), _draft()
    calls.fail = completing.FixError("The model did not finish (length).")

    with caplog.at_level(logging.WARNING, "meta_harness.planner"), pytest.raises(issue_builder.Incomplete) as raised:
        _write(draft, tracker, events)
    said = str(raised.value)
    assert 'Muxxy did not file the issue "Fix the build"' in said and "acceptance checks and a Paths: line" in said
    assert "The model did not finish (length)." in said and said.endswith("Muxxy tries again in 10 minutes.")
    assert raised.value.later == "in 10 minutes" and raised.value.do == ""
    assert tracker.created == [] and calls.sized == []

    # The next pass, soon after: no call, and no second warning.
    with caplog.at_level(logging.WARNING, "meta_harness.planner"), pytest.raises(issue_builder.Incomplete):
        _write(draft, tracker, events)
    assert len(calls.drafted) == 1
    assert len([r for r in caplog.records if "could not draft what the issue lacks" in r.getMessage()]) == 1

    # Once the wait is over it pays again, and waits twice as long after another failure.
    _due(draft.key, minutes=-1)
    with pytest.raises(issue_builder.Incomplete) as again:
        _write(draft, tracker, events)
    assert len(calls.drafted) == 2 and again.value.later == "in 20 minutes"

    # A draft whose text changed does not wait.
    calls.fail = None
    issue = _write(replace(draft, body="Fix the build, and the docs."), tracker, events)
    assert len(calls.drafted) == 3 and issue_paths(issue.body) == ["src"]
    assert filings.kept(draft.key)["not_completed"] is None


@pytest.mark.parametrize("tries", [9, 60])
def test_the_wait_doubles_up_to_a_day(calls, tries: int):
    tracker, events, draft = WritingTracker(), Events(), _draft()
    calls.fail = completing.FixError("The model did not finish (length).")
    text = copies.text_hash(draft.title, draft.body)
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    filings._start(draft.key, REPO, "")
    filings.keep(draft.key, not_completed={"reason": "", "do": "", "tries": tries, "text": text, "next_at": past})

    with pytest.raises(issue_builder.Incomplete) as raised:
        _write(draft, tracker, events)

    assert raised.value.later == "in 24 hours" and filings.kept(draft.key)["not_completed"]["tries"] == tries + 1


def test_a_failure_with_its_own_next_step_says_it_in_place_of_the_wait(calls):
    tracker, events, draft = WritingTracker(), Events(), _draft()
    calls.fail = completing.FixError("The planner's spend limit is reached.", "Raise it under Spend.")

    with pytest.raises(issue_builder.Incomplete) as raised:
        _write(draft, tracker, events)

    assert raised.value.do == "Raise it under Spend." and str(raised.value).endswith("Raise it under Spend.")


def test_a_sizing_that_says_the_outcome_is_missing_gets_one_drafted_and_is_not_sized_again(calls):
    tracker, events, draft = WritingTracker(), Events(), _draft(COMPLETE)
    calls.missing = ["testable_outcome"]

    issue = _write(draft, tracker, events)

    assert calls.drafted == [["testable_outcome"]] and len(calls.sized) == 1
    assert f"## Outcome\n\n{DRAFTED['testable_outcome']}" in issue.body
    kept = filings.kept(draft.key)["sizing"]
    assert kept[filings.ADDED] == ["testable_outcome"]


def test_a_draft_whose_sizing_fails_is_not_filed_and_its_next_paid_try_waits(calls, caplog):
    tracker, events, draft = WritingTracker(), Events(), _draft(COMPLETE)
    calls.size = ""

    with caplog.at_level(logging.WARNING, "meta_harness.planner"), pytest.raises(issue_builder.Incomplete) as raised:
        _write(draft, tracker, events)
    said = str(raised.value)
    assert said.startswith('Muxxy did not file the issue "Fix the build" because it could not check its size')
    assert "the gateway did not answer" in said and said.endswith("Muxxy tries again in 10 minutes.")
    assert tracker.created == [] and filings.kept(draft.key)["sizing"] is None
    assert [r for r in caplog.records if "it could not size it" in r.getMessage()]

    with pytest.raises(issue_builder.Incomplete):
        _write(draft, tracker, events)
    assert len(calls.sized) == 1, "no second paid try before the wait is over"

    _due(draft.key, minutes=-1)
    calls.size = "small"
    assert tracker.created == [_write(draft, tracker, events)] and len(calls.sized) == 2
    assert filings.kept(draft.key)["not_completed"] is None


def test_with_sizing_turned_off_a_draft_is_filed_unsized(calls, monkeypatch):
    tracker, events, draft = WritingTracker(), Events(), _draft(COMPLETE)

    async def off(issue, transport=None, **how):
        return None

    monkeypatch.setattr(sizing, "size_issue", off)

    issue = _write(draft, tracker, events)

    assert tracker.created == [issue] and filings.kept(draft.key)["sizing"] is None


def test_a_plans_task_sized_when_it_was_planned_is_filed_with_that_size(calls):
    tracker, events = WritingTracker(), Events()
    planned = sizing.parse(
        {"size": "medium", "reasons": [], "missing": []}, Issue("draft:g:1", REPO, 0, "", "", [], "open"), "m", "0"
    )
    draft = _draft(COMPLETE, sized=planned)

    _write(draft, tracker, events)

    assert calls.sized == [] and _of(events, "issue_sized") == []
    assert filings.kept(draft.key)["sizing"]["size"] == "medium"


def test_an_epic_is_neither_completed_nor_sized(calls):
    tracker, events = Pickup(), Events()

    _write(_draft("The plan.", epic=True), tracker, events)

    assert len(tracker.epics) == 1 and calls.drafted == [] and calls.sized == []


def test_the_model_reads_a_draft_with_its_credentials_taken_out(calls):
    token = "ghp_" + "a1B2" * 9
    tracker, events = WritingTracker(), Events()

    _write(_draft(f"The push said {token}.", redact=True), tracker, events)

    assert calls.read and all(token not in read for read in calls.read)
    assert all(token not in body for body in calls.sized)


def test_what_a_model_drafted_into_this_codes_words_closes_no_issue_on_github(calls, monkeypatch):
    tracker, events = WritingTracker(), Events()
    monkeypatch.setitem(DRAFTED, "acceptance_checks", "- The build passes. Fixes #12")

    issue = _write(_draft("Paths: src"), tracker, events)

    assert "Fixes #12" not in issue.body and "Fixes `#12`" in issue.body


# The sweep takes the sizing the builder kept, as the goal takes the issue in.


def test_the_sweep_takes_the_sizing_the_builder_kept_and_pays_for_no_second(muxxy, monkeypatch):  # noqa: F811
    client, events, tracker, _ = muxxy
    calls = Calls(monkeypatch, size="medium", missing=("testable_outcome",))
    goal = _goal(client)
    asked: list[str] = []
    sizer = type(tracker.sizer).__call__

    async def counting(self, issue):
        asked.append(issue.ref)
        return await sizer(self, issue)

    # The goal's sweep sizes with the service's sizer: what it asks is counted.
    monkeypatch.setattr(type(tracker.sizer), "__call__", counting)
    with db.connect(autocommit=True) as conn:
        row = store.get(conn, goal["id"])

    ref = asyncio.run(
        goal_issue.file(row, tracker, events, REPO, f"base-fix:{uuid.uuid4()}", "Fix the base", "Fix it.", OWNER)
    )
    _sweep(client, goal)

    assert (
        ref not in asked
        and len(calls.sized) == 1
        and calls.drafted == [["acceptance_checks", "paths"], ["testable_outcome"]]
    )
    assert [p["ref"] for p in _of(events, "issue_sized") if p["ref"] == ref] == [], "recorded once, as it was paid"
    with db.connect(autocommit=True) as conn:
        [link] = [link for link in store.links(conn, goal["id"]) if link["ref"] == ref]
    assert link["size"] == "medium" and link["sizing"]["missing"] == [], "the outcome the builder added is not missing"


def test_the_sweep_sizes_an_issue_edited_since_the_builder_sized_it(muxxy, monkeypatch):  # noqa: F811
    client, events, tracker, _ = muxxy
    Calls(monkeypatch)
    goal = _goal(client)
    with db.connect(autocommit=True) as conn:
        row = store.get(conn, goal["id"])
    ref = asyncio.run(
        goal_issue.file(row, tracker, events, REPO, f"base-fix:{uuid.uuid4()}", "Fix the base", "Fix it.", OWNER)
    )
    edited = tracker.issues[ref]
    tracker.issues[ref] = Issue(**{**edited.__dict__, "body": f"{edited.body}\n\nAnd the docs."})

    assert filings.sizing_of(ref, edited.title, tracker.issues[ref].body) is None
    assert filings.sizing_of(ref, edited.title, edited.body) is not None


# The words the builder sized are the words the tracker gives back, on each tracker.


BODY = (
    "## Problem\n\nThe *update* cap logs an error on every sweep_pass: see [the run](https://example.com/runs/7).\n\n"
    "- one {braces} item\n- `uv run pytest -q tests/planner`\n\n```python\nprint('x_y')\n```\n\n"
    "Paths: src/meta_harness/planner, docs\n\n"
    "Provenance: meta-harness 1.0.0; kind issue; filing 76edbe0eb4c0436edc19\n"
)


def test_the_words_survive_jiras_conversion_both_ways_and_its_repo_line():
    written = copies.words_hash("Fix the cap", BODY)

    assert copies.words_hash("Fix the cap", jira.markdown(jira.wiki(BODY))) == written
    assert copies.words_hash("Fix the cap", jira.markdown(f"{jira.wiki(BODY).rstrip()}\n\nRepo: o/r\n")) == written
    assert copies.words_hash("Fix the cap", jira.markdown(jira.wiki(BODY.replace("update", "upgrade")))) != written


def test_the_words_survive_githubs_line_endings():
    data = {"number": 7, "title": "Fix the cap", "body": BODY.replace("\n", "\r\n"), "state": "open"}

    assert copies.words_hash("Fix the cap", github._issue(REPO, data).body) == copies.words_hash("Fix the cap", BODY)


def test_the_words_survive_muxxys_own_tracker():
    row = {
        "id": "i-0123456789ab",
        "repo": REPO,
        "number": 1,
        "title": "Fix the cap",
        "body": BODY,
        "labels": [],
        "state": "open",
    }
    row.update({"comments": [], "updated_at": None, "created_at": None})

    assert copies.words_hash("Fix the cap", own._issue(row).body) == copies.words_hash("Fix the cap", BODY)


# Each creator, where what it files differs.


def test_a_plans_tasks_are_filed_with_the_sizes_they_were_planned_with(muxxy, monkeypatch):  # noqa: F811
    """A plan's drafts were sized as the planning run ended (draft_sizes.py). A plan for a tracker with no statuses
    may name no paths (ready.pickup): approval drafts them."""
    client, events, tracker, tasks = muxxy
    calls = Calls(monkeypatch)

    async def no_statuses() -> PickupState:
        return PickupState(NO_STATUS)

    tracker.ready_status = no_statuses
    _approved(client, events, tasks, [draft("store"), draft("api", ("store",))])

    assert len(tracker.created) == 2 and calls.drafted == [["paths"], ["paths"]] and calls.sized == []
    with db.connect(autocommit=True) as conn:
        kept = conn.execute(
            "SELECT sizing->>'size' FROM planner.filing WHERE ref = ANY(%s)", ([i.ref for i in tracker.created],)
        ).fetchall()
    assert sorted(row[0] for row in kept) == ["small", "small"]


def test_a_splits_parts_are_complete_and_each_is_sized_as_it_is_filed(muxxy, monkeypatch, split_by_hand):  # noqa: F811
    client, events, tracker, _ = muxxy
    calls = Calls(monkeypatch)
    goal = _goal(client)

    _, created = _split(client, goal, tracker, split_by_hand)

    # The original lacked its Paths: line, which the builder drafted as the goal took it in. Its parts lacked nothing.
    assert len(created) == 2 and calls.drafted == [["paths"]] and len(calls.sized) == 2
    assert {p["goal_id"] for p in _of(events, "issue_sized") if p["ref"].startswith("draft:split:")} == {goal["id"]}
