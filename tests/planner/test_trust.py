"""How far Muxxy trusts a Muxxy dev with its own code (planner/trust.py): the record, the level it gives, reverts, spot
checks, the routes a sysadmin reads it by, and what a dev is served of it."""

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meta_harness import access_levels, db
from meta_harness.config import store as config_store
from meta_harness.config import trust as settings
from meta_harness.planner import notices, trust, trust_over_time
from meta_harness.planner.service import create_app
from meta_harness.work import Work

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

ROOT = Path(__file__).resolve().parents[2]
PAT, SAM, ROOT_USER = "pat@example.com", "sam@example.com", "root@example.com"
CODE = [{"path": "src/a.py", "previous_path": "", "patch": "@@ -1 +1 @@\n-old\n+new"}]
BACK = [{"path": "src/a.py", "previous_path": "", "patch": "@@ -1 +1 @@\n-new\n+old"}]


@pytest.fixture
def people(migrated):  # noqa: F811
    """Two Muxxy devs, a user and a sysadmin, with no trust record."""
    with db.connect(autocommit=True) as conn:
        for table in ("console_user", "trust_record", "muxxy_change", "user_notice"):
            conn.execute(f"DELETE FROM planner.{table}")
        for email, role, dev in ((PAT, "user", True), (SAM, "user", True), ("ana@example.com", "user", False), (ROOT_USER, "admin", False)):  # fmt: skip
            conn.execute(
                "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) "
                "VALUES (%s, %s, %s, 'active', 'x')",
                (email, role, dev),
            )
    trust.forget()
    with db.session(Work.for_deployment("the trust tests"), autocommit=True) as conn:
        yield conn


@pytest.fixture
def world(people):
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={"op-key": ROOT_USER}, service_keys={"svc": "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events, people


def _as(who: str, role: str) -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": role, "X-MH-For": who}


def _pull(number: int) -> str:
    return f"https://github.com/acme/muxxy/pull/{number}"


def _record(conn, outcomes: str, dev: str = PAT, start: int = 1, why: str = trust.NEW_DEV) -> list[trust.Added]:
    """Adds a decision for each letter: a approved, s sent back, w withdrawn."""
    word = {"a": trust.APPROVED, "s": trust.SENT_BACK, "w": trust.WITHDRAWN}
    added = []
    for n, letter in enumerate(outcomes, start=start):
        added += trust.decided(conn, dev, word[letter], ROOT_USER, f"t-{dev[:3]}{n}", _pull(1000 * len(dev) + n), why)
    return added


def test_the_code_that_ships_counts_and_docs_alone_do_not_as_the_deploy_reads_them():
    """What counts is what deploy/production_needs.py deploys, and the two agree on every path."""
    spec = importlib.util.spec_from_file_location("production_needs", ROOT / "deploy" / "production_needs.py")
    assert spec and spec.loader
    needs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(needs)
    for paths in (
        ["docs/a.md"], ["README.md"], ["AGENTS.md"], ["docs/a.md", "README.md"], ["docs/a.md", "src/a.py"],
        ["src/README.md"], ["docsx/a.md"], ["console/src/a.ts"], ["config/trust.json"],
    ):  # fmt: skip
        assert trust.deploys(paths) is not needs.only_docs(paths), paths
    assert trust.deploys([]), "a change whose files nobody knows is taken to deploy"


def test_a_new_dev_has_no_score_until_the_sysadmin_reviewed_three_changes(people):
    assert trust.score(people, PAT) == trust.Score(trust.NEW)
    _record(people, "aa")
    assert trust.score(people, PAT).share is None and trust.level(PAT) == trust.NEW
    _record(people, "w", start=3)
    assert trust.level(PAT) == trust.NEW, "a change its author withdrew was never reviewed"
    _record(people, "a", start=4)
    assert trust.score(people, PAT) == trust.Score(trust.REVIEWED, 75, 4)


@pytest.mark.parametrize(
    ("outcomes", "level", "share", "of"),
    [
        ("aaa", trust.TRUSTED, 100, 3),
        ("aas", trust.REVIEWED, 66, 3),
        ("aaaas", trust.TRUSTED, 80, 5),
        ("aaaw", trust.REVIEWED, 75, 4),
        ("sssaaaaaaaaaa", trust.TRUSTED, 100, 10),
        ("ssaaaaaaaa", trust.TRUSTED, 80, 10),
        ("sssaaaaaaa", trust.REVIEWED, 70, 10),
    ],
)
def test_the_level_is_the_share_approved_of_the_last_ten(people, outcomes, level, share, of):
    _record(people, outcomes)
    assert trust.score(people, PAT) == trust.Score(level, share, of)


def test_a_share_a_hair_under_the_bar_is_not_trusted(monkeypatch):
    numbers = settings.Numbers(3, 100, 80, 5)
    record = [{"outcome": trust.APPROVED, "task_id": str(n)} for n in range(59)]
    record += [{"outcome": trust.SENT_BACK, "task_id": f"s{n}"} for n in range(15)]
    assert trust.score_of(record, numbers).level == trust.REVIEWED, "59 of 74 is 79.7%"


def test_one_change_has_one_decision(people):
    assert len(_record(people, "a")) == 1
    assert trust.decided(people, PAT, trust.SENT_BACK, SAM, "t-pat1", _pull(1000 * len(PAT) + 1), trust.NEW_DEV) == []
    assert [e["outcome"] for e in trust.entries(people, PAT)] == [trust.APPROVED]


def test_a_merged_change_counts_once_and_a_docs_change_never(people):
    docs = [{"path": "docs/a.md", "previous_path": "", "patch": "+a"}]
    why = {"why": trust.NEW_DEV, "yolo": True}
    assert trust.merged(people, "t-d", _pull(1), PAT, docs, ROOT_USER, why) == []
    assert trust.changes(people, PAT) == [], "a docs change is on no list of merged changes"
    [entry] = trust.merged(people, "t-1", _pull(2), PAT, CODE, ROOT_USER, why)
    assert (entry.outcome, trust.entries(people, PAT)[0]["yolo"]) == (trust.APPROVED, True)
    assert trust.merged(people, "t-1", _pull(2), PAT, CODE, ROOT_USER, why) == []
    # One that merged with nobody's review is on the list with no reviewer, and adds no entry.
    assert trust.merged(people, "t-2", _pull(3), PAT, CODE) == []
    assert [(c["task_id"], c["reviewed_by"]) for c in trust.changes(people, PAT)] == [
        ("t-2", None),
        ("t-1", ROOT_USER),
    ]


def test_a_merge_that_undoes_a_devs_change_adds_one_reverted_entry_reviewed_or_not(people):
    _record(people, "aaa")
    trust.merged(people, "t-9", _pull(9), PAT, CODE)
    assert trust.level(PAT) == trust.TRUSTED
    # Anyone's merge counts: this one is the sysadmin's, so it is nobody's change.
    [entry] = trust.merged(people, "t-10", _pull(10), None, BACK)
    assert (entry.dev, entry.outcome, entry.after) == (PAT, trust.REVERTED, trust.REVIEWED)
    assert trust.merged(people, "t-11", _pull(11), None, BACK) == [], "a change is reverted once"
    assert trust.mark_reverted(people, PAT, "t-9", ROOT_USER) == []
    assert trust.score(people, PAT) == trust.Score(trust.REVIEWED, 75, 4)


@pytest.mark.parametrize(
    ("later", "undone"),
    [
        (BACK, True),
        ([*BACK, {"path": "src/b.py", "previous_path": "", "patch": "+x"}], True),
        (CODE, False),
        ([{"path": "src/a.py", "previous_path": "", "patch": "@@ -1 +1 @@\n-new\n+other"}], False),
        ([{"path": "src/b.py", "previous_path": "", "patch": "@@ -1 +1 @@\n-new\n+old"}], False),
        ([{"path": "src/a.py", "previous_path": "", "patch": None}], False),
    ],
)
def test_a_change_is_undone_only_by_one_that_puts_back_every_line(later, undone):
    assert trust.undoes(trust.fingerprint(later), trust.fingerprint(CODE)) is undone


def test_a_moved_file_and_a_file_no_lines_can_be_read_of_undo_only_what_they_moved_back():
    moved = trust.fingerprint([{"path": "b.py", "previous_path": "a.py", "patch": "-x\n+y"}])
    assert trust.undoes(trust.fingerprint([{"path": "a.py", "previous_path": "b.py", "patch": "-y\n+x"}]), moved)
    assert not trust.undoes(trust.fingerprint([{"path": "a.py", "previous_path": "", "patch": "-y\n+x"}]), moved)
    picture = trust.fingerprint([{"path": "a.png", "previous_path": "", "patch": None}])
    assert not trust.undoes(picture, picture), "two changes to a picture look alike and undo nothing"


def test_a_spot_check_is_one_in_five_and_stays_what_it_was_for_a_task(people):
    drawn = {f"t-{n}": trust.spot_check(people, f"t-{n}", 5) for n in range(2000)}
    assert 300 < sum(drawn.values()) < 500
    assert all(trust.spot_check(people, task, 5) is chosen for task, chosen in list(drawn.items())[:200])
    assert trust.spot_check(people, "t-1", 1), "one in one is every change"


def test_a_spot_check_sent_back_starts_the_record_over(people):
    _record(people, "aaaa")
    assert trust.level(PAT) == trust.TRUSTED
    added = _record(people, "s", start=5, why=trust.SPOT_CHECK)
    assert [one.outcome for one in added] == [trust.SENT_BACK, trust.STARTED_OVER]
    assert trust.score(people, PAT) == trust.Score(trust.NEW)
    # One of any other kind sent back counts and leaves the record as it was.
    _record(people, "aaaas", dev=SAM)
    assert trust.score(people, SAM) == trust.Score(trust.TRUSTED, 80, 5)


def test_numbers_nobody_can_use_trust_nobody(people, monkeypatch):
    _record(people, "aaa")
    monkeypatch.setattr(config_store, "current_document", lambda kind: {**settings.seed(), "trusted_percent": 0})
    trust.forget()
    with pytest.raises(settings.BadNumbers, match="Configuration, Trust"):
        trust.level(PAT)
    # What a page offers still answers, with nothing for them to approve.
    assert not trust.is_trusted(PAT)
    assert access_levels.level(access_levels.MUXXY_DEV, access_levels.TEAM_GOAL, PAT) != access_levels.APPROVE


def test_a_trusted_muxxy_dev_is_trusted_only_while_they_are_a_muxxy_dev(people):
    _record(people, "aaa")
    _record(people, "aaa", dev=ROOT_USER)
    assert trust.is_trusted(PAT) and not trust.is_trusted(SAM)
    assert not trust.is_trusted(ROOT_USER), "a sysadmin's level is no Muxxy dev's"
    assert access_levels.level(access_levels.MUXXY_DEV, access_levels.TEAM_GOAL, PAT) == access_levels.APPROVE
    people.execute("UPDATE planner.console_user SET muxxy_dev = false WHERE email = %s", (PAT,))
    trust.forget()
    assert not trust.is_trusted(PAT)


# The routes


ROUTES = [
    ("GET", "/v1/admin/users"),
    ("GET", f"/v1/admin/users/{PAT}/trust"),
    ("POST", f"/v1/admin/users/{PAT}/trust/start-over"),
    ("POST", f"/v1/admin/users/{PAT}/trust/reverts/t-9"),
    ("DELETE", f"/v1/admin/users/{PAT}/trust/reverts/t-9"),
    ("GET", "/v1/sysadmin/users/activity"),
]


@pytest.mark.parametrize("role", ["user", "muxxy_dev"])
def test_only_a_sysadmin_reaches_a_trust_route(world, role):
    client, _, _ = world
    for method, path in ROUTES:
        answered = client.request(method, path, headers=_as(PAT, role))
        assert answered.status_code == 403, (method, path, answered.text)


def test_the_record_lists_every_entry_and_every_merge_and_a_mark_is_added_once_and_removed(world):
    client, events, conn = world
    _record(conn, "aaa")
    trust.merged(conn, "t-9", _pull(9), PAT, CODE)
    listed = {u["email"]: u for u in client.get("/v1/admin/users", headers=OPERATOR).json()["users"]}
    assert (listed[PAT]["trust_level"], listed[PAT]["trust_share"]) == ("trusted", 100)
    assert (listed[SAM]["trust_level"], listed[SAM]["trust_share"]) == ("new", None)
    assert listed["ana@example.com"]["trust_level"] is None and listed[ROOT_USER]["trust_level"] is None

    conn.execute("DELETE FROM tasks.task WHERE id = 't-pat1'")
    conn.execute(
        "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, priority, title, description, "
        "acceptance_checks, status) VALUES ('t-pat1', 't-pat1', 'github:acme/muxxy#1', 'acme/muxxy', 'bug', 0, "
        "'Sort the Goals table', 'Do it.', '[]', 'closed')"
    )
    record = client.get(f"/v1/admin/users/{PAT}/trust", headers=OPERATOR).json()
    assert (record["level"], record["share"], record["bar"], len(record["entries"])) == ("trusted", 100, 80, 3)
    assert [e["title"] for e in record["entries"]] == [None, None, "Sort the Goals table"], "newest first"
    assert [(c["task_id"], c["reviewed_by"], c["reverted"]) for c in record["changes"]] == [("t-9", None, False)]

    marked = client.post(f"/v1/admin/users/{PAT}/trust/reverts/t-9", headers=OPERATOR).json()
    assert (marked["level"], marked["entries"][0]["outcome"], marked["entries"][0]["counts"]) == ("reviewed", "reverted", True)  # fmt: skip
    assert marked["changes"][0]["reverted"]
    again = client.post(f"/v1/admin/users/{PAT}/trust/reverts/t-9", headers=OPERATOR).json()
    assert len(again["entries"]) == len(marked["entries"])
    removed = client.delete(f"/v1/admin/users/{PAT}/trust/reverts/t-9", headers=OPERATOR).json()
    assert [e["outcome"] for e in removed["entries"][:2]] == ["mark_removed", "reverted"]
    assert (removed["level"], removed["share"], removed["entries"][1]["counts"]) == ("trusted", 100, False)
    assert client.delete(f"/v1/admin/users/{PAT}/trust/reverts/t-9", headers=OPERATOR).status_code == 404
    assert client.post(f"/v1/admin/users/{PAT}/trust/reverts/t-none", headers=OPERATOR).status_code == 404

    started = client.post(f"/v1/admin/users/{PAT}/trust/start-over", headers=OPERATOR).json()
    assert started["level"] == "new" and not any(e["counts"] for e in started["entries"])
    said = [
        kind for kind, _ in events.events if kind.startswith("trust_") and "entry" not in kind and "level" not in kind
    ]
    assert said == ["trust_change_marked_reverted", "trust_mark_removed", "trust_started_over"], (
        "one each on the Audit page"
    )
    assert client.get("/v1/admin/users/ana@example.com/trust", headers=OPERATOR).status_code == 404


def test_a_dev_is_served_their_level_and_nothing_else(world):
    client, _, conn = world
    _record(conn, "aaas")
    assert client.get("/v1/me/trust", headers=_as(PAT, "muxxy_dev")).json() == {"level": "reviewed"}
    assert client.get("/v1/me/trust", headers=_as(SAM, "muxxy_dev")).json() == {"level": "new"}
    assert client.get("/v1/me/trust", headers=_as("ana@example.com", "user")).json() == {"level": None}
    assert client.get("/v1/me/trust", headers=_as(ROOT_USER, "admin")).json() == {"level": None}
    # A sysadmin viewing Muxxy as a Muxxy dev reads New, with no record or with one from when they were a dev.
    assert client.get("/v1/me/trust", headers=_as(ROOT_USER, "muxxy_dev")).json() == {"level": "new"}
    _record(conn, "aaa", dev=SAM)
    conn.execute("UPDATE planner.console_user SET role = 'admin', muxxy_dev = false WHERE email = %s", (SAM,))
    assert trust.level(SAM) == trust.TRUSTED
    assert client.get("/v1/me/trust", headers=_as(SAM, "muxxy_dev")).json() == {"level": "new"}


def test_only_muxxys_services_read_who_must_approve_a_change(world):
    client, _, _ = world
    for who, role in ((PAT, "muxxy_dev"), ("ana@example.com", "user"), (ROOT_USER, "admin")):
        assert client.get("/v1/trust/changes/t-1", headers=_as(who, role)).status_code == 403
    assert client.get("/v1/trust/changes/t-none", headers={"Authorization": "Bearer svc"}).status_code == 404


def test_an_entry_tells_the_sysadmins_and_a_dev_only_of_their_own_level(people):
    events = Events()
    for one in _record(people, "aas"):
        trust.tell(events, [one])
    said = [(kind, payload) for kind, payload in events.events]
    assert [kind for kind, _ in said].count("trust_entry_added") == 3
    # A dev receives an event only when its payload names them as its owner (owners.event_clause), and then no payload.
    for kind, payload in said:
        if kind == "trust_entry_added":
            assert payload == {"email": PAT, "outcome": payload["outcome"]} and "owner" not in payload
        elif kind == "trust_level_changed":
            assert payload == {"owner": PAT}


def test_reaching_trusted_is_recorded_once_ever(people):
    events = Events()

    def notes() -> int:
        return people.execute(
            "SELECT count(*) FROM planner.user_notice WHERE owner = %s AND kind = %s", (PAT, notices.TRUSTED)
        ).fetchone()[0]

    trust.tell(events, _record(people, "aa"))
    assert notes() == 0
    trust.tell(events, _record(people, "a", start=3))
    assert trust.level(PAT) == trust.TRUSTED and notes() == 1
    told = next(note for note in notices.due(Work.as_user(PAT)) if note["kind"] == notices.TRUSTED)
    assert (told["link"], told["label"]) == ("/settings#trust", "Your trust level")
    trust.tell(events, trust.start_over(people, PAT, ROOT_USER))
    trust.tell(events, _record(people, "aaa", start=10))
    assert trust.level(PAT) == trust.TRUSTED and notes() == 1


def _started_over(conn, dev: str) -> int:
    return [entry["outcome"] for entry in trust.entries(conn, dev)].count(trust.STARTED_OVER)


@pytest.mark.parametrize("through_admin", [False, True])
def test_a_record_starts_over_once_as_the_role_ends_and_what_closes_after_it_is_no_decision(world, through_admin):
    client, _, conn = world

    def role(name: str) -> None:
        assert client.patch(f"/v1/admin/users/{PAT}", json={"role": name}, headers=OPERATOR).status_code == 200

    _record(conn, "aaa")
    if through_admin:
        role("admin")
        assert _started_over(conn, PAT) == 0
    role("user")
    assert _started_over(conn, PAT) == 1
    role("user")
    # Muxxy cancels what waits for a review, now that its goal's owner is no Muxxy dev (former_devs.py).
    assert trust.decided(conn, PAT, trust.WITHDRAWN, ROOT_USER, "t-left", _pull(9), trust.NEW_DEV) == []
    assert client.delete(f"/v1/admin/users/{PAT}", headers=OPERATOR).status_code == 200
    assert _started_over(conn, PAT) == 1 and trust.entries(conn, PAT)[-1]["outcome"] == trust.STARTED_OVER
    # Invited again as a Muxxy dev, they are New.
    conn.execute(
        "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) VALUES (%s, 'user', true, 'active', "
        "'x') ON CONFLICT (email) DO UPDATE SET role = 'user', muxxy_dev = true, status = 'active'",
        (PAT,),
    )
    assert trust.level(PAT) == trust.NEW and trust.standing_entries(trust.entries(conn, PAT)) == []


def test_a_dev_made_a_user_or_removed_starts_over_and_one_made_an_admin_does_not(world):
    client, _, conn = world
    for dev in (PAT, SAM):
        _record(conn, "aaa", dev=dev)
    changed = client.patch(f"/v1/admin/users/{PAT}", json={"role": "user"}, headers=OPERATOR)
    assert changed.status_code == 200, changed.text
    assert client.patch(f"/v1/admin/users/{PAT}", json={"role": "muxxy_dev"}, headers=OPERATOR).status_code == 200
    assert trust.level(PAT) == trust.NEW
    assert client.patch(f"/v1/admin/users/{SAM}", json={"role": "admin"}, headers=OPERATOR).status_code == 200
    assert trust.entries(conn, SAM)[-1]["outcome"] == trust.APPROVED
    assert client.patch(f"/v1/admin/users/{SAM}", json={"role": "muxxy_dev"}, headers=OPERATOR).status_code == 200
    assert client.delete(f"/v1/admin/users/{SAM}", headers=OPERATOR).status_code == 200
    assert trust.entries(conn, SAM)[-1]["outcome"] == trust.STARTED_OVER


def test_user_activity_has_a_line_for_each_dev_with_a_score_and_how_many_are_trusted(world):
    client, _, conn = world
    _record(conn, "aaa")
    _record(conn, "aa", dev=SAM)
    today = datetime.now(timezone.utc).date()
    starts = [today - timedelta(days=2), today - timedelta(days=1), today]
    found = trust_over_time.served(conn, starts, today, timezone.utc)
    assert (found["bar"], found["trusted"]) == (80, 1)
    assert [dev["user"] for dev in found["devs"]] == [PAT], "a dev with no score has no line"
    assert found["devs"][0]["shares"] == [None, None, 100]
    served = client.get("/v1/sysadmin/users/activity", headers=OPERATOR)
    assert served.status_code == 200 and served.json()["trust"]["trusted"] == 1


def test_the_shipped_numbers_are_three_ten_eighty_and_one_in_five():
    assert settings.seed() == {"to_start": 3, "last": 10, "trusted_percent": 80, "spot_check_one_in": 5}
    assert settings.check(settings.seed()) == []


@pytest.mark.parametrize(
    "wrong",
    [{"to_start": 0}, {"last": "10"}, {"trusted_percent": 101}, {"spot_check_one_in": True}, {"extra": 1}],
)
def test_a_number_that_would_trust_someone_by_mistake_is_not_saved(wrong):
    assert settings.check({**settings.seed(), **wrong})
    assert settings.check({}), "a missing number is not taken as a default"
    assert json.dumps(settings.seed())
