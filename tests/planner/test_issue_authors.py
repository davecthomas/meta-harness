"""Whose words an issue holds (muxxy_devs.authors): kept as Muxxy reads one, files one, splits one and writes into one,
so a Muxxy dev whose words steered a change is always known as its author."""

import asyncio
import uuid

import pytest

from meta_harness import owners
from meta_harness.planner import issue_builder, muxxy_devs
from meta_harness.planner.tracker import Issue
from meta_harness.run_service import provenance

from tests import goal_rows

from .test_assignees import _goal as _split_goal
from .test_assignees import _split
from .test_change_authors import ANA, OWN, Jira, own  # noqa: F401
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
    # One filed before Muxxy kept its authors, and missed by the first keeping, is nobody's Muxxy can name.
    own.execute("DELETE FROM planner.issue_authors WHERE ref = %s", (filed,))
    assert asyncio.run(muxxy_devs.authors(issue, None)) == (muxxy_devs.UNNAMED,)


def test_a_goal_that_holds_an_issue_muxxy_never_read_files_for_someone_it_cannot_name(own, small):  # noqa: F811
    [filed] = _file(_goal(own, ROOT_USER, f"jira:VL-{uuid.uuid4().hex[:6]}"))
    assert muxxy_devs.kept(filed) == (muxxy_devs.UNNAMED,)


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
    of_draft = muxxy_devs.of_draft
    monkeypatch.setattr(
        muxxy_devs, "of_draft", lambda goal, split_from="": asked.append(split_from) or of_draft(goal, split_from)
    )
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
    assert muxxy_devs.kept(ref) == (PAT,)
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
