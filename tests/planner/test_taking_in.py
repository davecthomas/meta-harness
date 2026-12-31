"""An issue a person wrote is made ready by the issue builder as its goal takes it in (planner/taking_in.py): what
it lacks is drafted and written into it, it is sized once for its words, and one too large for one run is split into
parts the builder files, at every autonomy level, with no button to press. One that could not be completed or sized,
or that a section could not be written into, waits for its plan as it reads (tests/planner/test_intake.py plans one).

The goal and its sweep run against Postgres with a fake tracker, a fake Task API and a fake event service. No model
is called: the builder's calls are answered by tests/conftest.py (no_model_for_issues), and sizing by the fake sizer.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import ai, db, errors, outbound, problems
from meta_harness.outbound import credentials
from meta_harness.planner import completing, filings, issue_builder, splits, store, taking_in
from meta_harness.planner.sweep import SweepResult
from meta_harness.supervisor import ledger
from meta_harness.trackers import TrackerError


from .test_fix_issue import world  # noqa: F401
from .test_issue_builder import PICKUP, muxxy  # noqa: F401
from .test_planner import OPERATOR, _number, migrated, registry  # noqa: F401
from .test_sizing import CHECKS, REPO, _goal, _payloads, _shown, _sized, _sweep, _task

COMPLETE = f"Fix the card.\n\nPaths: console\n\n{CHECKS}"
LEVELS = ("ask", "standard", "full", "yolo")
# What the builder's model drafts (tests/conftest.py, no_model_for_issues).
CHECKS_DRAFTED, PATHS_DRAFTED = "- `make test`", "Paths: src"
# What completing.draft_fix raises for an answer that holds none of the parts asked for.
NONE_DRAFTED = "The model drafted none of the parts."
# What outbound.prepare raises when the check for credentials fails.
NOT_CHECKED = (
    "the redact stage could not check the text, so it was not posted. Try again; if it keeps failing, read the "
    "service's log for the stage's error"
)
# What issue_builder._for_model raises when the check for credentials fails on an issue's own text.
UNREAD = "Muxxy could not check the text for credentials, so no model read it"
# The hold of an issue that joined a goal whose owner is asked to plan again (sweep.py).
PLAN_AGAIN = "it joined the goal after its plan was approved, so the plan does not cover it. Press Plan again"


@pytest.fixture
def every_level(monkeypatch):
    """A task policy that offers every level of autonomy."""
    from meta_harness.config import store as config_store

    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: {**current(kind), "autonomy_modes": list(LEVELS)} if kind == "task_policy" else current(kind),
    )


def _link(ref: str) -> dict:
    with db.connect(autocommit=True) as conn:
        found = store.link(conn, ref)
    assert found is not None
    return found


def _goal_row(goal: dict) -> dict:
    with db.connect(autocommit=True) as conn:
        found = store.get(conn, goal["id"])
    assert found is not None
    return found


def _asked(client) -> list[str]:
    """The refs of the issues the needs list asks a person about."""
    return [need.get("ref") for need in client.get("/v1/needs", headers=OPERATOR).json()["needs"]]


@pytest.mark.parametrize("autonomy", LEVELS)
def test_an_issue_no_plan_covers_is_completed_in_place_at_every_level_with_no_button(
    world,  # noqa: F811
    unplanned,
    every_level,
    autonomy,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client, autonomy=autonomy)
    ref = tracker.add(REPO, _number(), body="Fix the card.", labels=[goal["label"]])
    unplanned.add(ref)

    swept = _sweep(client, goal)

    # Its checks and its Paths: line are written into it, each a section the writing pass read, and it is Muxxy's.
    assert [(r, heading) for r, heading, _ in tracker.sections] == [(ref, "Acceptance checks"), (ref, "Paths")]
    assert tracker.marked == [ref]
    assert tracker.issues[ref].checks == ["make test"] and tracker.issues[ref].paths == ["src"]
    [drafted] = _payloads(events, "issue_fix_drafted")
    assert (drafted["ref"], drafted["goal_id"]) == (ref, goal["id"])
    # It is sized as it reads now, once, and then waits for a plan as any issue that joined after one.
    assert sizer.calls == [ref] and _sized(events, ref) == [(goal["id"], "0.0002")]
    assert ref in swept["held"] and _task(tasks, ref) is None
    card = _shown(client, goal)[ref]
    assert card["held_kind"] == "after_plan" and card["missing"] == [] and card["fixable"] is False

    if autonomy in ("full", "yolo"):
        # A goal that asks nobody plans again itself to take it in.
        assert _goal_row(goal)["status"] == "planning"
        return
    _sweep(client, goal)
    assert len(tracker.sections) == 2 and sizer.calls == [ref], "nothing is written or paid for twice"


def test_an_issue_a_plan_decided_on_is_sized_and_never_completed_again(world):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    gap = tracker.add(REPO, _number(), body=f"Fix it.\n\n{CHECKS}", labels=[goal["label"]])
    large = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    sizer.answers[large] = {"size": "large", "reasons": ["22 files"], "missing": [], "split": ["One", "Two"]}

    _sweep(client, goal)

    # The plan's run completed what it decided on: the builder writes nothing into it, and a large one runs as one.
    assert tracker.sections == [] and _payloads(events, "issue_fix_drafted") == []
    assert _task(tasks, gap) is not None and _shown(client, goal)[gap]["missing"] == ["paths"]
    assert (_task(tasks, large) or {}).get("complexity") == "high" and tracker.created == []
    assert sorted(sizer.calls) == sorted([gap, large])


@pytest.fixture
def drafts(monkeypatch) -> dict:
    """The builder's calls that draft what an issue lacks: the refs asked about, the parts each asked for, and the
    parts the model answers with none of, which completing.draft_fix raises as a FixError."""
    state = {"asked": [], "parts": [], "fail": ()}
    draft_fix = completing.draft_fix

    async def asked(issue, parts, *args, **kwargs):
        state["asked"].append(issue.ref)
        state["parts"].append(list(parts))
        if set(state["fail"]) & set(parts):
            raise completing.FixError(NONE_DRAFTED)
        return await draft_fix(issue, parts, *args, **kwargs)

    monkeypatch.setattr(completing, "draft_fix", asked)
    return state


@pytest.fixture
def stopped(monkeypatch) -> list[str]:
    """The words the check for credentials fails on, so the text that holds them is not posted (outbound.Blocked)."""
    words: list[str] = []
    redact = credentials.redact

    def check(text):
        if any(each in text for each in words):
            raise RuntimeError("bad pattern")
        return redact(text)

    monkeypatch.setattr(credentials, "enabled", lambda: True)
    monkeypatch.setattr(credentials, "redact", check)
    return words


@pytest.fixture
def rejects(world, monkeypatch) -> dict:  # noqa: F811
    """The headings of the sections the tracker does not accept, and every heading it was sent."""
    tracker = world[2]
    state = {"headings": (), "sent": []}
    add_section = tracker.add_section

    async def add(ref, heading, text):
        state["sent"].append(str(heading))
        if heading in state["headings"]:
            raise TrackerError("403: Muxxy may not edit it", retryable=False, status=403)
        await add_section(ref, heading, text)

    monkeypatch.setattr(tracker, "add_section", add)
    return state


def _could_not(caplog) -> list[tuple[str, type]]:
    """What was logged of issues the builder could not make ready, each with the kind of error its record carries."""
    said = [r for r in caplog.records if "could not make" in r.getMessage()]
    return [(r.getMessage(), type(errors.carried(r))) for r in said]


def test_a_draft_no_answer_satisfied_is_logged_as_muxxys_own_fault_and_never_as_an_outage(
    world,  # noqa: F811
    unplanned,
    monkeypatch,
    caplog,
):
    """The model answered each ask, and Muxxy could use none (ai.UnusableAnswer): no system is down. The warning carries
    its error, so System health marks it a defect whatever mark the log call gives it."""
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body="Fix the card.\n\nPaths: console", labels=[goal["label"]])
    unplanned.add(ref)

    async def unusable(issue, parts, *args, **kwargs):
        wrong = "The model left the acceptance checks empty."
        try:
            raise ai.UnusableAnswer(wrong, ai.Answer(data={}, model="claude:m", usd="0", raw={}))
        except ai.UnusableAnswer as err:
            raise completing.FixError(wrong) from err

    monkeypatch.setattr(completing, "draft_fix", unusable)

    with caplog.at_level(logging.WARNING, "meta_harness.planner"):
        assert _sweep(client, goal)["unplanned"] == [ref], "it still goes on to its plan"

    [record] = [r for r in caplog.records if "could not make" in r.getMessage()]
    assert type(errors.carried(record)) is ai.UnusableAnswer and problems.mark(record) == problems.DEFECT


@pytest.mark.parametrize("body", ["Fix the card.\n\nPaths: console", COMPLETE], ids=["completing", "sizing"])
def test_an_issue_whose_own_text_the_credential_check_fails_on_goes_to_its_plan_and_stops_no_other_issue(
    world,  # noqa: F811
    unplanned,
    drafts,
    stopped,
    caplog,
    body,
):
    """The check runs before a model reads the issue. Its failure left `take_in` as it was and ended the goal's whole
    sweep, on every sweep, so the goal planned none of its new issues."""
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"{body}\n\nA line the check fails on.", labels=[goal["label"]])
    other = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    unplanned.update({ref, other})
    stopped.append("A line the check fails on.")

    with caplog.at_level(logging.WARNING, "meta_harness.planner"):
        swept = _sweep(client, goal)
        assert sorted(swept["unplanned"]) == sorted([ref, other]), "both go on to their plan"
        assert ref not in drafts["asked"] and ref not in sizer.calls, "no model read the text that was not checked"
        assert _link(other)["size"] == "small", "the goal's other issue is taken in as any is"
        assert sorted(_sweep(client, goal)["unplanned"]) == sorted([ref, other])

    said = f"could not make {ref} ready as goal {goal['id']} took it in: {UNREAD}"
    assert _could_not(caplog) == [(said, outbound.Blocked)], "once, while its text is the same"


def _wait_over(goal: dict, ref: str) -> None:
    """The wait after the builder's failed try is over, as it is ten minutes later."""
    key = taking_in.key(goal["id"], ref)
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    filings.keep(key, not_completed={**filings.kept(key)["not_completed"], "next_at": past})


@pytest.mark.parametrize("step", ["completing", "checking", "sizing"])
def test_an_issue_the_builder_could_not_make_ready_waits_for_its_plan_and_its_words_are_paid_for_once(
    world,  # noqa: F811
    unplanned,
    drafts,
    stopped,
    caplog,
    step,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    body = COMPLETE if step == "sizing" else "Fix the card.\n\nPaths: console"
    ref = tracker.add(REPO, _number(), body=body, labels=[goal["label"]])
    unplanned.add(ref)
    sizer.fail = step == "sizing"
    if step == "completing":
        drafts["fail"] = ("acceptance_checks",)
    elif step == "checking":
        stopped.append(CHECKS_DRAFTED)
    paid = sizer.calls if step == "sizing" else drafts["asked"]

    with caplog.at_level(logging.WARNING, "meta_harness.planner"):
        swept = _sweep(client, goal)

        # It waits for a plan as any issue that joined after one, with that hold's reason and button.
        assert ref in swept["held"] and swept["unplanned"] == [ref]
        link = _link(ref)
        assert (link["held_kind"], link["held_reason"]) == ("after_plan", PLAN_AGAIN)
        assert link["task_id"] is None and tracker.sections == [] and paid == [ref]
        card = _shown(client, goal)[ref]
        assert card["held_buttons"] == ["replan"] and card["fixable"] is False

        # Its planning run fills in what it lacks: nothing more is paid for these words, however long it waits.
        _wait_over(goal, ref)
        assert _sweep(client, goal)["unplanned"] == [ref]
        assert paid == [ref] and _link(ref)["held_reason"] == PLAN_AGAIN

    why = {"completing": NONE_DRAFTED, "checking": NOT_CHECKED, "sizing": "the HTTP Gateway is unreachable"}[step]
    said = f"could not make {ref} ready as goal {goal['id']} took it in: {why.rstrip('.')}"
    # The record carries the error whose kind the failure has (errors.meaning). A check that could not run is Muxxy's
    # own fault under the builder's error, so System health never reads it as an outage.
    kind = outbound.Blocked if step == "checking" else issue_builder.Incomplete
    assert _could_not(caplog) == [(said, kind)], "once a try"

    # Its author edits it: the new words are tried at once.
    drafts["fail"], sizer.fail = (), False
    stopped.clear()
    tracker.issues[ref].body += "\n\nOnly the sizing card."
    _sweep(client, goal)
    assert paid == [ref, ref] and _link(ref)["held_kind"] == "after_plan" and _link(ref)["size"] == "small"
    completed = [] if step == "sizing" else [(ref, "Acceptance checks")]
    assert [(r, heading) for r, heading, _ in tracker.sections] == completed


def test_a_part_that_passed_its_check_beside_one_that_did_not_is_not_paid_for_again(
    world,  # noqa: F811
    unplanned,
    drafts,
    stopped,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body="Fix the card.", labels=[goal["label"]])
    unplanned.add(ref)
    stopped.append(CHECKS_DRAFTED)
    _sweep(client, goal)
    assert drafts["parts"] == [["acceptance_checks", "paths"]] and tracker.sections == []
    kept = filings.kept(taking_in.key(goal["id"], ref))["drafted"]
    assert kept == {"paths": PATHS_DRAFTED}, "the words that were stopped may hold a credential"

    stopped.clear()
    tracker.issues[ref].body += "\n\nOnly the sizing card."
    _sweep(client, goal)

    assert drafts["parts"][1:] == [["acceptance_checks"]]
    assert [heading for _, heading, _ in tracker.sections] == ["Acceptance checks", "Paths"]


@pytest.mark.parametrize("sizes", [True, False], ids=["sized", "sizing off"])
def test_an_issue_whose_tracker_rejects_a_section_waits_for_its_plan_and_is_written_into_again_once_it_changed(
    world,  # noqa: F811
    unplanned,
    drafts,
    rejects,
    caplog,
    sizes,
):
    client, events, tracker, tasks, sizer = world
    sizer.off = not sizes
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body="Fix the card.", labels=[goal["label"]])
    unplanned.add(ref)
    rejects["headings"] = ("Paths",)

    with caplog.at_level(logging.WARNING, "meta_harness.planner"):
        swept = _sweep(client, goal)

        assert swept["unplanned"] == [ref] and swept["errors"] == []
        assert (_link(ref)["held_kind"], _link(ref)["held_reason"]) == ("after_plan", PLAN_AGAIN)
        assert [heading for _, heading, _ in tracker.sections] == ["Acceptance checks"], "the one it took stays"
        sized = [(goal["id"], "0.0002")] if sizes else []
        assert _sized(events, ref) == sized, "the sizing paid for before the section was sent is recorded"
        if sizes:
            assert _shown(client, goal)[ref]["missing"] == ["paths"], "it was sized with the section it has not got"

        # Its planning run reads the issue as it is now: nothing is written into it or paid for, however long it waits.
        _wait_over(goal, ref)
        calls = len(sizer.calls)
        assert _sweep(client, goal)["unplanned"] == [ref]
        assert rejects["sent"] == ["Acceptance checks", "Paths"] and drafts["asked"] == [ref]
        assert _sized(events, ref) == sized and (not sizes or len(sizer.calls) == calls)

    said = f"could not make {ref} ready as goal {goal['id']} took it in: 403: Muxxy may not edit it"
    assert _could_not(caplog) == [(said, TrackerError)], "once a try"

    # Its author edits it: the section is sent again at once, as it was drafted.
    rejects["headings"] = ()
    tracker.issues[ref].body += "\n\nOnly the sizing card."
    _sweep(client, goal)
    assert rejects["sent"][2:] == ["Paths"] and drafts["asked"] == [ref]
    assert tracker.issues[ref].paths == ["src"] and _link(ref)["held_kind"] == "after_plan"


def test_a_too_large_issue_whose_tracker_rejects_a_section_is_still_held_for_its_size(
    world,  # noqa: F811
    unplanned,
    drafts,
    rejects,
    monkeypatch,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body="Fix the card.\n\nPaths: console", labels=[goal["label"]])
    unplanned.add(ref)
    rejects["headings"] = ("Acceptance checks",)
    sizer.answers[ref] = {"size": "large", "reasons": ["22 files"], "missing": [], "split": ["One", "Two"]}

    async def failing(issue, titles, transport=None, origin=""):
        raise splits.SplitError("the HTTP Gateway answered 503: busy")

    monkeypatch.setattr(splits, "draft", failing)

    swept = _sweep(client, goal)

    assert rejects["sent"] == ["Acceptance checks"] and tracker.sections == []
    assert _link(ref)["held_kind"] == "size" and swept["unplanned"] == [] and ref in _asked(client)


def test_a_sizing_paid_for_before_the_outcome_could_not_be_drafted_is_recorded_once(
    world,  # noqa: F811
    unplanned,
    drafts,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    unplanned.add(ref)
    sizer.answers[ref] = {"size": "small", "reasons": [], "missing": ["testable_outcome"], "split": []}
    drafts["fail"] = ("testable_outcome",)

    assert _sweep(client, goal)["unplanned"] == [ref]
    assert drafts["parts"] == [["testable_outcome"]] and _sized(events, ref) == [(goal["id"], "0.0002")]

    # Its plan keeps it: the sizing kept is the one the goal goes on with.
    unplanned.discard(ref)
    _sweep(client, goal)
    assert _link(ref)["size"] == "small" and _task(tasks, ref) is not None
    assert sizer.calls == [ref] and _sized(events, ref) == [(goal["id"], "0.0002")]


def test_an_issue_a_release_before_held_as_not_made_ready_is_listed_for_planning_by_the_next_sweep(
    world,  # noqa: F811
    unplanned,
    drafts,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Fix the card.\n\n{CHECKS}", labels=[goal["label"]])
    unplanned.add(ref)
    drafts["fail"] = ("paths", "acceptance_checks")
    _sweep(client, goal)
    # As that release left it: its hold, and the failed try, which named no step, with hours of its wait to go.
    held = "Muxxy could not fill in what it lacks: busy. It tries again at 10:20 UTC, or you can add it yourself"
    key = taking_in.key(goal["id"], ref)
    failed = filings.kept(key)["not_completed"]
    due = (datetime.now(UTC) + timedelta(hours=6)).isoformat()
    filings.keep(key, not_completed={**{k: v for k, v in failed.items() if k != "step"}, "next_at": due})
    with db.connect(autocommit=True) as conn:
        store.set_link_held(conn, ref, held, "gaps")
    assert _link(ref)["held_kind"] == "gaps"

    swept = _sweep(client, goal)

    assert swept["unplanned"] == [ref]
    assert (_link(ref)["held_kind"], _link(ref)["held_reason"]) == ("after_plan", PLAN_AGAIN)
    assert drafts["asked"] == [ref], "nothing more is paid for the words it failed on"


def test_an_issue_that_could_not_be_completed_is_sized_as_soon_as_its_plan_decided_on_it(
    world,  # noqa: F811
    unplanned,
    drafts,
):
    """The wait after a failed draft holds back no sizing: with no size, an issue with no checks starts no task."""
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body="Fix the card.\n\nPaths: console", labels=[goal["label"]])
    unplanned.add(ref)
    drafts["fail"] = ("paths", "acceptance_checks")
    _sweep(client, goal)
    assert sizer.calls == [], "nothing is sized before it is complete"

    # Its plan keeps it and adds nothing, before the wait after the failed try is over.
    unplanned.discard(ref)
    _sweep(client, goal)

    assert sizer.calls == [ref] and _link(ref)["size"] == "small"
    assert _task(tasks, ref) is not None and drafts["asked"] == [ref]


def test_an_issue_too_large_for_one_run_is_split_and_each_part_is_recorded_before_its_move(
    muxxy,  # noqa: F811
    unplanned,
):
    client, events, tracker, tasks = muxxy
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    unplanned.add(ref)
    tracker.sizer.large.add(ref)
    recorded: dict[str, list[str]] = {}
    move = tracker.make_ready

    async def watched(moved: str):
        recorded[moved] = list(_link(ref)["split_into"] or [])
        return await move(moved)

    tracker.make_ready = watched

    _sweep(client, goal)

    created = _link(ref)["split_into"]
    assert [issue.title for issue in tracker.created] == ["One", "Two"] and len(created) == 2
    assert recorded == {created[0]: created[:1], created[1]: created}, "each part is on the goal before its move"
    assert {part: tracker.status[part] for part in created} == dict.fromkeys(created, PICKUP)
    number = "#" + ref.rsplit("#", 1)[-1]
    assert all(f"\nSplit from {number}\n" in issue.body for issue in tracker.created)
    assert all(issue.labels == [goal["label"]] for issue in tracker.created)
    assert getattr(tracker, "sections", []) == [], "nothing is written into the original"
    [done] = ledger.read(ref=ref)
    assert (done["remedy"], done["situation"], done["outcome"], done["try"]) == ("auto_split", "held_large", "done", 1)
    assert _payloads(events, "split_drafted")[-1]["usd_cost"] == "0.0030"
    assert _payloads(events, "issue_split")[-1] == {"ref": ref, "goal_id": goal["id"], "issues": created}
    card = _shown(client, goal)[ref]
    assert card["split_into"] == created and card["held_buttons"] == []

    _sweep(client, goal)
    assert len(tracker.created) == 2 and len(ledger.read(ref=ref)) == 1, "split once"


def test_a_failed_split_holds_the_issue_with_split_and_run_as_one_task_and_is_not_tried_past_its_tries(
    world,  # noqa: F811
    unplanned,
    monkeypatch,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    unplanned.add(ref)
    sizer.answers[ref] = {"size": "large", "reasons": ["22 files"], "missing": [], "split": ["One", "Two"]}
    asked: list[str] = []

    async def failing(issue, titles, transport=None, origin=""):
        asked.append(issue.ref)
        raise splits.SplitError("the HTTP Gateway answered 503: busy")

    monkeypatch.setattr(splits, "draft", failing)

    _sweep(client, goal)

    link = _link(ref)
    assert link["held_kind"] == "size" and link["split_into"] is None and tracker.created == []
    assert link["held_reason"] == (
        "it is too large for one run, and Muxxy could not split it: the HTTP Gateway answered 503: busy. "
        "Press Split, or Run as one task"
    )
    card = _shown(client, goal)[ref]
    assert card["held_buttons"] == ["split", "run_anyway"] and card["fixable"] is False
    assert ref in _asked(client)
    [failed] = ledger.read(ref=ref)
    assert (failed["outcome"], failed["try"], failed["of"]) == ("failed", 1, 1)
    assert failed["next"] == "split it, or run it as one, from the goal's page"

    # Its one try is used: it waits for a person, and nothing is drafted or recorded again.
    _sweep(client, goal)
    assert asked == [ref] and len(ledger.read(ref=ref)) == 1 and _link(ref)["held_reason"] == link["held_reason"]

    # A person's Run as one task keeps it whole: once a plan takes it in, it runs.
    ran = client.post(f"/v1/goals/{goal['id']}/issues/run-anyway", json={"ref": ref}, headers=OPERATOR)
    assert ran.status_code == 200, ran.text
    unplanned.discard(ref)
    _sweep(client, goal)
    assert (_task(tasks, ref) or {}).get("complexity") == "high"


# The parts the fake sizer suggests for the issue `large` adds, which the fake split drafts, each after the one before.
PARTS = ["One", "Two", "Three"]
# What the tracker answers for a part it does not accept.
NOT_ACCEPTED = "400: the field Team is required"
# What stops a text whose check for credentials fails before a model reads it (issue_builder._for_model).
NOT_READ = "Muxxy could not check the text for credentials, so no model read it"


def _tries(monkeypatch, most: int) -> None:
    """A task policy that lets Muxxy split an issue itself MOST times."""
    from meta_harness.config import store as config_store

    current = config_store.current_document

    def document(kind):
        found = current(kind)
        if kind != "task_policy":
            return found
        return {**found, "remedies": {**(found.get("remedies") or {}), "auto_split": most}}

    monkeypatch.setattr(config_store, "current_document", document)


@pytest.fixture
def large(world, unplanned, stopped, monkeypatch) -> dict:  # noqa: F811
    """A goal and an issue of its label too large for one run, whose split makes PARTS. rejected: the titles of the
    parts the tracker does not accept. sent: the title of each part it was asked for. drafted: the issue as the split
    model read it, once for each split paid for. during: what happens as the tracker is asked for a part. stopped: the
    words a check stops."""
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    unplanned.add(ref)
    sizer.answers[ref] = {"size": "large", "reasons": ["22 files"], "missing": [], "split": PARTS}
    state = {"goal": goal, "ref": ref, "rejected": set(), "sent": [], "drafted": [], "during": None, "stopped": stopped}
    create_issue, draft = tracker.create_issue, splits.draft

    async def create(repo, title, body, labels, parent=None):
        state["sent"].append(str(title))
        if state["during"] is not None:
            await state["during"](str(title))
        if str(title) in state["rejected"]:
            raise TrackerError(NOT_ACCEPTED, retryable=False, status=400)
        return await create_issue(repo, title, body, labels, parent)

    async def drafted(issue, titles, transport=None, origin=""):
        state["drafted"].append(issue)
        return await draft(issue, titles, transport, origin or splits.origin_of(issue.ref))

    monkeypatch.setattr(tracker, "create_issue", create)
    monkeypatch.setattr(splits, "draft", drafted)
    return state


def _waits(why: str, filed: list[str]) -> str:
    """The reason the issue is held for its size with once a part of its split could not be filed. FILED: the refs of
    the parts that were."""
    if not filed:
        return f"it is too large for one run, and Muxxy could not split it: {why}. Press Split, or Run as one task"
    names = ", ".join(splits.short(ref) for ref in filed)
    return (
        f"it is too large for one run, and Muxxy could not file all its parts, only {names}: {why}. "
        f"Press Split to file the rest, or Run as one task to take back {names}"
    )


@pytest.mark.parametrize(
    ("stops", "filed_before", "why"),
    [
        ("the tracker, part One", 0, NOT_ACCEPTED),
        ("the tracker, part Two", 1, NOT_ACCEPTED),
        # Every part is made ready before the first is filed.
        ("the check of a part a model reads", 0, NOT_READ),
        ("the check of part Two as it is filed", 1, NOT_CHECKED),
    ],
)
def test_a_split_with_a_part_that_could_not_be_filed_is_held_for_its_size_and_asked_about(
    world,  # noqa: F811
    large,
    caplog,
    stops,
    filed_before,
    why,
):
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    if stops.startswith("the tracker"):
        large["rejected"].add(PARTS[filed_before])
    elif "a model reads" in stops:
        large["stopped"].append("Do Two.")
    else:
        # The line that names part One as the issue it became is written only as part Two is filed.
        large["stopped"].append("Depends on: #")

    with caplog.at_level(logging.WARNING, "meta_harness.planner"):
        swept = _sweep(client, goal)

        filed = [issue.ref for issue in tracker.created]
        assert len(filed) == filed_before and swept["held"].count(ref) == 1 and swept["unplanned"] == []
        link = _link(ref)
        assert (link["held_kind"], link["held_reason"]) == ("size", _waits(why.rstrip("."), filed))
        assert (link["split_into"] or []) == filed and link["size"] == "large", "what was filed stays recorded"
        card = _shown(client, goal)[ref]
        assert card["held_buttons"] == ["split", "run_anyway"] and card["was_split"] is False and card["card"] is True
        assert ref in _asked(client)
        [failed] = ledger.read(ref=ref)
        assert (failed["outcome"], failed["try"], failed["of"]) == ("failed", 1, 1)
        kept = filings.kept(taking_in.key(goal["id"], ref))["not_completed"]
        assert (kept["step"], kept["reason"].rstrip(".")) == (issue_builder.SPLITTING, why.rstrip("."))

        # Its one try is used: no sweep files a part, pays for a split or logs the failure again.
        sent = list(large["sent"])
        again = _sweep(client, goal)
        assert ref in again["held"] and large["sent"] == sent and len(large["drafted"]) == 1
        assert _link(ref)["held_reason"] == link["held_reason"] and len(ledger.read(ref=ref)) == 1

    said = f"could not make {ref} ready as goal {goal['id']} took it in: {why.rstrip('.')}"
    assert [message for message, _ in _could_not(caplog)] == [said], "once a try"


@pytest.mark.parametrize("part", ["One", "Two"])
def test_muxxys_next_split_try_files_only_the_parts_that_are_missing(world, large, monkeypatch, part):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    _tries(monkeypatch, 2)
    large["rejected"].add(part)
    _sweep(client, goal)
    assert _link(ref)["held_kind"] == "size"

    large["rejected"].clear()
    assert ref in _sweep(client, goal)["split"]

    assert [issue.title for issue in tracker.created] == PARTS and len(large["drafted"]) == 1
    link = _link(ref)
    assert link["split_into"] == [issue.ref for issue in tracker.created] and link["held_kind"] == "split"
    assert [(r["outcome"], r["try"]) for r in ledger.read(ref=ref)] == [("done", 2), ("failed", 1)], "the newest first"
    assert ref not in _asked(client)


@pytest.mark.parametrize("part", ["One", "Two"])
def test_a_persons_split_files_only_the_parts_that_are_missing_as_they_left_them(world, large, part):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    large["rejected"].add(part)
    _sweep(client, goal)
    before = [issue.ref for issue in tracker.created]
    at = f"/v1/goals/{goal['id']}/issues"

    drafts = client.post(f"{at}/split-drafts", json={"ref": ref}, headers=OPERATOR).json()["drafts"]

    assert [draft["title"] for draft in drafts] == PARTS[len(before) :] and len(large["drafted"]) == 1, "none paid for"

    # The tracker still does not accept it: the person reads why, and the issue waits as before.
    refused = client.post(f"{at}/split", json={"ref": ref, "issues": drafts}, headers=OPERATOR)
    assert refused.status_code == 502, refused.text
    assert refused.json()["detail"] == (
        f"Muxxy could not file every part of {ref}: {NOT_ACCEPTED}. Press Split again, or Run as one task"
    )
    assert _link(ref)["held_reason"] == _waits(NOT_ACCEPTED, before) and ref in _asked(client)
    assert len(ledger.read(ref=ref)) == 1, "a person's Split is no try of Muxxy's"

    # They change the part it does not accept. A second press while its parts are being filed finds it claimed.
    drafts[0]["title"] = "Another name"
    pressed, claimed = _link(ref), []

    async def again(title: str) -> None:
        claimed.append(taking_in._claim_rest(goal["id"], pressed, events))

    large["during"] = again
    split = client.post(f"{at}/split", json={"ref": ref, "issues": drafts}, headers=OPERATOR)

    assert split.status_code == 201, split.text
    assert claimed == [False] * len(drafts)
    titles = [*PARTS[: len(before)], "Another name", *PARTS[len(before) + 1 :]]
    assert [issue.title for issue in tracker.created] == titles
    created = [issue.ref for issue in tracker.created]
    assert split.json()["created"] == created[len(before) :] and _link(ref)["split_into"] == created
    assert f"Depends on: {splits.short(created[0])}, {splits.short(created[1])}" in tracker.created[-1].body
    assert ref not in _asked(client) and _shown(client, goal)[ref]["held_buttons"] == []
    _sweep(client, goal)
    assert len(tracker.created) == 3, "nothing is filed twice"
    assert len(ledger.read(ref=ref)) == 1, "a person's Split is no try of Muxxy's, done or not"


def test_a_part_a_person_leaves_incomplete_is_not_filed_and_the_issue_waits_as_before(world, large):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    large["rejected"].add("Two")
    _sweep(client, goal)
    sent, waits = list(large["sent"]), _link(ref)["held_reason"]

    left = {"ref": ref, "issues": [{"title": "Two", "body": "Do it."}]}
    refused = client.post(f"/v1/goals/{goal['id']}/issues/split", json=left, headers=OPERATOR)

    assert refused.status_code == 422 and "Two: needs" in refused.json()["detail"]
    assert large["sent"] == sent and (_link(ref)["held_kind"], _link(ref)["held_reason"]) == ("size", waits)


@pytest.mark.parametrize("stands", ["filed just now", "waiting", "done"])
def test_run_as_one_task_takes_back_the_parts_that_were_filed(world, large, unplanned, stands):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    large["rejected"].add("Two")
    _sweep(client, goal)
    [first] = _link(ref)["split_into"]
    closed: list[str] = []

    async def close_unplanned(part: str) -> bool:
        closed.append(part)
        tracker.issues[part].state = "closed"
        return True

    tracker.close_unplanned = close_unplanned
    done = stands == "done"
    if stands != "filed just now":
        _sweep(client, goal)
        assert _link(first)["goal_id"] == goal["id"]
    if done:
        tracker.issues[first].state = "closed"
        _sweep(client, goal)
        assert _link(first)["state"] == "closed"
        assert _link(ref)["state"] == "open", "its parts are not all filed, so it is not done with them"

    ran = client.post(f"/v1/goals/{goal['id']}/issues/run-anyway", json={"ref": ref}, headers=OPERATOR)

    assert ran.status_code == 200, ran.text
    assert closed == ([] if done else [first]), "its work is not done twice"
    assert _payloads(events, "issue_released")[-1]["ref"] == ref
    unplanned.discard(ref)
    _sweep(client, goal)
    task = _task(tasks, ref)
    assert task is not None and task["complexity"] == "high" and _link(ref)["split_into"] is None
    assert (splits.short(first) in task["description"]) is done, "its brief names the work done already"
    part = _task(tasks, first)
    assert len(tracker.created) == 1 and (part is None or done or part["status"] == "canceled")


def test_a_set_aside_issue_with_parts_that_were_filed_takes_them_back_as_it_runs(world, every_level, large, unplanned):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    changed = client.patch(f"/v1/goals/{goal['id']}", json={"autonomy": "yolo"}, headers=OPERATOR)
    assert changed.status_code == 200, changed.text
    large["rejected"].add("Two")
    _sweep(client, goal)
    [first] = _link(ref)["split_into"]
    assert _link(ref)["set_aside"]
    taken: list[str] = []

    async def close_unplanned(part: str) -> bool:
        taken.append(part)
        return True

    tracker.close_unplanned = close_unplanned

    tried = client.post(f"/v1/goals/{goal['id']}/set-aside/retry", json={"ref": ref}, headers=OPERATOR)

    assert tried.status_code == 200, tried.text
    assert taken == [first] and _link(ref)["run_anyway"] and _link(ref)["split_into"] is None


def test_a_changed_text_is_split_anew_when_no_part_of_the_split_before_was_filed(world, large, monkeypatch):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    large["rejected"].add("One")
    _sweep(client, goal)
    at = f"/v1/goals/{goal['id']}/issues/split-drafts"

    # A person who splits it now gets a split of what it says now.
    tracker.issues[ref].body += "\n\nOnly the sizing card."
    client.post(at, json={"ref": ref}, headers=OPERATOR)
    assert ["Only the sizing card." in issue.body for issue in large["drafted"]] == [False, True]
    # So do they once a sweep has sized its new words, which Muxxy has no try left to split.
    _sweep(client, goal)
    client.post(at, json={"ref": ref}, headers=OPERATOR)
    assert len(large["drafted"]) == 3 and _link(ref)["held_kind"] == "size"

    # Muxxy's own next try splits the new words too.
    _tries(monkeypatch, 2)
    large["rejected"].clear()
    sizer.answers[ref]["split"] = ["Four", "Five"]
    tracker.issues[ref].body += "\n\nAnd its test."
    _sweep(client, goal)
    assert "And its test." in large["drafted"][-1].body and [i.title for i in tracker.created] == ["Four", "Five"]


def test_a_persons_own_split_of_a_changed_text_gets_no_part_of_the_split_before(world, large):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    large["rejected"].add("One")
    _sweep(client, goal)
    large["rejected"].clear()

    tracker.issues[ref].body += "\n\nOnly the sizing card."
    own = [{"title": title, "body": f"Do {title}.\n\n{COMPLETE}"} for title in ("Mine", "Mine too")]
    split = client.post(f"/v1/goals/{goal['id']}/issues/split", json={"ref": ref, "issues": own}, headers=OPERATOR)
    assert split.status_code == 201, split.text
    _sweep(client, goal)

    assert [issue.title for issue in tracker.created] == ["Mine", "Mine too"]


@pytest.mark.parametrize("tries", [1, 2], ids=["no try left", "a try left"])
def test_a_split_stands_as_it_was_made_once_a_part_is_filed_whatever_the_issue_says_then(
    world,  # noqa: F811
    large,
    monkeypatch,
    tries,
):
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    _tries(monkeypatch, tries)
    large["rejected"].add("Two")
    _sweep(client, goal)
    large["rejected"].clear()

    tracker.issues[ref].body += "\n\nOnly the sizing card."
    _sweep(client, goal)

    # Muxxy takes the try it has. With none left the issue asks its owner, who gets the missing parts to change.
    if tries == 2:
        assert [issue.title for issue in tracker.created] == PARTS and ref not in _asked(client)
    else:
        assert [issue.title for issue in tracker.created] == ["One"] and ref in _asked(client)
        at = f"/v1/goals/{goal['id']}/issues/split-drafts"
        drafts = client.post(at, json={"ref": ref}, headers=OPERATOR).json()["drafts"]
        assert [draft["title"] for draft in drafts] == ["Two", "Three"]
    assert len(large["drafted"]) == 1


def test_a_changed_text_that_fits_one_run_goes_on_to_its_plan(world, large):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    large["rejected"].add("One")
    _sweep(client, goal)

    del sizer.answers[ref]
    tracker.issues[ref].body += "\n\nOnly the sizing card."

    assert _sweep(client, goal)["unplanned"] == [ref] and _link(ref)["held_kind"] == "after_plan"


@pytest.mark.parametrize("filed_before", [0, 1])
def test_a_planner_that_stops_right_after_it_claims_a_split_leaves_it_to_the_next_sweep(
    world,  # noqa: F811
    large,
    monkeypatch,
    filed_before,
):
    """The claim keeps, in the same step, that the split's parts are being filed. Kept a step later, an issue whose
    planner stopped between the two read as split for good, with parts missing and nothing to press."""
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    _tries(monkeypatch, 2)
    if filed_before:
        large["rejected"].add("Two")
        _sweep(client, goal)
        assert _link(ref)["held_kind"] == "size" and len(_link(ref)["split_into"]) == 1
        large["rejected"].clear()

    async def stop(kept) -> None:
        raise RuntimeError("the planner stopped")

    async def nothing(*args, **kwargs) -> None:
        """A planner that is killed lets no claim go."""

    with monkeypatch.context() as stopped:
        stopped.setattr(issue_builder, "_filing", stop)
        stopped.setattr(taking_in, "_let_go", nothing)
        with pytest.raises(RuntimeError):
            client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    link = _link(ref)
    assert link["split_into"] is not None and len(link["split_into"]) == filed_before, "claimed, with no part more"
    assert not splits.unfinished(link), "claimed, it reads as split: only the kept split says parts are missing"

    assert ref in _sweep(client, goal)["split"]

    assert [issue.title for issue in tracker.created] == PARTS and len(large["drafted"]) == 1
    link = _link(ref)
    assert link["split_into"] == [issue.ref for issue in tracker.created] and link["held_kind"] == "split"
    _sweep(client, goal)
    assert len(tracker.created) == len(PARTS), "nothing is filed twice"


def test_a_persons_split_a_stopped_planner_cut_short_is_finished_by_the_next_sweep_as_they_left_it(
    world,  # noqa: F811
    large,
    monkeypatch,
):
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]
    large["rejected"].add("Two")
    _sweep(client, goal)
    large["rejected"].clear()
    at = f"/v1/goals/{goal['id']}/issues"
    drafts = client.post(f"{at}/split-drafts", json={"ref": ref}, headers=OPERATOR).json()["drafts"]
    drafts[0]["title"] = "Another name"

    async def stop(kept) -> None:
        raise RuntimeError("the planner stopped")

    with monkeypatch.context() as stopped:
        stopped.setattr(issue_builder, "_filing", stop)
        with pytest.raises(RuntimeError):
            client.post(f"{at}/split", json={"ref": ref, "issues": drafts}, headers=OPERATOR)
    assert _link(ref)["held_kind"] == "split" and len(_link(ref)["split_into"]) == 1

    assert ref in _sweep(client, goal)["split"]

    assert [issue.title for issue in tracker.created] == [PARTS[0], "Another name", *PARTS[2:]]
    assert _link(ref)["split_into"] == [issue.ref for issue in tracker.created]


def test_a_split_a_restart_cut_short_is_finished_by_the_next_sweep_and_by_no_other_work_at_once(world, large):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref = large["goal"], large["ref"]

    async def stop(title: str) -> None:
        if title == "Two":
            raise RuntimeError("the planner stopped")

    large["during"] = stop
    with pytest.raises(RuntimeError):
        client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert _link(ref)["held_kind"] == "split" and len(_link(ref)["split_into"]) == 1

    async def beside(title: str) -> None:
        # A sweep that looks while the parts are being filed leaves them to the work that is at it.
        result = SweepResult(goal["id"])
        await taking_in.finish(goal, tracker.issues[ref], _link(ref), tracker, events, result)
        assert result.split == [] and not taking_in._claim_rest(goal["id"], _link(ref), events)

    large["during"] = beside
    _sweep(client, goal)

    assert [issue.title for issue in tracker.created] == PARTS and len(large["drafted"]) == 1
    assert _link(ref)["split_into"] == [issue.ref for issue in tracker.created]
    assert [r["outcome"] for r in ledger.read(ref=ref)] == ["done"]
