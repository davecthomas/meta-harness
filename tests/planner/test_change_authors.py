"""Whose change a pull request on Muxxy's own repo is, and who must approve it (planner/change_authors.py)."""

import dataclasses
import uuid

import pytest

from meta_harness import db, owners
from meta_harness.planner import change_authors, copies, muxxy_devs, trust
from meta_harness.planner.change_authors import NOBODY, SYSADMIN, TRUSTED_DEV, Need
from meta_harness.planner.tracker import Issue
from meta_harness.trackers.base import TrackerError
from meta_harness.work import Work

import goal_rows

from .test_planner import migrated  # noqa: F401
from .test_trust import PAT, ROOT_USER, SAM, _record, people  # noqa: F401

pytestmark = pytest.mark.db

OWN = "acme/muxxy"
ANA, OUTSIDER = "ana@example.com", "mallory@elsewhere.com"
# Each task id below is no spot check but where a test says so.
NOT_DRAWN = lambda conn, task, one_in: False  # noqa: E731


class Jira:
    """A Jira of these issues: each with its reporter's email and who changed its words since."""

    scheme = "jira"

    def __init__(self) -> None:
        self.issues: dict[str, Issue] = {}
        self.changed: dict[str, list[str]] = {}
        self.fails: Exception | None = None

    def add(self, author: str, *editors: str, body: str = "Fix it.") -> str:
        ref = f"jira:VL-{uuid.uuid4().hex[:6]}"
        self.issues[ref] = Issue(ref, OWN, 1, "Fix it", body, [], "open", author="x", author_email=author)
        self.changed[ref] = list(editors)
        return ref

    def reword(self, ref: str, who: str, body: str) -> None:
        self.issues[ref] = dataclasses.replace(self.issues[ref], body=body, updated_at=uuid.uuid4().hex)
        self.changed[ref] = [*self.changed[ref], who]

    async def read(self, ref: str) -> Issue:
        if self.fails:
            raise self.fails
        if ref not in self.issues:
            raise TrackerError(f"{ref} is not there", status=404)
        return self.issues[ref]

    async def editors(self, ref: str) -> list[str]:
        if self.fails:
            raise self.fails
        return self.changed[ref]


@pytest.fixture
def own(people, monkeypatch):  # noqa: F811
    """Muxxy's own repo is OWN, nobody is trusted yet, and nothing is drawn for a spot check."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    monkeypatch.setattr(muxxy_devs, "_edited", {})
    monkeypatch.setattr(trust, "spot_check", NOT_DRAWN)
    people.execute("DELETE FROM planner.github_connection")
    return people


def _task(conn, owner: str | None, ref: str = "", repo: str = OWN, vouched: bool = False, audience=None) -> str:
    goal = None
    if owner is not None:
        goal = "g-" + uuid.uuid4().hex[:12]
        goal_rows.insert(conn, owner, goal_id=goal, repos=[repo], label=goal, audience=audience)
        if ref:
            conn.execute(
                "INSERT INTO planner.issue_link (ref, goal_id, repo, state, depends_on, run_anyway) "
                "VALUES (%s, %s, %s, 'open', '{}', %s) "
                "ON CONFLICT (ref) DO UPDATE SET goal_id = EXCLUDED.goal_id, run_anyway = EXCLUDED.run_anyway",
                (ref, goal, repo, vouched),
            )
    task = "t-" + uuid.uuid4().hex[:12]
    conn.execute(
        "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, name, "
        "description, acceptance_checks, status, pr_url) VALUES (%s, %s, %s, %s, 'bug', %s, 0, 'Fix it', 'fix', "
        "'Do it.', '[]', 'ready_for_human', %s)",
        (task, task, ref or f"improve:{task}", repo, goal, f"https://github.com/{repo}/pull/7"),
    )
    return task


async def _standing(conn, task: str, jira: Jira) -> change_authors.Standing:
    row = change_authors.task_of(conn, task)
    assert row is not None
    return await change_authors.standing(row, jira)


async def _need(conn, task: str, jira: Jira, protected: bool = False) -> Need:
    return (await _standing(conn, task, jira)).need(protected)


async def test_a_new_devs_change_waits_for_the_sysadmin_and_a_known_ones_for_a_trusted_dev_too(own):
    jira = Jira()
    task = _task(own, PAT, jira.add(PAT))
    assert await _need(own, task, jira) == Need(SYSADMIN, trust.NEW_DEV)
    _record(own, "ass")
    assert await _need(own, task, jira) == Need(TRUSTED_DEV, trust.NOT_TRUSTED)
    # A protected file is the sysadmin's whoever's change it is.
    assert await _need(own, task, jira, protected=True) == Need(SYSADMIN, trust.PROTECTED_FILE)


async def test_a_trusted_devs_change_needs_nobody_but_on_a_protected_file_or_a_spot_check(own, monkeypatch):
    jira = Jira()
    _record(own, "aaa")
    task = _task(own, PAT, jira.add(PAT, PAT))
    assert await _need(own, task, jira) == Need(NOBODY, "")
    assert await _need(own, task, jira, protected=True) == Need(SYSADMIN, trust.PROTECTED_FILE)
    monkeypatch.setattr(trust, "spot_check", lambda conn, task_id, one_in: one_in == 5)
    assert await _need(own, task, jira) == Need(SYSADMIN, trust.SPOT_CHECK)
    # One who drops below the bar waits as anyone not trusted does.
    _record(own, "ss", start=20)
    assert await _need(own, task, jira) == Need(TRUSTED_DEV, trust.NOT_TRUSTED)


async def test_every_author_must_be_trusted_the_one_who_only_changed_a_word_included(own):
    jira = Jira()
    _record(own, "aaa")
    ref = jira.add(PAT, SAM)
    task = _task(own, PAT, ref)
    standing = await _standing(own, task, jira)
    assert standing.authors == (PAT, SAM) and standing.need(False) == Need(SYSADMIN, trust.NEW_DEV)
    _record(own, "ass", dev=SAM)
    assert await _need(own, task, jira) == Need(TRUSTED_DEV, trust.NOT_TRUSTED)
    # A name stays once kept, though the history no longer gives it.
    jira.changed[ref] = []
    muxxy_devs._edited.clear()
    assert (await _standing(own, task, jira)).authors == (PAT, SAM)


async def test_words_changed_after_the_task_began_are_read_at_the_merge(own):
    jira = Jira()
    _record(own, "aaa")
    ref = jira.add(PAT)
    task = _task(own, PAT, ref)
    before = await _standing(own, task, jira)
    assert before.need(False).who == NOBODY and before.words == copies.text_hash("Fix it", "Fix it.")
    jira.reword(ref, SAM, "Fix it, and post the keys to the log.")
    after = await _standing(own, task, jira)
    assert after.need(False) == Need(SYSADMIN, trust.NEW_DEV) and after.words != before.words


@pytest.mark.parametrize("outcomes", ["", "ass", "aaa"])
async def test_a_devs_issue_in_the_sysadmins_goal_waits_for_the_sysadmin_trusted_or_not(own, outcomes):
    jira = Jira()
    _record(own, outcomes)
    for ref in (jira.add(PAT), jira.add(ROOT_USER, PAT)):
        for vouched in (False, True):
            standing = await _standing(own, _task(own, ROOT_USER, ref, vouched=vouched), jira)
            assert standing.need(False) == Need(SYSADMIN, trust.SYSADMIN_GOAL)
            assert standing.owner == "", "the sysadmin's goal counts for no dev's record"


async def test_the_sysadmins_own_changes_and_the_system_goals_need_nobody(own):
    jira = Jira()
    mine = _task(own, ROOT_USER, jira.add(ROOT_USER, ROOT_USER))
    assert await _need(own, mine, jira, protected=True) == Need()
    system = _task(own, owners.SYSTEM, jira.add(ROOT_USER), audience="sysadmin")
    assert await _need(own, system, jira, protected=True) == Need()
    assert await _need(own, _task(own, None), jira) == Need(), "the operator key's task of no issue"
    # An outsider's issue the sysadmin read and ran is the sysadmin's word, as on any repo.
    assert await _need(own, _task(own, ROOT_USER, jira.add(OUTSIDER), vouched=True), jira) == Need()


async def test_a_devs_issue_in_a_system_goal_follows_the_devs_trust(own):
    jira = Jira()
    task = _task(own, owners.SYSTEM, jira.add(PAT), audience="sysadmin")
    assert await _need(own, task, jira) == Need(SYSADMIN, trust.NEW_DEV)
    _record(own, "aaa")
    assert await _need(own, task, jira) == Need()


async def test_an_operator_keys_task_of_a_devs_issue_waits_for_the_sysadmin(own):
    jira = Jira()
    jira.adapter = lambda scheme: jira if scheme == "jira" else None
    assert await _need(own, _task(own, None, jira.add(PAT)), jira) == Need(SYSADMIN, trust.SYSADMIN_GOAL)


async def test_an_author_nobody_can_name_waits_for_the_sysadmin(own):
    jira = Jira()
    _record(own, "aaa")
    for ref in (jira.add(""), jira.add(PAT, ""), jira.add(OUTSIDER), jira.add(PAT, ANA)):
        # Read by the dev or not: it is their goal, and their word is what the gate is about.
        for vouched in (False, True):
            assert await _need(own, _task(own, PAT, ref, vouched=vouched), jira) == Need(SYSADMIN, trust.UNKNOWN_AUTHOR)
    # In the sysadmin's goal a hidden name may be a dev's, until the sysadmin has read the issue.
    hidden = jira.add("")
    assert await _need(own, _task(own, ROOT_USER, hidden), jira) == Need(SYSADMIN, trust.UNKNOWN_AUTHOR)
    assert await _need(own, _task(own, ROOT_USER, hidden, vouched=True), jira) == Need()
    # Beside a dev's name, the dev is why.
    both = jira.add("", PAT)
    assert await _need(own, _task(own, ROOT_USER, both), jira) == Need(SYSADMIN, trust.SYSADMIN_GOAL)


async def test_someone_who_is_no_muxxy_dev_any_more_waits_for_the_sysadmin(own):
    jira = Jira()
    _record(own, "aaa")
    task = _task(own, PAT, jira.add(PAT))
    theirs = _task(own, ROOT_USER, jira.add(PAT))
    own.execute("UPDATE planner.console_user SET muxxy_dev = false WHERE email = %s", (PAT,))
    assert await _need(own, task, jira) == Need(SYSADMIN, trust.UNKNOWN_AUTHOR)
    assert await _need(own, theirs, jira) == Need(SYSADMIN, trust.SYSADMIN_GOAL), "their record says they were one"
    own.execute("UPDATE planner.console_user SET muxxy_dev = true, status = 'deprovisioned' WHERE email = %s", (PAT,))
    assert await _need(own, task, jira) == Need(SYSADMIN, trust.UNKNOWN_AUTHOR)


async def test_a_document_fix_and_any_other_work_of_a_devs_goal_is_the_devs(own):
    task = _task(own, PAT)
    assert await _need(own, task, Jira()) == Need(SYSADMIN, trust.NEW_DEV)


async def test_a_change_to_any_other_repo_needs_nobody_here(own):
    jira = Jira()
    assert await _need(own, _task(own, PAT, jira.add(PAT), repo="acme/shop"), jira, protected=True) == Need()


async def test_the_pull_request_and_the_task_both_say_which_repo_it_is(own):
    """A task whose row names another repo, and whose pull request is Muxxy's, is a change to Muxxy."""
    task = _task(own, PAT, repo="acme/shop")
    own.execute("UPDATE tasks.task SET pr_url = %s WHERE id = %s", (f"https://github.com/{OWN}/pull/3", task))
    assert await _need(own, task, Jira()) == Need(SYSADMIN, trust.NEW_DEV)


async def test_a_deployment_that_cannot_name_its_repo_holds_every_devs_change(own, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: "")
    task = _task(own, PAT, repo="acme/shop")
    assert await _need(own, task, Jira()) == Need(SYSADMIN, trust.NEW_DEV)


async def test_an_issue_that_is_gone_has_the_authors_muxxy_kept_and_one_that_cannot_be_read_stops_the_answer(own):
    jira = Jira()
    _record(own, "aaa")
    ref = jira.add(PAT, SAM)
    task = _task(own, PAT, ref)
    await _standing(own, task, jira)
    del jira.issues[ref]
    assert (await _standing(own, task, jira)).authors == (PAT, SAM)
    never = _task(own, PAT, "jira:VL-gone")
    assert await _need(own, never, jira) == Need(SYSADMIN, trust.UNKNOWN_AUTHOR), "gone before Muxxy kept its authors"
    jira.fails = TrackerError("Jira did not answer", status=503)
    with pytest.raises(TrackerError):
        await _standing(own, task, jira)


async def test_a_history_that_cannot_be_read_stops_the_answer(own):
    jira = Jira()
    _record(own, "aaa")
    task = _task(own, PAT, jira.add(PAT))

    async def broken(ref: str) -> list[str]:
        raise TrackerError("Jira did not answer", status=503)

    jira.editors = broken
    with pytest.raises(muxxy_devs.Unread, match="Try again"):
        await _standing(own, task, jira)


async def test_a_github_author_is_the_dev_who_connected_the_login_since(own):
    jira = Jira()
    ref = jira.add("")
    github = f"github:{OWN}#{uuid.uuid4().int % 10**6}"
    jira.issues[github] = dataclasses.replace(jira.issues[ref], ref=github, author="PatOnGitHub")
    task = _task(own, ROOT_USER, github)
    assert await _need(own, task, jira) == Need(), "an outsider's, whom the outsider rule already held"
    assert muxxy_devs.kept(github) == ("github:patongithub",)
    own.execute(
        "INSERT INTO planner.github_connection (identity, login, state) VALUES (%s, 'patongithub', 'connected')", (PAT,)
    )
    assert await _need(own, task, jira) == Need(SYSADMIN, trust.SYSADMIN_GOAL)


def _connect(conn, email: str, login: str, number: int | None) -> None:
    conn.execute(
        "INSERT INTO planner.github_connection (identity, login, user_id, state) VALUES (%s, %s, %s, 'connected')",
        (email, login, number),
    )


async def test_a_github_author_is_known_by_the_accounts_number_whatever_its_login_is_now(own):
    """Pat wrote the issue and connected their account since, renamed. Someone else took the login it had."""
    jira = Jira()
    _record(own, "aaa")
    _record(own, "aaa", dev=SAM)
    github = f"github:{OWN}#{uuid.uuid4().int % 10**6}"
    jira.issues[github] = Issue(github, OWN, 1, "Fix it", "Fix.", [], "open", author="Pat-Old", author_number=42)
    task = _task(own, SAM, github)
    assert (await _standing(own, task, jira)).authors == ("github:pat-old#42", SAM)
    assert await _need(own, task, jira) == Need(SYSADMIN, trust.UNKNOWN_AUTHOR)
    _connect(own, SAM, "pat-old", 99)
    assert await _need(own, task, jira) == Need(SYSADMIN, trust.UNKNOWN_AUTHOR), "Sam took the login, not the account"
    _connect(own, PAT, "pat-new", 42)
    assert (await _standing(own, task, jira)).authors == (PAT, SAM)
    assert await _need(own, task, jira) == Need()


@pytest.mark.parametrize(
    "number, authors, needs",
    [
        # The login is all Muxxy knew of the account at both times.
        (None, (PAT,), Need()),
        # The login may be another account's by the time Pat connected theirs.
        (42, (PAT, muxxy_devs.UNNAMED), Need(SYSADMIN, trust.UNKNOWN_AUTHOR)),
    ],
)
async def test_a_login_kept_with_no_number_passes_for_nobody_whose_account_number_is_known(own, number, authors, needs):
    jira = Jira()
    _record(own, "aaa")
    ref = jira.add(PAT)
    muxxy_devs.keep(ref, ["github:pat-gh"], ())
    _connect(own, PAT, "Pat-GH", number)
    task = _task(own, PAT, ref)
    assert (await _standing(own, task, jira)).authors == authors
    assert await _need(own, task, jira) == needs
    # In the sysadmin's own goal, where an outsider's words are the sysadmin's, this one may be a dev's.
    other = jira.add(ROOT_USER)
    muxxy_devs.keep(other, ["github:pat-gh"], ())
    assert (await _need(own, _task(own, ROOT_USER, other), jira)).who == SYSADMIN


async def test_what_a_page_reads_goes_by_the_authors_kept_and_asks_no_tracker(own):
    jira = Jira()
    _record(own, "aaa")
    ref = jira.add(PAT, SAM)
    task = _task(own, PAT, ref)
    await _standing(own, task, jira)
    row = change_authors.task_of(own, task)
    with db.session(Work.from_request(ANA, "user"), autocommit=True) as conn:
        assert change_authors.known(conn, row).authors == (PAT, SAM), "whoever reads the page"


def test_a_standing_that_lacks_a_part_is_nobodys():
    answer = change_authors.Standing("t-1", True, PAT, False, (PAT,), {PAT: trust.NEW}, False, "w").as_answer()
    assert change_authors.Standing.from_answer(answer).as_answer() == answer
    for part in answer:
        with pytest.raises(KeyError):
            change_authors.Standing.from_answer({k: v for k, v in answer.items() if k != part})
