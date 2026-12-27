"""What people decided about a repo, and the rule each decision puts into its root rules file (planner/decisions.py,
docs/specs/repo-decisions.md)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, errors, work
from meta_harness.planner import decisions, lessons, reach, repo_access, repo_rules
from meta_harness.planner.service import create_app
from meta_harness.run_service import guidance

from .test_lessons import Model, Tasks, database, repo  # noqa: F401
from .test_planner import Events, FakeTasks, FakeTracker, _no_title

ANA, BO = "ana@example.com", "bo@example.com"
RULE = "Keep every receipt for a year."
OLD = "Delete a receipt after a week."


def _new(repo: str, rule: str = RULE, **fields: Any) -> decisions.New:  # noqa: F811
    given = {"key": uuid.uuid4().hex, "title": "Receipts stay", "stands": "We keep receipts.", "why": "Audits ask."}
    return decisions.New(**{**given, "repo": repo, "rule": rule, "decided_by": ANA, **fields})


def _standing(repo: str) -> list[tuple[str, str]]:  # noqa: F811
    """Each decided rule of the repo with its status, oldest first."""
    with db.connect() as conn:
        rows = repo_rules.every(conn, repo)
    return [(row["text"], row["status"]) for row in rows if row["origin"] == repo_rules.DECIDED]


def _run(repo: str, task_id: str, text: str, path: str = "AGENTS.md") -> list[dict[str, Any]]:  # noqa: F811
    """A coding run of the task reads the file and is asked for what waits. Returns the decided rules it was given."""
    decisions.note_file(repo, text)
    waiting = lessons.seen(repo, uuid.uuid4().hex, text, task_id, path)
    taken = lessons.take(repo, task_id, [rule["id"] for rule in waiting])
    return [rule for rule in taken if rule["origin"] == repo_rules.DECIDED]


async def _merged(repo: str, task_id: str, text: str, said: list[str]) -> None:  # noqa: F811
    """The task's pull request merged, a run then read the file as `text`, and the model finds the rules in `said`."""
    at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    lessons.seen(repo, uuid.uuid4().hex, text, "", "AGENTS.md")
    with db.connect() as conn:
        ids = [row["id"] for row in repo_rules.every(conn, repo) if row["text"] in said]

    async def model(asking: work.Work, system: str, prompt: Any, schema: dict) -> dict:
        # The pass checks every repo in the database, and only this test's file has this line.
        return {"said": ids if text in prompt.text else []}

    await lessons.check_kept(Tasks({task_id: {"status": "closed", "updated_at": at}}), model)


@pytest.mark.parametrize(
    ("file", "words", "says"),
    [
        ("# Rules\n\n- Keep every receipt for a year.\n", RULE, True),
        ("1. Keep every receipt\n   for a year.", RULE, True),
        ("Print once. Keep every receipt for a year. Then stop.", RULE, True),
        ("- Keep every receipt for a year.", "- Keep every receipt for a year.", True),
        ("- Never keep every receipt for a year.", RULE, False),
        ("- Do not: Keep every receipt for a year.", RULE, False),
        ("- Keep every receipt for a yearly audit.", "Keep every receipt for a year", False),
        ("- Keep every receipt for a year and a day.", "Keep every receipt for a year", False),
        ("- Keep every receipt for a year\n  and a day.", "Keep every receipt for a year", False),
        ("Never, for any reason,\nKeep every receipt for a year.", RULE, False),
        ("- Keep every receipt for a year\n- Print once.", "Keep every receipt for a year", True),
        ("- Keep every receipt for a year.", "Keep every receipt for a year", True),
        ("## Data\nKeep every receipt for a year.", RULE, True),
        ("- **Keep every receipt for a year.** Audits ask.", RULE, True),
        ("| Rule | Why |\n| Keep receipts | Audits |\n| Print once | Cost |", "| Keep receipts | Audits |", True),
        ("Print once.\n\n## Data\n\nPrint twice.", "## Data", True),
        ("- keep every receipt for a year.", RULE, False),
        ("", RULE, False),
        ("# Rules", "  ", False),
    ],
)
def test_the_file_says_a_rule_only_word_for_word_as_a_line_or_a_sentence_of_its_own(file, words, says):
    assert repo_rules.says(file, words) is says


def test_a_rule_is_settled_once_the_file_says_it_and_none_of_the_lines_it_replaces():
    assert repo_rules.settled(f"- {RULE}", RULE, [OLD])
    assert not repo_rules.settled(f"- {RULE}\n- {OLD}", RULE, [OLD])
    assert not repo_rules.settled("# Rules", RULE)


@pytest.mark.db
def test_a_saved_decision_waits_at_once_and_a_coding_run_is_asked_for_it_word_for_word_under_its_heading(repo):  # noqa: F811
    made = decisions.save(_new(repo, heading="## Data"))

    assert _standing(repo) == [(RULE, "rule")], "no evidence is needed: a person decided it"
    [taken] = _run(repo, "t-1", "# Rules\n\n## Data\n")
    assert (taken["decision"], taken["title"], taken["heading"], taken["lines"]) == (
        made,
        "Receipts stay",
        "## Data",
        [],
    )
    asked = guidance.write_ask(False, [guidance.Rule.read(taken)])
    assert f"- {RULE}\n  Decision: Receipts stay\n  Heading: ## Data" in asked
    assert "word for word" in asked
    assert _standing(repo) == [(RULE, "proposed")]


@pytest.mark.db
def test_a_rule_the_file_already_says_is_in_the_file_and_no_run_is_asked(repo):  # noqa: F811
    text = f"# Rules\n\n- {RULE}\n- Receipts outlive the order.\n"
    lessons.seen(repo, "b1", text, "", "AGENTS.md")

    decisions.save(_new(repo))
    decisions.save(_new(repo, "Receipts live longer than orders.", said_by="Receipts outlive the order."))
    decisions.save(_new(repo, "Receipts are blue.", said_by="A line the file does not have."))

    assert [status for _, status in _standing(repo)] == ["kept", "kept", "rule"], "the file is checked, not the claim"
    assert [rule["text"] for rule in _run(repo, "t-1", text)] == ["Receipts are blue."]


@pytest.mark.db
def test_a_decided_rule_a_person_writes_into_the_file_is_in_the_file_once_a_run_reads_it(repo):  # noqa: F811
    decisions.save(_new(repo))
    assert [rule["text"] for rule in decisions.in_force(repo)] == [RULE]
    assert _run(repo, "t-1", f"- {RULE}") == []
    assert (_standing(repo), decisions.in_force(repo)) == ([(RULE, "kept")], [])


@pytest.mark.db
async def test_a_decided_rule_two_merged_pull_requests_lack_still_waits(repo):  # noqa: F811
    decisions.save(_new(repo))
    for n, task_id in enumerate(("t-1", "t-2", "t-3"), 1):
        text = f"# The rules of {repo}, read {n}"
        assert [rule["text"] for rule in _run(repo, task_id, text)] == [RULE], "each next coding run is asked again"
        await _merged(repo, task_id, text, said=[])
        assert _standing(repo) == [(RULE, "rule")]
        assert [rule["text"] for rule in decisions.in_force(repo)] == [RULE], "and every run is still given it"


@pytest.mark.db
async def test_no_model_takes_back_a_rule_the_file_says_word_for_word(repo):  # noqa: F811
    decisions.save(_new(repo))
    _run(repo, "t-1", "# Rules")
    text = f"# The rules of {repo}\n\n- {RULE}"
    await _merged(repo, "t-1", text, said=[])
    assert _standing(repo) == [(RULE, "kept")]
    await _merged(repo, "t-1", f"{text}\n- Print once.", said=[])
    assert _standing(repo) == [(RULE, "kept")], "a later change to the file is judged the same way"
    await _merged(repo, "t-1", f"# The rules of {repo}, shorter", said=[])
    assert _standing(repo) == [(RULE, "removed")], "a person took it out"


@pytest.mark.db
async def test_a_decision_that_replaces_a_line_of_the_file_waits_until_the_line_is_gone(repo):  # noqa: F811
    text = f"# The rules of {repo}\n\n- {OLD}"
    lessons.seen(repo, "b1", text, "", "AGENTS.md")
    decisions.save(_new(repo, lines=[OLD]))

    [taken] = _run(repo, "t-1", text)
    assert taken["lines"] == [OLD]
    assert f"  Takes the place of this line: {OLD}" in guidance.write_ask(False, [guidance.Rule.read(taken)])

    await _merged(repo, "t-1", f"{text}\n- {RULE}", said=[RULE])
    assert _standing(repo) == [(RULE, "rule")], "the file says both, so the run did half of what it was asked"
    _run(repo, "t-2", f"{text}\n- {RULE}")
    await _merged(repo, "t-2", f"# The rules of {repo}\n\n- {RULE}", said=[RULE])
    assert _standing(repo) == [(RULE, "kept")]


@pytest.mark.db
def test_a_line_the_file_does_not_have_is_refused_and_nothing_is_kept(repo):  # noqa: F811
    lessons.seen(repo, "b1", "# Rules", "", "CLAUDE.md")
    with pytest.raises(errors.NotNow, match="CLAUDE.md no longer has a line you chose to replace"):
        decisions.save(_new(repo, lines=[OLD]))
    assert _standing(repo) == []


@pytest.mark.db
@pytest.mark.parametrize(("where", "lines"), [("waiting", []), ("pull_request", [OLD]), ("in_file", [OLD])])
def test_a_replaced_decisions_rule_reaches_no_run_and_the_new_rule_takes_its_line_out(repo, where, lines):  # noqa: F811
    text = f"- {OLD}" if where == "in_file" else "# Rules"
    old = decisions.save(_new(repo, OLD, title="Receipts go"))
    if where != "waiting":
        _run(repo, "t-1", text)
    [before] = decisions.listed(None, ANA)[-1:] and [r for r in decisions.listed(None, ANA) if r["repo"] == repo]
    assert before["decisions"][0]["place"] == where

    new = decisions.save(_new(repo, replaces=[old]))

    assert _standing(repo) == [(OLD, "removed"), (RULE, "rule")]
    [given] = decisions.in_force(repo)
    assert (given["text"], given["decision"], given["lines"]) == (RULE, new, lines)
    assert [rule["text"] for rule in _run(repo, "t-2", text)] == [RULE], "no run is asked for the old rule"


@pytest.mark.db
def test_a_new_decision_is_weighed_against_the_file_a_run_last_read_and_the_decisions_that_stand(repo):  # noqa: F811
    assert decisions.standing(repo) == decisions.Standing("AGENTS.md", None, []), "no run has read it"
    lessons.seen(repo, uuid.uuid4().hex, "# Rules", "", "CLAUDE.md")
    old = decisions.save(_new(repo, OLD, title="Receipts go"))
    new = decisions.save(_new(repo, replaces=[old]))
    found = decisions.standing(repo.upper())
    assert (found.file, found.text, [one["id"] for one in found.decisions]) == ("CLAUDE.md", "# Rules", [new])


@pytest.mark.db
def test_a_decision_is_replaced_once(repo):  # noqa: F811
    old = decisions.save(_new(repo, OLD))
    decisions.save(_new(repo, replaces=[old]))
    with pytest.raises(errors.NotNow, match="already took the place"):
        decisions.save(_new(repo, "Keep receipts for two years.", replaces=[old]))
    assert _standing(repo) == [(OLD, "removed"), (RULE, "rule")]


@pytest.mark.db
def test_a_rule_two_decisions_share_goes_on_while_one_of_them_stands(repo):  # noqa: F811
    first = decisions.save(_new(repo))
    decisions.save(_new(repo, title="Audits need receipts"))
    decisions.save(_new(repo, "Keep refunds too.", replaces=[first]))
    assert _standing(repo) == [(RULE, "rule"), ("Keep refunds too.", "rule")]


@pytest.mark.db
@pytest.mark.parametrize("status", ["candidate", "removed"])
def test_a_decision_whose_words_muxxy_had_already_becomes_a_decided_rule_that_waits(repo, status):  # noqa: F811
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.repo_rule (repo, text, status, misses) VALUES (%s, %s, %s, 2)", (repo, RULE, status)
        )
    decisions.save(_new(repo))
    assert _standing(repo) == [(RULE, "rule")]
    assert [rule["text"] for rule in _run(repo, "t-1", "# Rules")] == [RULE]


# The routes, as Agent Chat's service and the console call them.


def _service(who: str) -> dict[str, str]:
    """Agent Chat's service, acting for a person."""
    return {"Authorization": "Bearer svc", "X-MH-Actor": who}


def _browser(who: str, role: str = "user") -> dict[str, str]:
    """A signed-in person, through the edge."""
    return {**_service(who), "X-MH-Role": role}


@pytest.fixture
def served(repo: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Events, FakeTasks]]:  # noqa: F811
    """The planner, where Ana may start a goal in the repo and read it, and Bo may do neither."""

    async def goal_repos(names: list[str], who: str, *args: Any, **kwargs: Any) -> list[str]:
        if who != ANA:
            raise errors.YoursToFix("You cannot push to it.")
        return names

    async def readable(who: str) -> set[str] | None:
        return {repo.lower()} if who == ANA else set()

    monkeypatch.setattr(repo_access, "goal_repos", goal_repos)
    monkeypatch.setattr(reach, "readable", readable)
    events, tasks = Events(), FakeTasks()
    app = create_app(
        events, cast(Any, FakeTracker()), cast(Any, tasks), operator_keys={"op": "dave"},
        service_keys={"svc": "chatroom"}, sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events, tasks


def _body(repo: str, **fields: Any) -> dict[str, Any]:  # noqa: F811
    given = {"key": f"draft of {repo}", "title": "Receipts stay", "stands": "We keep receipts.", "why": "Audits ask."}
    return {**given, "repo": repo, "rule": RULE, "post": "post-1", **fields}


def _changes(events: Events, repo: str) -> int:  # noqa: F811
    return events.events.count((decisions.CHANGED, {"repo": repo}))


@pytest.mark.db
def test_the_same_save_sent_twice_makes_one_decision(repo, served):  # noqa: F811
    client, events, _ = served
    first = client.post("/v1/repo-decisions", json=_body(repo), headers=_service(ANA))
    again = client.post("/v1/repo-decisions", json=_body(repo), headers=_service(ANA))
    assert first.status_code == 200, first.text
    assert again.json() == first.json()
    [shown] = client.get("/v1/repo-decisions", headers=_browser(ANA)).json()["repos"]
    assert [d["id"] for d in shown["decisions"]] == [first.json()["id"]]
    assert _changes(events, repo) >= 1, "the pages that show decisions read them again"


@pytest.mark.db
@pytest.mark.parametrize(
    "headers",
    [_browser(ANA), _browser(ANA, "admin"), {"Authorization": "Bearer op"}, {"Authorization": "Bearer svc"}],
)
def test_only_agent_chat_saves_a_decision_and_only_for_a_person(repo, served, headers):  # noqa: F811
    client, _, _ = served
    refused = client.post("/v1/repo-decisions", json=_body(repo), headers=headers)
    assert refused.status_code == 403, refused.text
    assert _standing(repo) == [], "nobody sends their own words for the file"


@pytest.mark.db
def test_a_person_who_may_not_start_a_goal_in_the_repo_adds_no_decision_and_one_who_cannot_reach_it_reads_none(
    repo,  # noqa: F811
    served,
):
    client, _, _ = served
    refused = client.post("/v1/repo-decisions", json=_body(repo), headers=_service(BO))
    assert refused.status_code == 422, refused.text
    assert _standing(repo) == []
    assert client.post("/v1/repo-decisions", json=_body(repo), headers=_service(ANA)).status_code == 200
    assert client.get("/v1/repo-decisions", headers=_browser(BO)).json() == {"repos": []}


@pytest.mark.db
def test_the_read_shows_where_each_rule_is_and_the_replaced_ones_when_asked(repo, served):  # noqa: F811
    client, events, tasks = served
    save = lambda **fields: client.post(  # noqa: E731
        "/v1/repo-decisions", json=_body(repo, **fields), headers=_service(ANA)
    ).json()["id"]
    old = save(key=f"first of {repo}", rule=OLD, title="Receipts go")
    new = save(replaces=[old])
    headers = {"Authorization": "Bearer svc"}
    before = _changes(events, repo)
    waiting = client.post(
        "/v1/repo-guidance/seen", json={"repo": repo, "blob": "b", "text": "# Rules", "path": "CLAUDE.md"},
        headers=headers,
    ).json()["rules"]  # fmt: skip
    decided = client.get("/v1/repo-guidance/decided", params={"repo": repo}, headers=headers).json()["rules"]
    assert [rule["text"] for rule in decided] == [RULE]

    def shown(**params: Any) -> dict[str, Any]:
        [found] = client.get("/v1/repo-decisions", params=params, headers=_browser(ANA)).json()["repos"]
        return found

    assert (shown()["file"], [d["place"] for d in shown()["decisions"]]) == ("CLAUDE.md", ["waiting"])
    tasks.tasks["t-1"] = {"id": "t-1", "status": "running", "pr_url": "https://github.com/o/r/pull/7"}
    client.post(
        "/v1/repo-guidance/take", json={"repo": repo, "task_id": "t-1", "ids": [r["id"] for r in waiting]},
        headers=headers,
    )  # fmt: skip
    assert _changes(events, repo) == before + 1, "a rule that moved into a pull request is news to an open page"
    [one] = shown()["decisions"]
    assert (one["place"], one["pr_url"]) == ("pull_request", "https://github.com/o/r/pull/7")
    assert (one["id"], one["rule"], one["decided_by"], one["post"]) == (new, RULE, ANA, "post-1")
    assert one["replaces"] == [{"id": old, "title": "Receipts go"}]
    [_, replaced] = shown(replaced=True)["decisions"]
    assert (replaced["place"], replaced["replaced_by"]) == ("replaced", {"id": new, "title": "Receipts stay"})


@pytest.mark.db
def test_a_decisions_post_is_given_only_to_the_person_who_made_it(repo):  # noqa: F811
    decisions.save(_new(repo, post="post-1"))
    posts = {
        who: [d["post"] for found in decisions.listed({repo.lower()}, who) for d in found["decisions"]]
        for who in (ANA, BO)
    }
    assert posts == {ANA: ["post-1"], BO: [""]}, "the room it was made in is private"
