"""Finding issues to pick by key or text (planner/issue_finder.py)."""

import asyncio
import uuid

import pytest

from meta_harness.planner import issue_finder
from meta_harness.planner.issue_finder import ref_of
from meta_harness.trackers import Issue, TrackerError
from meta_harness.trackers.base import Listed, Listing

from .test_goal_tracker import REPO, _goal, world  # noqa: F401
from .test_planner import OPERATOR, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

VL = {"repos": REPO, "tracker": "jira", "settings": '{"project": "VL"}'}


def _get(client, what, **params):
    return client.get(f"/v1/trackers/issues/{what}", params=params, headers=OPERATOR)


def _number() -> int:
    return uuid.uuid4().int % 10**8 + 1


@pytest.mark.parametrize(
    "typed, scheme, ref",
    [
        ("VL-12", "jira", "jira:VL-12"),
        ("vl-12", "jira", "jira:VL-12"),
        ("jira:VL-12", "jira", "jira:VL-12"),
        ("12", "jira", "jira:VL-12"),
        ("#12", "github", "github:o/a#12"),
        ("12", "github", "github:o/a#12"),
        ("o/b#12", "github", "github:o/b#12"),
    ],
)
def test_a_typed_key_names_one_issue(typed, scheme, ref):
    assert ref_of(typed, scheme, ["o/a"], "VL") == ref


@pytest.mark.parametrize("typed, scheme, repos, project", [
    ("timer", "jira", ["o/a"], "VL"),
    ("12", "jira", ["o/a"], ""),
    ("12", "github", ["o/a", "o/b"], ""),
    ("VL-12", "github", ["o/a"], ""),
])  # fmt: skip
def test_a_key_that_could_be_no_one_issue_is_refused_with_what_to_type(typed, scheme, repos, project):
    with pytest.raises(ValueError, match="Type "):
        ref_of(typed, scheme, repos, project)


SITE = "https://example.atlassian.net/browse/"


@pytest.mark.parametrize(
    "typed, scheme, ref",
    [
        ("https://example.atlassian.net/browse/VL-12", "jira", "jira:VL-12"),
        ("https://example.atlassian.net/browse/vl-12/", "jira", "jira:VL-12"),
        ("https://example.atlassian.net/browse/VL-12?focusedId=3", "jira", "jira:VL-12"),
        ("https://example.atlassian.net/jira/software/projects/VL/boards/1?selectedIssue=VL-12", "jira", "jira:VL-12"),
        ("https://github.com/o/b/issues/12", "github", "github:o/b#12"),
        ("https://github.com/o/b/issues/12/", "github", "github:o/b#12"),
        ("https://github.com/o/b/issues/12?x=1#issuecomment-5", "github", "github:o/b#12"),
    ],
)
def test_an_issue_link_names_the_issue_its_key_does(typed, scheme, ref):
    assert ref_of(typed, scheme, ["o/a"], "VL", SITE) == ref


@pytest.mark.parametrize(
    "typed, scheme, why",
    [
        (
            "https://other.atlassian.net/browse/VL-12",
            "jira",
            "VL-12 is on other.atlassian.net, not this goal's Jira site",
        ),
        ("https://github.com/o/b/pull/12", "github", "o/b#12 is a pull request, not an issue"),
        ("https://github.com/o/b/issues/12", "jira", "o/b#12 is a GitHub issue"),
    ],
)
def test_a_link_that_is_not_this_goals_issue_is_refused_with_why(typed, scheme, why):
    with pytest.raises(ValueError, match=why):
        ref_of(typed, scheme, ["o/a"], "VL", SITE)


def test_a_link_names_its_issue_by_key_in_what_find_returns(world, monkeypatch):  # noqa: F811
    client, github, jira, _, _ = world
    n = _number()
    closed = jira.add_key(f"VL-{n}", [])
    jira.issues[closed].state = "closed"

    async def one(ref) -> Issue:
        return jira.issues[ref]

    monkeypatch.setattr(jira, "read", one)
    monkeypatch.setattr(jira, "repo_of", lambda ref: REPO, raising=False)
    monkeypatch.setattr(jira, "issue_url_prefix", lambda: SITE, raising=False)
    keys = f"{SITE}VL-{n} https://other.atlassian.net/browse/VL-{n + 1}"

    found = _get(client, "find", keys=keys, **VL).json()["found"]

    assert [row["key"] for row in found] == [f"VL-{n}", f"VL-{n + 1}"]
    assert found[0]["why"] == f"VL-{n} is closed"
    assert found[1]["why"] == f"VL-{n + 1} is on other.atlassian.net, not this goal's Jira site"

    [row] = _get(client, "find", keys="https://github.com/o/b/pull/3", repos=REPO, tracker="github").json()["found"]
    assert row["key"] == "o/b#3" and row["why"] == "o/b#3 is a pull request, not an issue"
    [row] = _get(client, "find", keys="https://github.com/o/secret/issues/3", repos=REPO, tracker="github").json()[
        "found"
    ]
    assert (
        row["key"] == "o/secret#3" and row["why"] == "o/secret#3 is in o/secret, which is not one of the goal's repos"
    )


def test_the_list_reads_no_description_says_its_age_and_who_holds_each(world, monkeypatch):  # noqa: F811
    client, _, jira, _, _ = world
    held, free = jira.add_key(f"VL-{_number()}", []), f"jira:VL-{_number()}"
    goal = _goal(client, refs=[held])

    async def listing():
        return Listing((Listed(held, 1, "Held"), Listed(free, 2, "Free", ("ux",), "Draft")), 700.4, "Jira is down")

    async def list_open(repo, label):
        raise AssertionError("no issue is read in full")

    monkeypatch.setattr(jira, "open_listing", listing, raising=False)
    monkeypatch.setattr(jira, "list_open", list_open)

    found = _get(client, "list", **VL).json()

    assert (found["age_seconds"], found["error"]) == (700, "Jira is down")
    by = {row["ref"]: row for row in found["issues"]}
    assert by[held]["held_by"] == goal["id"] and by[free]["held_by"] is None
    assert (by[free]["labels"], by[free]["status"]) == (["ux"], "Draft")


def test_a_tracker_with_no_list_of_its_own_gives_its_open_issues(world):  # noqa: F811
    client, github, _, _, _ = world
    ref = github.add(REPO, _number(), title="Timer", body="Pausing stops it")

    asked = {"repos": REPO, "tracker": "github"}
    rows = _get(client, "list", **asked).json()["issues"]
    assert [(row["title"], row["repo"]) for row in rows if row["ref"] == ref] == [("Timer", REPO)]
    assert [r["ref"] for r in _get(client, "search", q="STOP pausing", **asked).json()["issues"]] == []
    assert [r["ref"] for r in _get(client, "search", q="stops PAUSING", **asked).json()["issues"]] == [ref]
    assert [r["ref"] for r in _get(client, "search", q="pausing st", **asked).json()["issues"]] == [ref]


def test_a_search_is_given_to_the_tracker_and_says_there_are_more(world, monkeypatch):  # noqa: F811
    client, _, jira, _, _ = world
    asked = []

    async def search_text(text, most):
        asked.append((text, most))
        return tuple(Listed(f"jira:VL-{n}", n, "x") for n in range(1, most + 1))

    monkeypatch.setattr(jira, "search_text", search_text, raising=False)
    found = _get(client, "search", q="pause timer", **VL).json()
    assert asked == [("pause timer", issue_finder.SEARCH_MOST + 1)] and found["more"] is True
    assert len(found["issues"]) == issue_finder.SEARCH_MOST


def test_a_search_out_of_time_is_stopped_and_says_what_to_do(world, monkeypatch):  # noqa: F811
    client, _, jira, _, _ = world
    stopped = []

    async def search_text(text, most):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.append(text)
            raise

    monkeypatch.setattr(jira, "search_text", search_text, raising=False)
    monkeypatch.setattr(issue_finder, "SEARCH_SECONDS", 0.05)
    late = _get(client, "search", q="slow", **VL)
    assert late.status_code == 200 and "use fewer words" in late.json()["error"]
    assert client.get("/v1/goals", headers=OPERATOR).status_code == 200, "the planner still answers"
    assert stopped == ["slow"]


def test_a_persons_newer_search_ends_the_one_before(world, monkeypatch):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    client, _, jira, _, _ = world
    started = Event()

    async def search_text(text, most):
        if text == "first":
            started.set()
            await asyncio.sleep(30)
        return (Listed("jira:VL-5", 5, text),)

    monkeypatch.setattr(jira, "search_text", search_text, raising=False)
    with ThreadPoolExecutor(1) as other:
        first = other.submit(_get, client, "search", q="first", **VL)
        assert started.wait(5)
        second = _get(client, "search", q="second", **VL).json()
        ended = first.result(5).json()
    assert [row["title"] for row in second["issues"]] == ["second"] and not second["superseded"]
    assert ended == {"issues": [], "more": False, "superseded": True, "error": ""}


def test_keys_are_each_read_and_say_why_one_cannot_be_picked(world, monkeypatch):  # noqa: F811
    client, _, jira, _, _ = world
    n = _number()
    open_, closed, other = (jira.add_key(f"VL-{n + i}", []) for i in range(3))
    jira.issues[closed].state = "closed"
    jira.issues[other].repo = "o/elsewhere"
    read = []

    async def one(ref) -> Issue:
        read.append(ref)
        if ref not in jira.issues:
            raise TrackerError("Jira refused GET (404): no such issue.", retryable=False, status=404)
        return jira.issues[ref]

    def repo_of(ref) -> str:
        if not ref.startswith("jira:VL-"):
            raise ValueError(f"{ref} is not in VL, the goal's Jira project")
        return REPO

    monkeypatch.setattr(jira, "read", one)
    monkeypatch.setattr(jira, "repo_of", repo_of, raising=False)
    keys = f"vl-{n}, {n + 1} VL-{n + 2}\nVL-{n + 9},OPS-1,timer"

    found = _get(client, "find", keys=keys, **VL).json()["found"]

    assert [(row["issue"] or {}).get("ref") for row in found] == [open_, closed, other, None, None, None]
    why = [row["why"] for row in found]
    assert why[0] == "" and why[1].endswith("is closed") and "o/elsewhere" in why[2] and "404" in why[3]
    assert "is not in VL" in why[4] and "Type one such as VL-123" in why[5]
    assert "jira:OPS-1" not in read, "an issue outside the goal's project is never read"


def test_a_github_issue_of_a_repo_not_asked_for_is_not_read(world, monkeypatch):  # noqa: F811
    client, github, _, _, _ = world

    async def one(ref):
        raise AssertionError(f"read {ref}")

    monkeypatch.setattr(github, "read", one)
    [row] = _get(client, "find", keys="o/secret#1", repos=REPO, tracker="github").json()["found"]
    assert row["issue"] is None and "not one of the goal's repos" in row["why"]
    assert _get(client, "list", repos="o/unknown", tracker="github").status_code == 404


def test_find_names_a_github_key_typed_in_other_case_as_the_registry_spells_it(world):  # noqa: F811
    client, github, _, _, _ = world
    n = _number()
    ref = github.add(REPO, n, labels=[])

    [row] = _get(client, "find", keys=f"{REPO.upper()}#{n}", repos=REPO, tracker="github").json()["found"]

    assert row["why"] == "" and row["issue"]["ref"] == ref and row["issue"]["repo"] == REPO


@pytest.mark.parametrize(
    "key, ref, asked",
    [
        ("o/secret#3", "github:o/secret#3", {"repos": REPO, "tracker": "github"}),
        ("OPS-1", "jira:OPS-1", VL),
    ],
)
def test_find_refuses_a_ref_in_the_words_goal_create_uses(world, monkeypatch, key, ref, asked):  # noqa: F811
    client, github, jira, _, _ = world

    async def unread(ref):
        raise AssertionError(f"read {ref}")

    monkeypatch.setattr(github, "read", unread)
    monkeypatch.setattr(jira, "read", unread)
    goal = {"statement": "Fix bugs", "repos": [REPO], "tracker": asked["tracker"], "refs": [ref], "start": False}
    if asked["tracker"] == "jira":
        goal["tracker_settings"] = {"project": "VL"}
    created = client.post("/v1/goals", json=goal, headers=OPERATOR)

    [row] = _get(client, "find", keys=key, **asked).json()["found"]

    assert created.status_code == 422 and row["issue"] is None
    # One rule, two names for the issue: create names the ref it was sent, Find the key typed.
    assert row["why"].startswith(f"{key} ") and created.json()["detail"] == ref + row["why"].removeprefix(key)


def test_too_many_keys_at_once_are_refused(world):  # noqa: F811
    client = world[0]
    many = _get(client, "find", keys=" ".join(str(n) for n in range(1, issue_finder.KEYS_MOST + 2)), **VL)
    assert many.status_code == 422 and "at most 50" in many.json()["detail"]
