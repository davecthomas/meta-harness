"""Each issue Muxxy files is filed once, however often the work that files it is cut short (planner/filings.py)."""

import asyncio
import uuid
from dataclasses import replace

import pytest

from meta_harness import fallback, outbound
from meta_harness.planner import filings
from meta_harness.run_service import provenance
from meta_harness.trackers import TrackerError
from meta_harness.trackers.base import MOVED, NO_STATUS, THERE, UNSET, Issue, Ready

from .test_planner import OPERATOR, api, migrated, parts, registry  # noqa: F401
from .test_planning import WritingTracker

REPO = "o/filings"


@pytest.fixture
def key(migrated):  # noqa: F811
    return f"test:{uuid.uuid4()}"


def _text(key: str, mark: str | None = None) -> outbound.Checked:
    """An issue's body as outbound.prepare leaves it: ending with a provenance line that carries the mark."""
    signed = provenance.Provenance(provenance.ISSUE, goal="g-1", filing=filings.mark(key) if mark is None else mark)
    context = outbound.Context(outbound.destination_of("github"), outbound.BODY, outbound.FIXED, signed)
    return outbound.Checked(provenance.stamp("Fix the build.", signed), context=context)


def _file(key: str, tracker: WritingTracker, text: outbound.Checked) -> object:
    return asyncio.run(
        filings.once(key, tracker, REPO, text, lambda: tracker.create_issue(REPO, "Fix the build", text, ["muxxy"]))
    )


def test_a_filing_tried_again_after_it_was_recorded_files_nothing_more(key):
    tracker = WritingTracker()

    first = _file(key, tracker, _text(key))
    again = _file(key, tracker, _text(key))

    assert again.ref == first.ref and len(tracker.created) == 1


def test_a_filing_cut_before_its_record_finds_the_issue_by_its_mark(key):
    """A deploy stopped the planner between the tracker's answer and the record of it."""
    tracker = WritingTracker()
    filings._start(key, REPO, "g-1")
    cut = asyncio.run(tracker.create_issue(REPO, "Fix the build", _text(key), ["muxxy"]))

    found = _file(key, tracker, _text(key))

    assert found.ref == cut.ref and len(tracker.created) == 1, "the second try files nothing"
    assert _file(key, tracker, _text(key)).ref == cut.ref, "and the record names it from then on"


def test_a_filing_cut_before_the_tracker_answered_files_the_issue(key):
    tracker = WritingTracker()
    filings._start(key, REPO, "g-1")
    asyncio.run(tracker.create_issue(REPO, "Another issue", _text("test:another"), ["muxxy"]))

    made = _file(key, tracker, _text(key))

    assert len(tracker.created) == 2 and made.ref == tracker.created[-1].ref


def test_an_issue_prepared_without_its_mark_is_refused_before_anything_is_filed(key):
    tracker = WritingTracker()

    with pytest.raises(filings.Unmarked):
        _file(key, tracker, _text(key, mark="another"))

    assert tracker.created == []


def test_every_planner_filing_names_its_key_and_carries_its_mark():
    """A filing that skips once() files twice when it is cut short: each place the planner files goes through it."""
    from pathlib import Path

    planner = Path(filings.__file__).parent
    for name in ("planning", "goal_issue", "follow_ups", "security_alerts", "split_issue"):
        text = (planner / f"{name}.py").read_text()
        assert "filings.once(" in text and "filing=filings.mark(key)" in text, name
        assert ".create_issue(" not in text.replace("writer.create_issue, ", "").replace(
            "lambda: writer.create_issue(repo", ""
        ), f"{name} files an issue outside filings.once"
    # A base's fix and a repo's raised time limit are filed through goal_issue.file, which goes through it.
    for name in ("base_fix", "check_limits"):
        text = (planner / f"{name}.py").read_text()
        assert "goal_issue.file(" in text and ".create_issue(" not in text, name


def test_a_filing_whose_issue_was_closed_since_is_filed_again(key):
    """A split undone closes its parts: the same split asked for later files new ones."""
    tracker = WritingTracker()
    first = _file(key, tracker, _text(key))
    tracker.issues[first.ref].state = "closed"

    again = _file(key, tracker, _text(key))

    assert again.ref != first.ref and len(tracker.created) == 2


def test_an_issue_found_by_its_mark_is_returned_under_the_parent_asked_for(key):
    """GitHub reads no parent back: the caller would report a parent refused that was set."""
    tracker = WritingTracker()
    filings._start(key, REPO, "g-1")
    asyncio.run(tracker.create_issue(REPO, "Fix the build", _text(key), ["muxxy"], parent="github:o/filings#1"))
    tracker.issues = {ref: replace(issue, parent=None) for ref, issue in tracker.issues.items()}
    create = lambda: tracker.create_issue(REPO, "Fix the build", _text(key), ["muxxy"])  # noqa: E731

    found = asyncio.run(filings.once(key, tracker, REPO, _text(key), create, parent="github:o/filings#1"))

    assert found.parent == "github:o/filings#1" and len(tracker.created) == 1


def test_a_filing_whose_issue_is_gone_from_the_tracker_is_filed_again(key, monkeypatch):
    tracker = WritingTracker()
    first = _file(key, tracker, _text(key))

    async def gone(ref):
        raise TrackerError(f"{ref} was not found", retryable=False, status=404)

    monkeypatch.setattr(tracker, "read", gone)
    again = _file(key, tracker, _text(key))

    assert again.ref != first.ref and len(tracker.created) == 2


def test_a_key_held_by_an_open_issue_is_found_and_one_whose_issue_closed_is_not(key):
    """A finding raised again goes on the open issue that holds it, and a closed issue holds nothing."""
    tracker = WritingTracker()
    first = asyncio.run(tracker.create_issue(REPO, "Follow-ups", _text(key), []))
    other = asyncio.run(tracker.create_issue(REPO, "More follow-ups", _text(key), []))
    one, two, unknown = f"{key}:one", f"{key}:two", f"{key}:unknown"

    asyncio.run(filings.hold([one, two], REPO, first.ref))
    assert asyncio.run(filings.holding(tracker, [one, two, unknown])) == {one: first.ref, two: first.ref}

    asyncio.run(filings.hold([two], REPO, other.ref))
    tracker.issues[first.ref].state = "closed"
    assert asyncio.run(filings.holding(tracker, [one, two])) == {two: other.ref}, "held where it was put last"
    assert asyncio.run(filings.holding(tracker, [])) == {}


class Settling:
    """A tracker that answers make_ready with what it is given for each project, and records assignments."""

    def __init__(self, answers: dict[str, Ready]):
        self.answers = answers
        self.assigned: list[tuple[str, str]] = []

    async def make_ready(self, ref: str) -> Ready:
        return self.answers[ref.split(":")[1].split("-")[0]]

    async def assign(self, ref: str, person: str) -> bool:
        self.assigned.append((ref, person))
        return True


UNSET_VL = Ready(UNSET, "trackers.jira.projects.VL.pickup_status", "The Jira project VL has no pick-up status")


@pytest.fixture
def listed(monkeypatch):
    """What needs the operator lists from this planner, fresh for each test, and each time it was sent again."""
    sent: list[int] = []
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: sent.append(len(fallback.DEFAULTED)))
    return sent


def test_a_project_with_no_pickup_status_is_listed_once_and_told_to_the_first_filer_only(listed):
    """About 225 issues Muxxy filed on its own sat in Draft with nothing said (2026-12-11): their project named no
    pick-up status, and settle took that as done."""
    tracker = Settling({"VL": UNSET_VL})

    first = asyncio.run(filings.settle(tracker, "jira:VL-1", "acct-1"))
    second = asyncio.run(filings.settle(tracker, "jira:VL-2"))

    assert first.unset == UNSET_VL.said and first.moved is None, "the first filer logs it"
    assert second.unset == "", "one problem for the project, not one for each issue"
    assert fallback.DEFAULTED == {
        UNSET_VL.setting: {"setting": UNSET_VL.setting, "value": "", "default": fallback.NOT_SET, "fix": UNSET_VL.said}
    }
    assert listed == [1], "what needs the operator is told once"
    assert tracker.assigned == [("jira:VL-1", "acct-1")], "the issue is still assigned"


def test_each_project_with_no_pickup_status_is_its_own_problem(listed):
    other = Ready(UNSET, "trackers.jira.projects.OPS.pickup_status", "The Jira project OPS has no pick-up status")
    tracker = Settling({"VL": UNSET_VL, "OPS": other})

    said = [asyncio.run(filings.settle(tracker, ref)).unset for ref in ("jira:VL-1", "jira:OPS-1", "jira:OPS-2")]

    assert said == [UNSET_VL.said, other.said, ""]
    assert set(fallback.DEFAULTED) == {UNSET_VL.setting, other.setting}


@pytest.mark.parametrize("outcome", [MOVED, THERE])
def test_a_project_that_moves_an_issue_again_leaves_what_needs_the_operator(listed, outcome):
    tracker = Settling({"VL": UNSET_VL})
    asyncio.run(filings.settle(tracker, "jira:VL-1"))

    tracker.answers["VL"] = Ready(outcome, UNSET_VL.setting)
    settled = asyncio.run(filings.settle(tracker, "jira:VL-2"))

    assert settled == filings.Settled() and fallback.DEFAULTED == {} and listed == [1, 0]
    tracker.answers["VL"] = UNSET_VL
    assert asyncio.run(filings.settle(tracker, "jira:VL-3")).unset == UNSET_VL.said, "and comes back if it empties"


def test_a_tracker_with_no_statuses_is_no_problem(listed):
    settled = asyncio.run(filings.settle(Settling({"o/r#1": Ready(NO_STATUS)}), "github:o/r#1"))

    assert settled == filings.Settled() and fallback.DEFAULTED == {} and listed == []


def test_a_save_of_another_kind_or_of_a_project_left_empty_keeps_what_needs_the_operator(listed):
    tracker = Settling({"VL": UNSET_VL})
    asyncio.run(filings.settle(tracker, "jira:VL-1"))
    fallback.DEFAULTED["MH_A_SECONDS"] = {"setting": "MH_A_SECONDS", "value": "x", "default": "3.0", "fix": "Set it"}
    filled = _trackers({"VL": {"pickup_status": "Ready"}})

    filings.pickup_saved("repos", filled)
    filings.pickup_saved("trackers", _trackers({"VL": {}, "OPS": {"pickup_status": "Ready"}}))
    assert set(fallback.DEFAULTED) == {UNSET_VL.setting, "MH_A_SECONDS"} and listed == [1]

    filings.pickup_saved("trackers", filled)
    assert set(fallback.DEFAULTED) == {"MH_A_SECONDS"} and listed == [1, 1], "only the filled project leaves"


UNSET_OPS = Ready(UNSET, "trackers.jira.projects.OPS.pickup_status", "The Jira project OPS has no pick-up status")


def _trackers(projects: dict) -> dict:
    """A trackers configuration with Jira set up over these projects."""
    jira = {"site": "https://example.atlassian.net", "default_project": "VL", "projects": projects}
    return {"default": "github", "trackers": {"github": {}, "jira": jira}}


@pytest.fixture
def reported(monkeypatch, api, parts):  # noqa: F811
    """The planner, sending its settings report to its events each time it changes, as it does once started
    (cli._report_settings), and its trackers configuration as it was once the test ends."""
    events = parts[0]
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: events.emit("settings_checked", fallback.checked("planner")))
    before = api.get("/v1/config/trackers", headers=OPERATOR).json()["version"]
    yield api
    api.post("/v1/config/trackers/rollback", json={"version": before}, headers=OPERATOR)


def _unset_listed(client) -> set[str]:
    """The settings Needs you lists, by name."""
    needs = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    return {n["title"] for n in needs if n["action"] == "fix_setting"}


def _settle_unset(*refs: str) -> None:
    tracker = Settling({"VL": UNSET_VL, "OPS": UNSET_OPS})
    for ref in refs:
        asyncio.run(filings.settle(tracker, ref))


def test_a_trackers_save_that_names_a_projects_pickup_status_drops_it_from_needs_you_at_once(reported):
    """An admin set the pick-up status, and Needs you kept saying it was not set until an issue filed there moved
    or the planner restarted. They could not tell whether the save worked."""
    _settle_unset("jira:VL-1", "jira:OPS-1")
    assert _unset_listed(reported) >= {UNSET_VL.setting, UNSET_OPS.setting}

    saved = reported.put(
        "/v1/config/trackers",
        json={"document": _trackers({"VL": {"pickup_status": "Ready"}, "OPS": {}})},
        headers=OPERATOR,
    )

    assert saved.status_code == 200, saved.text
    listed = _unset_listed(reported)
    assert UNSET_VL.setting not in listed, "the project the save filled leaves Needs you"
    assert UNSET_OPS.setting in listed, "the project the save left empty stays"


class Moving:
    """A tracker of open issues in the Jira project VL, whose workflow refuses the move to the pick-up status while
    `refusal` is set, and whose project names no pick-up status while `pickup` is empty."""

    REFUSAL = "VL-1 is 'Draft' and its workflow has no move to 'Ready', the project's pick-up status, from there."

    def __init__(self, *refs: str) -> None:
        self.refusal, self.pickup = self.REFUSAL, "Ready"
        self.issues = {
            ref: Issue(ref=ref, repo="", number=1, title="Follow-ups", body="", labels=[], state="open") for ref in refs
        }
        self.status = dict.fromkeys(refs, "Draft")

    async def read(self, ref: str) -> Issue:
        return self.issues[ref]

    async def make_ready(self, ref: str) -> Ready:
        if not self.pickup:
            return UNSET_VL
        if self.refusal:
            raise TrackerError(self.refusal, status=400)
        moved, self.status[ref] = self.status[ref] != self.pickup, self.pickup
        return Ready(MOVED if moved else THERE, UNSET_VL.setting)


@pytest.fixture
def recording(reported, parts):  # noqa: F811
    """The planner with filings.settle recording into its events, as it does once it serves."""
    filings.install(parts[0])
    yield reported, parts[0]
    filings.install(None)


def _asked(client) -> dict[str, dict]:
    """The issues Needs you asks to move, by ref."""
    needs = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    return {n["ref"]: n for n in needs if n["action"] == "move_filed_issue"}


def test_a_refused_move_shows_on_needs_you_and_leaves_once_the_issue_moves(recording):
    client, events = recording
    ref = f"jira:VL-{uuid.uuid4().int % 10**6}"
    tracker = Moving(ref)

    settled = asyncio.run(filings.settle(tracker, ref))

    assert isinstance(settled.moved, TrackerError)
    need = _asked(client)[ref]
    assert need["asks"] == "Move the issue" and need["goal_id"] == ""
    assert Moving.REFUSAL.rstrip(".") in need["what"], "the tracker's reason"
    assert "the issue's workflow, or the pick-up status under Configuration, Issue trackers" in need["what"]

    asyncio.run(filings.recheck(tracker, events))
    assert ref in _asked(client), "still refused: still asked"

    tracker.refusal = ""
    assert asyncio.run(filings.recheck(tracker, events)) == [ref]
    assert tracker.status[ref] == "Ready" and ref not in _asked(client)


def test_a_refused_move_leaves_needs_you_once_the_issue_closes(recording):
    client, events = recording
    ref = f"jira:VL-{uuid.uuid4().int % 10**6}"
    tracker = Moving(ref)
    asyncio.run(filings.settle(tracker, ref))
    assert ref in _asked(client)

    tracker.issues[ref] = replace(tracker.issues[ref], state="closed")
    asyncio.run(filings.recheck(tracker, events))

    assert ref not in _asked(client) and tracker.status[ref] == "Draft"


def test_a_project_with_no_pickup_status_shows_on_needs_you_and_its_issue_moves_once_it_names_one(recording):
    client, events = recording
    ref = f"jira:VL-{uuid.uuid4().int % 10**6}"
    tracker = Moving(ref)
    tracker.pickup = tracker.refusal = ""

    asyncio.run(filings.settle(tracker, ref))

    assert UNSET_VL.setting in _unset_listed(client), "one need for the project, under its setting"
    assert ref not in _asked(client), "not one for each issue"

    tracker.pickup = "Ready"
    asyncio.run(filings.recheck(tracker, events))
    assert tracker.status[ref] == "Ready" and UNSET_VL.setting not in _unset_listed(client)


def test_a_move_muxxy_could_not_ask_for_shows_on_needs_you_with_what_failed(recording):
    client, _ = recording
    ref = f"jira:VL-{uuid.uuid4().int % 10**6}"

    class Broken(Moving):
        async def make_ready(self, ref: str) -> Ready:
            raise KeyError("fields")

    settled = asyncio.run(filings.settle(Broken(ref), ref))

    assert isinstance(settled.moved, KeyError), "returned for the filer to log, never raised"
    what = _asked(client)[ref]["what"]
    assert f"Muxxy could not ask the tracker to move it: {filings.UNASKED}." in what
    assert "KeyError" not in what, "the error's kind stays in the log"


class PagedEvents:
    """The planner's events of one type, read as the event store pages them: the first `limit` after
    from_position, or with before_position the last `limit` before it."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def emit(self, event_type: str, payload: dict, **fields: object) -> None:
        self.events.append({"position": len(self.events) + 1, "event_type": event_type, "payload": payload})

    def read(self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters):
        assert filters == {"event_type": filings.PICKUP_EVENT}
        after = [e for e in self.events if e["position"] > from_position]
        if before_position is not None:
            return {"events": [e for e in after if e["position"] < before_position][-limit:]}
        return {"events": after[:limit]}


def test_an_issue_still_waiting_stays_listed_and_rechecked_after_many_later_events(monkeypatch, listed):
    """A read of the newest 500 events alone dropped an older refused issue from Needs you, and recheck stopped
    trying it, while it stayed open before its pick-up status."""
    events = PagedEvents()
    monkeypatch.setattr(filings, "_events", events)
    waiting = "jira:VL-1"
    tracker = Moving(waiting)
    asyncio.run(filings.settle(tracker, waiting))
    for n in range(filings.EVENTS_READ + 1):
        events.emit(filings.PICKUP_EVENT, {"ref": f"jira:VL-{n + 2}", "state": filings.READY, "reason": ""})

    assert [item["ref"] for item in filings.unmoved(events)] == [waiting]

    tracker.refusal = ""
    assert asyncio.run(filings.recheck(tracker, events)) == [waiting]
    assert tracker.status[waiting] == "Ready" and filings.unmoved(events) == []


def test_a_rollback_to_a_version_that_names_a_projects_pickup_status_drops_it_from_needs_you(reported):
    def save(projects: dict) -> int:
        saved = reported.put("/v1/config/trackers", json={"document": _trackers(projects)}, headers=OPERATOR)
        assert saved.status_code == 200, saved.text
        return saved.json()["version"]

    named = save({"VL": {"pickup_status": "Ready"}, "OPS": {}})
    save({"VL": {}, "OPS": {}})
    _settle_unset("jira:VL-2", "jira:OPS-2")
    assert _unset_listed(reported) >= {UNSET_VL.setting, UNSET_OPS.setting}

    rolled = reported.post("/v1/config/trackers/rollback", json={"version": named}, headers=OPERATOR)

    assert rolled.status_code == 200, rolled.text
    listed = _unset_listed(reported)
    assert UNSET_VL.setting not in listed and UNSET_OPS.setting in listed
