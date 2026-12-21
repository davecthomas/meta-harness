"""Whose words an issue holds (muxxy_devs.authors): kept as Muxxy reads one, files one, splits one and writes into one,
so a Muxxy dev whose words steered a change is always known as its author."""

import asyncio
import dataclasses
import uuid

import pytest

from meta_harness import owners, said, trackers
from meta_harness.planner import change_authors, issue_builder, muxxy_devs, trust
from meta_harness.planner.change_authors import SYSADMIN, Need
from meta_harness.planner.tracker import Issue, TrackerError
from meta_harness.run_service import provenance

import goal_rows

from .test_assignees import _goal as _split_goal
from .test_assignees import _split
from .test_change_authors import ANA, OWN, Jira, _task, own  # noqa: F401
from .test_issue_builder import muxxy  # noqa: F401
from .test_issue_split import Sizes, sizes  # noqa: F401
from .test_planner import Events, migrated, registry  # noqa: F401
from .test_planning import WritingTracker
from .test_trust import PAT, ROOT_USER, SAM, people  # noqa: F401

pytestmark = pytest.mark.db

COMPLETE = "Build it.\n\nPaths: src/a.py\n\n## Acceptance checks\n\n- make test"


def _goal(conn, owner: str, *held: str, repo: str = OWN, audience: str | None = None) -> str:
    """A goal of this person's that holds these issues."""
    goal = goal_rows.insert(conn, owner, repos=[repo], audience=audience)
    for ref in held:
        conn.execute(
            "INSERT INTO planner.issue_link (ref, goal_id, repo, state) VALUES (%s, %s, %s, 'open')", (ref, goal, repo)
        )
    return goal


def _file(goal: str, repo: str = OWN, tracker: WritingTracker | None = None, **fields) -> list[str]:
    draft = issue_builder.Draft(
        f"test:{uuid.uuid4()}", repo, "Build the table", COMPLETE, ("mh:test",), goal_id=goal, **fields
    )
    written = asyncio.run(issue_builder.write(draft, tracker or WritingTracker(), Events()))
    return [issue.ref for issue in written.issues]


@pytest.fixture
def small(sizes: Sizes) -> Sizes:  # noqa: F811
    """Every issue filed is one run's work, so none is split as it is filed."""
    sizes.large = ("Nothing starts with this",)
    return sizes


def _look(jira: Jira, ref: str, conn, goal_repos: list[str]) -> bool:
    return asyncio.run(muxxy_devs.outsider(jira.issues[ref], {"repos": goal_repos}, source=jira))


def test_an_issue_filed_for_a_goal_is_its_owners_and_everyones_whose_issue_the_goal_holds(own, small):  # noqa: F811
    jira = Jira()
    ref = jira.add(SAM, ROOT_USER)
    _look(jira, ref, own, [OWN])
    [filed] = _file(_goal(own, PAT, ref))
    assert muxxy_devs.kept(filed) == (PAT, SAM)
    # The sysadmin's plan written from a dev's issue holds the dev's words.
    other = jira.add(PAT)
    _look(jira, other, own, [OWN])
    [planned] = _file(_goal(own, ROOT_USER, other))
    assert muxxy_devs.kept(planned) == (PAT,)
    [plain] = _file(_goal(own, ROOT_USER))
    assert muxxy_devs.kept(plain) == ()
    [system] = _file(_goal(own, owners.SYSTEM, audience="sysadmin"))
    assert muxxy_devs.kept(system) == ()


def test_the_authors_of_what_muxxy_filed_are_the_ones_it_kept_and_not_muxxy(own, small):  # noqa: F811
    [filed] = _file(_goal(own, SAM))
    issue = Issue(filed, OWN, 1, "Build", "Build.", [], "open", author="muxxy-app[bot]")
    assert asyncio.run(muxxy_devs.authors(issue, None)) == (SAM,)


class Filing(WritingTracker):
    """The tracker a goal files in, which reads the Jira issues the goal holds too."""

    def __init__(self, jira: Jira) -> None:
        super().__init__()
        self.jira = jira
        self.read_refs: list[str] = []

    async def read(self, ref: str) -> Issue:
        self.read_refs.append(ref)
        return self.issues[ref] if ref in self.issues else await self.jira.read(ref)

    async def editors(self, ref: str) -> list[str]:
        return await self.jira.editors(ref)


def _closed(jira: Jira, author: str, *editors: str) -> str:
    """An issue that closed before Muxxy kept anyone's authors, so it has none kept and no pass reads it."""
    ref = jira.add(author, *editors)
    jira.issues[ref] = dataclasses.replace(jira.issues[ref], state="closed")
    assert muxxy_devs.kept(ref) is None
    return ref


def _need(conn, owner: str, filed: str, tracker: Filing, **goal) -> Need:
    """Who must approve the change that came of this issue, as its merge asks."""
    task = change_authors.task_of(conn, _task(conn, owner, filed, **goal))
    assert task is not None
    return asyncio.run(change_authors.standing(task, tracker)).need(False)


@pytest.mark.parametrize("owner, audience", [(owners.SYSTEM, "sysadmin"), (ROOT_USER, None)])
def test_what_muxxy_files_from_a_sysadmins_old_closed_issue_waits_for_nobody(own, small, owner, audience):  # noqa: F811
    jira = Jira()
    tracker = Filing(jira)
    # One the sysadmin wrote and one an outsider did, beside one Muxxy filed for the goal itself.
    old, outside = _closed(jira, ROOT_USER, ROOT_USER), _closed(jira, ANA)
    goal = _goal(own, owner, old, outside, audience=audience)
    [first] = _file(goal, tracker=tracker)
    own.execute(
        "INSERT INTO planner.issue_link (ref, goal_id, repo, state) VALUES (%s, %s, %s, 'closed')", (first, goal, OWN)
    )
    [filed] = _file(goal, tracker=tracker)
    assert muxxy_devs.kept(old) == (), "read as the first was filed, and kept"
    assert tracker.read_refs.count(old) == 1, "what is kept is not read again"
    for ref in (first, filed):
        assert muxxy_devs.UNNAMED not in (muxxy_devs.kept(ref) or (muxxy_devs.UNNAMED,))
        assert _need(own, owner, ref, tracker, audience=audience) == Need()


@pytest.mark.parametrize("owner, audience", [(owners.SYSTEM, "sysadmin"), (ROOT_USER, None)])
def test_what_muxxy_files_from_a_devs_old_closed_issue_is_the_devs(own, small, owner, audience):  # noqa: F811
    jira = Jira()
    tracker = Filing(jira)
    wrote, changed = _closed(jira, PAT), _closed(jira, ROOT_USER, SAM)
    [filed] = _file(_goal(own, owner, wrote, changed, audience=audience), tracker=tracker)
    assert muxxy_devs.kept(filed) == (PAT, SAM)
    assert _need(own, owner, filed, tracker, audience=audience).who == SYSADMIN


@pytest.mark.parametrize("unread", ["the issue", "who changed it"])
def test_an_issue_that_could_not_be_read_is_read_again_and_nobody_is_named_for_good(own, small, monkeypatch, unread):  # noqa: F811
    jira = Jira()
    tracker = Filing(jira)
    old = _closed(jira, ROOT_USER)
    goal = _goal(own, ROOT_USER, old)
    jira.fails = TrackerError("Jira did not answer", status=503)
    if unread == "who changed it":

        async def read(ref: str) -> Issue:
            return jira.issues[ref]

        monkeypatch.setattr(jira, "read", read)
    [filed] = _file(goal, tracker=tracker)
    assert muxxy_devs.kept(filed) == (muxxy_devs.UNNAMED,), "its authors are not known yet"
    assert muxxy_devs.kept(old) is None
    held = _need(own, ROOT_USER, filed, tracker)
    assert held == Need(SYSADMIN, trust.UNKNOWN_AUTHOR), "nothing says a Muxxy dev wrote it"
    assert "A Muxxy dev wrote" not in said.WAITS_WHY[held.why]
    # Someone's words added since do not stand in for the author still to be read.
    muxxy_devs.keep(filed, [SAM])
    assert muxxy_devs.kept(filed) == (SAM, muxxy_devs.UNNAMED)
    own.execute("UPDATE planner.issue_authors SET authors = '{}' WHERE ref = %s", (filed,))
    # The pass over the goal's issues reads it as Muxxy's own, and holds it for nobody.
    look = muxxy_devs.outsider(tracker.issues[filed], {"repos": [OWN]}, source=tracker)
    assert not asyncio.run(look)
    jira.fails = None
    assert _need(own, ROOT_USER, filed, tracker) == Need(), "the merge read it again"
    assert muxxy_devs.kept(filed) == muxxy_devs.kept(old) == ()


def test_the_next_issue_filed_reads_again_what_the_last_could_not(own, small):  # noqa: F811
    jira = Jira()
    tracker = Filing(jira)
    old = _closed(jira, PAT)
    goal = _goal(own, ROOT_USER, old)
    jira.fails = TrackerError("Jira did not answer", status=503)
    [first] = _file(goal, tracker=tracker)
    jira.fails = None
    [second] = _file(goal, tracker=tracker)
    assert muxxy_devs.kept(second) == (PAT,)
    assert _need(own, ROOT_USER, first, tracker) == Need(SYSADMIN, trust.SYSADMIN_GOAL), "the first is the dev's too"


def test_an_issue_that_is_gone_is_someones_muxxy_cannot_name(own, small):  # noqa: F811
    tracker = Filing(Jira())
    [filed] = _file(_goal(own, ROOT_USER, gone := f"jira:VL-{uuid.uuid4().hex[:6]}"), tracker=tracker)
    assert muxxy_devs.kept(filed) == muxxy_devs.kept(gone) == (muxxy_devs.UNNAMED,)
    assert _need(own, ROOT_USER, filed, tracker) == Need(SYSADMIN, trust.UNKNOWN_AUTHOR)


def test_an_issue_filed_with_no_authors_kept_is_worked_out_from_its_goal(own, small):  # noqa: F811
    """As one filed by the version before, while a deploy replaced it."""
    jira = Jira()
    tracker = Filing(jira)
    goal = _goal(own, ROOT_USER, _closed(jira, SAM), _closed(jira, ROOT_USER))
    [first], [second] = _file(goal, tracker=tracker), _file(goal, tracker=tracker)
    for ref in (first, second):
        # Each holds the other, as two issues of one goal do.
        own.execute(
            "INSERT INTO planner.issue_link (ref, goal_id, repo, state) VALUES (%s, %s, %s, 'open')", (ref, goal, OWN)
        )
    own.execute("DELETE FROM planner.issue_authors")
    # Their goal no longer holds the dev's issue, whose words they were written from.
    own.execute("UPDATE planner.issue_link SET dropped = true WHERE goal_id = %s", (goal,))
    assert asyncio.run(muxxy_devs.authors(tracker.issues[first], tracker)) == (SAM,)
    [plain] = _file(_goal(own, owners.SYSTEM, audience="sysadmin"), tracker=tracker)
    own.execute("DELETE FROM planner.issue_authors WHERE ref = %s", (plain,))
    assert asyncio.run(muxxy_devs.authors(tracker.issues[plain], tracker)) == ()


def test_an_issue_in_another_tracker_is_read_there(own, small, monkeypatch):  # noqa: F811
    """A goal's own follow-ups are filed in Muxxy's tracker, and written from its Jira issues."""
    jira = Jira()
    tracker = WritingTracker()
    tracker.scheme = "github"

    class Connected:
        def for_ref(self, ref: str) -> Jira:
            assert ref.startswith("jira:")
            return jira

    monkeypatch.setattr(trackers, "connected", Connected)
    [filed] = _file(_goal(own, ROOT_USER, _closed(jira, ROOT_USER, PAT)), tracker=tracker)
    assert muxxy_devs.kept(filed) == (PAT,)


def test_a_goal_on_any_other_repo_reads_no_issue_for_its_authors(own, small):  # noqa: F811
    jira = Jira()
    tracker = Filing(jira)
    [filed] = _file(_goal(own, PAT, _closed(jira, SAM), repo="acme/shop"), "acme/shop", tracker)
    assert tracker.read_refs == [] and muxxy_devs.kept(filed) is None


def test_a_deployment_that_cannot_name_its_repo_keeps_every_issues_authors(own, small, monkeypatch):  # noqa: F811
    """Any repo may be Muxxy's there, so a dev's words count in each."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: "")
    monkeypatch.setattr(muxxy_devs, "any_dev", lambda: True)
    jira = Jira()
    tracker = Filing(jira)
    [filed] = _file(_goal(own, ROOT_USER, _closed(jira, PAT), repo="acme/shop"), "acme/shop", tracker)
    assert muxxy_devs.kept(filed) == (PAT,)
    assert _need(own, ROOT_USER, filed, tracker, repo="acme/shop").who == SYSADMIN


def test_each_part_of_a_draft_too_large_is_its_goals_authors(own, sizes):  # noqa: F811
    draft = issue_builder.Draft(
        f"test:{uuid.uuid4()}", OWN, "Build the table", COMPLETE, ("mh:test",), goal_id=_goal(own, PAT)
    )
    sizes.large = ("Build it.",)
    written = asyncio.run(issue_builder.write(draft, WritingTracker(), Events()))
    assert len(written.issues) == 2
    assert [muxxy_devs.kept(issue.ref) for issue in written.issues] == [(PAT,), (PAT,)]


def test_a_part_of_an_issue_is_its_authors_whoever_split_it(own, small):  # noqa: F811
    jira = Jira()
    ref = jira.add(SAM)
    _look(jira, ref, own, [OWN])
    # The sysadmin's goal holds another issue too: a part holds its own issue's words alone.
    other = jira.add(PAT)
    _look(jira, other, own, [OWN])
    goal = _goal(own, ROOT_USER, ref, other)
    assert [muxxy_devs.kept(part) for part in _file(goal, split_from=ref)] == [(SAM,)]


def test_a_split_by_hand_says_which_issue_its_parts_are_of(muxxy, monkeypatch, split_by_hand):  # noqa: F811
    client, _, tracker, _ = muxxy
    asked: list[str] = []

    async def keep_filed(ref: str, goal_id: str, split_from: str = "", source: object = None) -> None:
        asked.append(split_from)

    monkeypatch.setattr(muxxy_devs, "keep_filed", keep_filed)
    ref, created = _split(client, _split_goal(client), tracker, split_by_hand)
    assert asked == [ref] * len(created)


def test_who_accepted_the_words_muxxy_wrote_into_an_issue_is_its_author(own):  # noqa: F811
    tracker, jira = WritingTracker(), Jira()
    ref = jira.add(SAM)

    def write(by: str) -> None:
        signed = provenance.Provenance(provenance.ISSUE, goal="g-1", by=by)
        asyncio.run(issue_builder.write_sections(tracker, ref, [("Notes", "Do this too.")], signed))

    tracker.issues[ref] = jira.issues[ref]
    write(ROOT_USER)
    write("planner")
    assert muxxy_devs.kept(ref) is None, "a sysadmin's and Muxxy's own words name nobody"
    write(PAT)
    assert muxxy_devs.kept(ref) == (PAT, muxxy_devs.UNNAMED), "who wrote the issue itself was never read"
    assert asyncio.run(muxxy_devs.authors(jira.issues[ref], jira)) == (PAT, SAM)


def test_each_look_at_an_issue_keeps_who_changed_it_and_a_name_once_kept_stays(own):  # noqa: F811
    jira = Jira()
    ref = jira.add(PAT)
    assert not _look(jira, ref, own, [OWN])
    jira.reword(ref, ANA, "Fix it another way.")
    assert _look(jira, ref, own, [OWN]), "someone who is no Muxxy dev changed it"
    jira.changed[ref] = []
    jira.reword(ref, PAT, "Fix it.")
    _look(jira, ref, own, [OWN])
    assert muxxy_devs.kept(ref) == (ANA, PAT)


def test_the_sysadmin_is_one_the_deployment_names(own, monkeypatch):  # noqa: F811
    """An admin by record whom MH_SYSADMINS leaves out is no sysadmin to the edge, and none here."""
    assert muxxy_devs.people([ROOT_USER, PAT, "planner", "github:x"]) == (PAT,)
    monkeypatch.setenv("MH_SYSADMINS", "someone.else@example.com")
    assert muxxy_devs.people([ROOT_USER, PAT]) == (PAT, ROOT_USER)
    monkeypatch.setenv("MH_SYSADMINS", f"someone.else@example.com, {ROOT_USER.upper()}")
    assert muxxy_devs.people([ROOT_USER, PAT]) == (PAT,)
