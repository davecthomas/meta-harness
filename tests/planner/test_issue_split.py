"""An issue too large for one run is split before Muxxy files it (planner/issue_builder.py): every creator gets back
the parts, each complete, sized and filed under its own key, and the draft itself is never filed.

Muxxy filed issues it would not pick up itself: one sized too large went in whole, for the sweep to hold and
auto_split to split later, after it was in its pick-up status. And a split's parts were moved before the split
recorded them, so the goal's page and its sweep did not know a part as it reached its pick-up status."""

import asyncio
import uuid
from typing import Any

import pytest

from meta_harness import db
from meta_harness.planner import draft_sizes, filings, goal_issue, issue_builder, plans, sizing, splits, store
from meta_harness.trackers import TrackerError
from meta_harness.trackers.base import Issue

from .test_assignees import OWNER, _goal, _split
from .test_issue_builder import PICKUP, _approved, muxxy  # noqa: F401
from .test_issue_ready import COMPLETE, _due, _of
from .test_planner import OPERATOR, Events, migrated, registry  # noqa: F401
from .test_planning import REPO, WritingTracker, _feature, _planned, draft

TWO = ["Add the table", "Serve the table"]


def _plan_drafts() -> list[dict]:
    """A plan of two tasks, store and then api, each complete, as a project with a pick-up status asks of each."""
    return [
        draft(name, after, body=f"Build {name}.\n\nPaths: src/{name}.py\n\n## Acceptance checks\n\n- make test")
        for name, after in (("store", ()), ("api", ("store",)))
    ]


class Sizes:
    """The builder's model calls: what each sizing reads, and each split it asks for. LARGE: what is sized large, by
    the start of the text sized (every draft's text, unless a part's is named); TOO_LARGE_PART: the part titles
    still too large."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sized: list[str] = []
        self.splits: list[list[str]] = []
        self.large: tuple[str, ...] = ("",)
        self.too_large_part: set[str] = set()
        self.fail_split: Exception | None = None
        monkeypatch.setattr(sizing, "size_issue", self.size_issue)
        self.real_split = splits.draft
        monkeypatch.setattr(splits, "draft", self.draft)

    async def size_issue(self, issue, transport=None, **how):
        self.sized.append(issue.ref)
        part = splits.is_part(issue.body)
        large = issue.title in self.too_large_part if part else issue.body.startswith(self.large)
        answer = {"size": "large" if large else "small", "reasons": [], "missing": [], "split": TWO if large else []}
        return sizing.parse(answer, issue, "test:sizer", "0.0002")

    async def draft(self, issue, titles, transport=None, origin=""):
        self.splits.append(list(titles))
        if self.fail_split is not None:
            raise self.fail_split
        return await self.real_split(issue, titles, transport, origin)


@pytest.fixture
def sizes(migrated, monkeypatch) -> Sizes:  # noqa: F811
    return Sizes(monkeypatch)


def _draft(body: str = COMPLETE, **fields: Any) -> issue_builder.Draft:
    return issue_builder.Draft(f"test:{uuid.uuid4()}", REPO, "Build the table", body, ("mh:test",), **fields)


def _write(draft: issue_builder.Draft, tracker: Any, events: Events, filed: Any = None) -> issue_builder.Written:
    return asyncio.run(issue_builder.write(draft, tracker, events, filed))


def test_a_draft_too_large_is_filed_as_its_parts_each_complete_sized_and_in_order(sizes):
    tracker, events, draft = WritingTracker(), Events(), _draft(f"{COMPLETE}\nDepends on: #12\n")
    seen: list[tuple[str, issue_builder.Part | None]] = []

    async def filed(issue, part):
        seen.append((issue.ref, part))

    written = _write(draft, tracker, events, filed)

    first, second = written.issues
    assert tracker.created == [first, second], "the draft itself is never filed"
    assert [issue.title for issue in written.issues] == TWO and len(written.settled) == 2
    assert sizes.splits == [TWO], "one split, from the titles the sizing suggested"
    assert sizes.sized == [f"draft:{draft.key}", *(f"draft:{issue_builder.part_key(draft.key, n)}" for n in (0, 1))]
    assert splits.is_part(first.body) and 'Split from "Build the table"' in first.body
    assert "Depends on: #12" in first.body, "each part waits for what the draft waited for"
    assert f"Depends on: #12, {splits.short(first.ref)}" in second.body, "and for the earlier parts it names"
    assert [(ref, part.place, part.of, part.after) for ref, part in seen if part] == [
        (first.ref, 0, 2, ()),
        (second.ref, 1, 2, (first.ref,)),
    ]
    [drafted] = _of(events, "split_drafted")
    assert (drafted["ref"], drafted["parts"], drafted["usd_cost"]) == (f"draft:{draft.key}", 2, "0.0030")
    assert filings.kept(draft.key)["drafted"][issue_builder.SPLIT]["filing"], "kept on the draft's filing"
    assert [(filings.sizing_of(i.ref, i.title, i.body) or {}).get("size") for i in written.issues] == ["small"] * 2


def test_the_last_part_waits_for_every_earlier_part_even_those_drafted_to_stand_alone(sizes):
    """What waited for the draft waits for its last part, so the last part waits for all the others."""
    three = ["Add the table", "Add the index", "Serve the table"]

    async def standing_alone(issue, titles, transport=None, origin=""):
        parts = [
            {"title": name, "body": splits.compose(f"Do {name}.", "It shows.", ["src"], ["make test"], issue.ref, None)}
            for name in three
        ]
        return parts, "test:splitter", "0.0030"

    sizes.real_split = standing_alone
    seen: dict[str, tuple[str, ...]] = {}

    async def filed(issue, part):
        seen[issue.ref] = part.after

    first, second, last = _write(_draft(), WritingTracker(), Events(), filed).issues

    assert seen == {first.ref: (), second.ref: (), last.ref: (first.ref, second.ref)}
    assert "Depends on" not in first.body and "Depends on" not in second.body, "the others still run side by side"
    assert f"Depends on: {splits.short(first.ref)}, {splits.short(second.ref)}" in last.body


def test_a_retry_after_the_tracker_refused_a_part_files_the_rest_and_pays_for_nothing_again(sizes):
    tracker, events, draft = WritingTracker(), Events(), _draft()
    tracker.refuse_at = 2

    with pytest.raises(TrackerError):
        _write(draft, tracker, events)
    [first] = tracker.created
    paid = (list(sizes.sized), list(sizes.splits))

    written = _write(draft, tracker, events)

    assert [issue.ref for issue in written.issues] == [first.ref, tracker.created[1].ref]
    assert len(tracker.created) == 2, "the part filed before is found by its key, and filed once"
    assert (sizes.sized, sizes.splits) == paid, "the split and the parts' sizings are kept"


def test_a_planner_stopped_as_it_sized_a_part_pays_for_no_second_split(sizes, monkeypatch):
    """A deploy restarts the planner after it paid for the split and the first part's sizing."""
    tracker, events, draft = WritingTracker(), Events(), _draft()

    async def stopped_at_the_last_part(issue: Issue, transport: Any = None, **how: Any) -> sizing.Sized:
        if issue.title == TWO[1]:
            raise asyncio.CancelledError
        return await sizes.size_issue(issue, transport, **how)

    with monkeypatch.context() as stopping:
        stopping.setattr(sizing, "size_issue", stopped_at_the_last_part)
        with pytest.raises(asyncio.CancelledError):
            _write(draft, tracker, events)
    whole, first, last = (f"draft:{draft.key}", *(f"draft:{issue_builder.part_key(draft.key, n)}" for n in (0, 1)))
    assert (sizes.sized, sizes.splits, tracker.created) == ([whole, first], [TWO], [])

    written = _write(draft, tracker, events)

    assert [issue.title for issue in written.issues] == TWO
    assert sizes.splits == [TWO] and sizes.sized == [whole, first, last], "only the last part's sizing is left to pay"


def test_a_part_an_earlier_try_filed_and_that_closed_since_is_not_filed_again(sizes):
    tracker, events, draft = WritingTracker(), Events(), _draft()
    tracker.refuse_at = 2
    with pytest.raises(TrackerError):
        _write(draft, tracker, events)
    [first] = tracker.created
    tracker.issues[first.ref] = Issue(**{**first.__dict__, "state": "closed"})

    written = _write(draft, tracker, events)

    assert written.issues[0].ref == first.ref and len(tracker.created) == 2


def test_a_part_still_too_large_leaves_every_part_unfiled_and_the_next_paid_try_splits_again(sizes):
    tracker, events, draft = WritingTracker(), Events(), _draft()
    sizes.too_large_part = {TWO[1]}

    with pytest.raises(issue_builder.Incomplete) as raised:
        _write(draft, tracker, events)

    said = str(raised.value)
    assert said.startswith('Muxxy did not file the issue "Build the table" because it is too large for one run')
    assert f'its part "{TWO[1]}" is still too large' in said and said.endswith("Muxxy tries again in 10 minutes.")
    assert tracker.created == [], "no part is filed before every part is ready"
    with pytest.raises(issue_builder.Incomplete):
        _write(draft, tracker, events)
    assert len(sizes.splits) == 1, "no second paid try before the wait is over"

    _due(draft.key, minutes=-1)
    with pytest.raises(issue_builder.Incomplete) as again:
        _write(draft, tracker, events)
    assert len(sizes.splits) == 2 and again.value.later == "in 20 minutes", "split again, and the wait doubles"

    sizes.too_large_part = set()
    _due(draft.key, minutes=-1)
    assert [issue.title for issue in _write(draft, tracker, events).issues] == TWO


def test_a_split_that_fails_is_not_filed_and_its_next_paid_try_waits(sizes):
    tracker, events, draft = WritingTracker(), Events(), _draft()
    sizes.fail_split = splits.SplitError("the model did not finish (length).", "Try Split again")

    with pytest.raises(issue_builder.Incomplete) as raised:
        _write(draft, tracker, events)
    assert "could not split it: the model did not finish (length)." in str(raised.value)
    assert "Try Split again" not in str(raised.value), "the Split button's step is not the builder's"
    with pytest.raises(issue_builder.Incomplete):
        _write(draft, tracker, events)

    assert len(sizes.splits) == 1 and tracker.created == []
    assert len(_of(events, "issue_sized")) == 1, "the sizing is kept: the wait is the split's"


def test_a_part_of_a_split_already_is_not_split_again_and_says_why(sizes):
    tracker, events = WritingTracker(), Events()
    part = _draft(f"{COMPLETE}\nSplit from #12\n")
    sizes.too_large_part = {part.title}

    with pytest.raises(issue_builder.Incomplete) as raised:
        _write(part, tracker, events)

    assert "It is already a part of a split." in str(raised.value) and raised.value.do
    assert sizes.splits == [] and tracker.created == []


def test_a_first_move_leaves_an_issue_alone_once_its_task_exists(muxxy, monkeypatch):  # noqa: F811
    """A tracker moves an issue to its pick-up status from any status: one at work would be pulled back."""
    client, events, tracker, _ = muxxy
    goal = _goal(client)
    with db.connect(autocommit=True) as conn:
        row = store.get(conn, goal["id"])
    key = f"base-fix:{uuid.uuid4()}"
    ref = asyncio.run(goal_issue.file(row, tracker, events, REPO, key, "Fix the base", "Fix it.", OWNER))
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET task_id = 't-1' WHERE ref = %s", (ref,))
    tracker.status[ref] = "In Progress"

    again = asyncio.run(goal_issue.file(row, tracker, events, REPO, key, "Fix the base", "Fix it.", OWNER))

    assert again == ref and tracker.status[ref] == "In Progress"


def test_a_goals_own_issue_too_large_is_taken_in_as_its_parts(muxxy, monkeypatch):  # noqa: F811
    client, events, tracker, _ = muxxy
    Sizes(monkeypatch)
    goal = _goal(client)
    with db.connect(autocommit=True) as conn:
        row = store.get(conn, goal["id"])

    ref = asyncio.run(
        goal_issue.file(row, tracker, events, REPO, f"base-fix:{uuid.uuid4()}", "Fix the base", COMPLETE, OWNER)
    )

    first, last = tracker.created
    assert ref == last.ref, "what waited for the issue waits for its last part"
    assert tracker.held == {first.ref: True, last.ref: True}, "the goal held each part before its move"
    with db.connect(autocommit=True) as conn:
        links = {link["ref"]: link for link in store.links(conn, goal["id"])}
    assert links[last.ref]["plan_depends_on"] == [first.ref]


def test_an_approved_plans_task_that_splits_is_filed_as_its_parts_and_what_waited_for_it_waits_for_the_last(
    muxxy,  # noqa: F811
    monkeypatch,
):
    client, events, tracker, tasks = muxxy
    sizes = Sizes(monkeypatch)
    sizes.large = ("Build store.",)
    # Not sized as it was planned (a planner restarted since, say): the builder sizes it.
    known = draft_sizes.known
    monkeypatch.setattr(
        draft_sizes, "known", lambda goal_id, d: None if d["draft_id"] == "store" else known(goal_id, d)
    )

    goal = _approved(client, events, tasks, _plan_drafts())

    first, last, api = tracker.created
    assert [first.title, last.title] == TWO and api.title == "Build api"
    assert f"Depends on: {splits.short(last.ref)}" in api.body
    with db.connect(autocommit=True) as conn:
        plan = plans.latest(conn, goal["id"]) or {}
        links = {link["ref"]: link for link in store.links(conn, goal["id"])}
    assert plan["created"]["store"] == last.ref and plans.made_of(plan["created"], "store") == [first.ref, last.ref]
    assert plans.drafts_made(plan) == 2
    assert links[api.ref]["plan_depends_on"] == [last.ref] and links[last.ref]["plan_depends_on"] == [first.ref]
    assert tracker.held == dict.fromkeys([first.ref, last.ref, api.ref], True), "held before each move"
    [approved] = _of(events, "plan_approved")
    assert approved["issues"] == [first.ref, last.ref, api.ref]


def test_an_approval_asked_again_after_a_part_was_refused_files_the_rest_once(muxxy, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = muxxy
    sizes = Sizes(monkeypatch)
    sizes.large = ("Build store.",)
    monkeypatch.setattr(draft_sizes, "known", lambda goal_id, d: None)
    tracker.refuse_at = 2
    goal = _feature(client)
    _planned(client, events, tasks, goal, _plan_drafts())

    refused = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert refused.status_code == 502, refused.text
    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)

    assert approved.status_code == 200, approved.text
    assert [issue.title for issue in tracker.created] == [*TWO, "Build api"]
    assert len(sizes.splits) == 1


def test_a_split_records_each_part_before_its_move(muxxy, split_by_hand):  # noqa: F811
    """The goal's page and its sweep know a part once it is in its pick-up status."""
    client, _, tracker, _ = muxxy
    goal = _goal(client)
    recorded: dict[str, list[str]] = {}
    move = tracker.make_ready

    async def watched(ref: str):
        with db.connect(autocommit=True) as conn:
            rows = conn.execute(
                "SELECT split_into FROM planner.issue_link WHERE goal_id = %s AND split_into IS NOT NULL", (goal["id"],)
            ).fetchall()
        recorded[ref] = [part for row in rows for part in row[0]]
        return await move(ref)

    tracker.make_ready = watched

    original, created = _split(client, goal, tracker, split_by_hand)

    assert len(created) == 2 and recorded == {created[0]: created[:1], created[1]: created}
    assert {ref: tracker.status[ref] for ref in created} == dict.fromkeys(created, PICKUP)
