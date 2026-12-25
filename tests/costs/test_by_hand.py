"""The buttons of Scale and cost that add, remove and keep a server for task sandboxes, start the deploy for what is asked
for, and raise the limit (POST /v1/costs/scale/servers)."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import auth, clients, code_hosts, db, migrations, said
from meta_harness.config import store as config
from meta_harness.costs import added, by_hand, restart, sizing

from .added_servers import (
    HOUR,
    KINDS,
    MINUTE,
    SMALL,
    Planner,
    asks,
    deploy_ends,
    deploy_takes,
    ends,
    gone,
    one_main_server,
    recorded,
    there,
    wants,
)

pytestmark = pytest.mark.db

ONE, TWO, THREE = "mh-server-1", "mh-server-2", "mh-server-3"
DAY = timedelta(hours=24)
# A regular user, as the edge names one: the access table refuses them every area of these routes.
USER = {"X-MH-Role": "user", "X-MH-Actor": "pat@example.com"}


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


def _forget_settings(conn: psycopg.Connection) -> None:
    conn.execute("DELETE FROM config.active WHERE kind = 'advanced'")
    conn.execute("DELETE FROM config.config_version WHERE kind = 'advanced'")


@pytest.fixture
def conn(monkeypatch: pytest.MonkeyPatch) -> Iterator[psycopg.Connection]:
    """Settings are read from the database, with auto-scaling on, as production has it."""
    with one_main_server() as conn:
        monkeypatch.setattr(config, "from_database", lambda: True)
        monkeypatch.setattr(config, "_cache", {})
        _forget_settings(conn)
        saved = {"autoscale": True, "task_steps": 40, "autoscale_ceiling": "n2-highmem-48"}
        config._insert(conn, "advanced", saved, "ada", "", "edit", None)
        yield conn
        _forget_settings(conn)


def _saved(conn: psycopg.Connection) -> dict[str, Any]:
    return config.active(conn, "advanced")["document"]


@pytest.fixture
def planner(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Planner:
    found = Planner(monkeypatch)
    monkeypatch.setattr(
        sizing, "rule", lambda: sizing.Rule(10, 2, 28, on=_saved(conn)["autoscale"], spare_percent=found.spare)
    )
    return found


@pytest.fixture
def client(planner: Planner) -> Iterator[TestClient]:
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    said.install_scrubber(app)
    by_hand.register(app, lambda: "ada", planner.events)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def _press(client: TestClient, **body: Any) -> dict[str, Any]:
    answer = client.post("/v1/costs/scale/servers", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _refused(client: TestClient, status: int, **body: Any) -> str:
    answer = client.post("/v1/costs/scale/servers", json=body)
    assert answer.status_code == status, answer.text
    return str(answer.json()["detail"])


# Adding.


def test_adding_a_server_starts_a_deploy_at_once_and_turns_auto_scaling_off(conn, planner, client):
    assert _press(client, add=1) == {"started": True, "why": ""}
    assert asks(conn) == [([ONE], "ada", None)] and planner.deploys == [{}]
    # The two sizes that are no longer settings leave the document as it is saved.
    assert _saved(conn) == {"autoscale": False, "task_steps": 40}
    assert [payload["kind"] for payload in planner.sent("config_changed")] == ["advanced"]
    # The pass leaves it to its deploy, and the person's deploy is none of Muxxy's own.
    planner.turn(after=MINUTE)
    assert asks(conn) == [([ONE], "ada", None)] and len(planner.deploys) == 1
    assert conn.execute("SELECT self_started_at FROM costs.size_ask").fetchone() == (None,)


def test_no_press_adds_a_server_past_the_limit(conn, planner, client):
    """The route called by hand is held to it as the button is: the limit is no part of the page."""
    assert _refused(client, 422, add=3) == (
        "2 more servers go over the $300 limit. Raise Most to spend on added servers per month on Scale and cost, or "
        "remove a server."
    )
    assert asks(conn) == [] and planner.deploys == [] and _saved(conn)["autoscale"] is True

    _press(client, add=1)
    assert "Another server goes over the $300 limit." in _refused(client, 422, add=1), "asked for, and not there yet"
    deploy_takes(conn, planner.now)
    there(conn, ONE)
    planner.turn(after=10 * MINUTE)
    assert "Another server goes over the $300 limit." in _refused(client, 422, add=1), "there"
    assert asks(conn) == [([ONE], "ada", "done")] and len(planner.deploys) == 1

    planner.limit = 0
    assert "$0 limit" in _refused(client, 422, add=1)


def test_a_second_press_adds_to_what_the_first_asked_for(conn, planner, client):
    planner.limit = 600
    _press(client, add=1)
    _press(client, add=1)
    assert asks(conn) == [([ONE], "ada", "replaced"), ([ONE, TWO], "ada", None)]
    assert "Another server goes over the $600 limit." in _refused(client, 422, add=1)


def test_a_server_that_was_to_go_is_kept_before_a_new_one_is_made(conn, planner, client):
    there(conn, ONE, runs=2)
    recorded(conn, ONE)
    _press(client, remove=ONE)
    assert _press(client, add=1) == {"started": False, "why": ""}
    assert asks(conn) == [([], "ada", "canceled")] and planner.deploys == []


def test_with_no_machine_type_for_a_server_the_press_says_where_to_add_one(conn, planner, client):
    planner.kind = None
    assert _refused(client, 409, add=1) == (
        "No machine type in Machine prices holds 1 to 8 task sandboxes. Add one in Configuration, Machine prices."
    )


# Removing and keeping.


def test_a_server_removed_by_hand_takes_no_new_run_and_goes_once_its_runs_end(conn, planner, client):
    there(conn, ONE, runs=3)
    recorded(conn, ONE)
    assert _press(client, remove=ONE) == {"started": False, "why": ""}
    assert conn.execute("SELECT emptying_at IS NOT NULL FROM scheduler.server WHERE name = %s", (ONE,)).fetchone() == (
        True,
    )
    assert _saved(conn)["autoscale"] is False
    # Its runs go on: no deploy starts, and the one of a merge leaves it.
    assert planner.turn(after=DAY) == "removing" and planner.deploys == []
    assert deploy_takes(conn, planner.now) is None
    ends(conn, ONE)
    # The deploy starts at the first turn after its last run, whenever Muxxy last started one by itself.
    conn.execute("UPDATE costs.size_ask SET self_started_at = %s", (planner.now,))
    assert planner.turn(after=MINUTE) == "removing_now" and planner.deploys == [{}]
    assert deploy_takes(conn, planner.now) == {}
    gone(conn, ONE)
    assert planner.turn(after=MINUTE) == "" and asks(conn) == [([], "ada", "done")]


def test_an_empty_server_removed_by_hand_goes_in_a_deploy_that_starts_at_once(conn, planner, client):
    there(conn, ONE)
    recorded(conn, ONE)
    assert _press(client, remove=ONE)["started"] is True
    assert deploy_takes(conn, planner.now) == {}
    # While that deploy runs, nothing names it again.
    assert _refused(client, 409, keep=ONE).startswith("A deploy is removing Server 1 now.")
    planner.limit = 1500
    _press(client, add=1)
    assert asks(conn)[-1] == ([TWO], "ada", None), "a new server gets a number of its own"


def test_a_server_that_was_to_go_is_kept(conn, planner, client):
    planner.limit = 600
    there(conn, ONE, runs=1)
    there(conn, TWO, runs=1)
    recorded(conn, ONE, TWO)
    wants(conn, 14)
    assert planner.turn() == "removing" and asks(conn) == [([ONE], "auto-scaling", None)]
    _press(client, keep=TWO)
    assert asks(conn) == [([ONE], "auto-scaling", "canceled")] and _saved(conn)["autoscale"] is False
    assert conn.execute("SELECT count(*) FROM scheduler.server WHERE emptying_at IS NOT NULL").fetchone() == (0,)
    assert planner.turn(after=MINUTE) == "off_less", "Muxxy says it, and does nothing"


def test_a_server_the_limit_no_longer_holds_cannot_be_kept(conn, planner, client):
    planner.limit = 1500
    there(conn, ONE, runs=1)
    there(conn, TWO, runs=1)
    recorded(conn, ONE, TWO)
    wants(conn, 26)
    planner.limit = 300
    assert planner.turn() == "removing"
    assert "goes over the $300 limit" in _refused(client, 422, keep=TWO)
    assert asks(conn) == [([ONE], "auto-scaling", None)] and _saved(conn)["autoscale"] is True


@pytest.mark.parametrize("body", [{"remove": THREE}, {"remove": "control"}, {"keep": ONE}, {"keep": THREE}])
def test_only_a_server_there_is_can_be_removed_and_only_one_that_is_to_go_kept(conn, planner, client, body):
    there(conn, ONE)
    recorded(conn, ONE)
    _refused(client, 409, **body)
    assert asks(conn) == [] and _saved(conn)["autoscale"] is True


# Starting the deploy for what is asked for.


def test_add_it_now_starts_the_deploy_muxxy_would_start_by_itself_later(conn, planner, client):
    wants(conn, 14, days=7)
    planner.github = code_hosts.CodeHostError("GitHub POST answered 502", True, 502)
    assert planner.turn() == "add_waits"
    planner.github = None
    assert _press(client, now=True) == {"started": True, "why": ""}
    assert planner.stands() == "adding" and len(planner.deploys) == 2
    assert _refused(client, 409, now=True).startswith("A deploy for this is running.")
    # It changes nothing Muxxy chose, so auto-scaling stays on.
    assert _saved(conn)["autoscale"] is True and asks(conn) == [([ONE], "auto-scaling", None)]


def test_no_press_starts_the_removal_of_a_server_that_holds_runs(conn, planner, client):
    there(conn, ONE, runs=1)
    recorded(conn, ONE)
    wants(conn, 3)
    assert planner.turn() == "removing"
    assert _refused(client, 409, now=True) == "A server Muxxy is removing still runs tasks. It goes once they finish."
    assert planner.deploys == []


def _failed(conn: psycopg.Connection, planner: Planner) -> None:
    wants(conn, 14, days=7)
    planner.turn()
    for _ in range(restart.MAX_TRIES):
        deploy_takes(conn, planner.now)
        planner.now += HOUR
        deploy_ends(planner.now)
    assert planner.turn(after=MINUTE) == "failed"


@pytest.mark.parametrize(("half_made", "name"), [(False, ONE), (True, TWO)])
def test_try_again_asks_once_more_and_a_half_made_server_a_person_deleted_comes_back_under_a_new_number(
    conn, planner, client, half_made, name
):
    _failed(conn, planner)
    if half_made:
        there(conn, ONE, "starting")
        gone(conn, ONE)
    assert _press(client, now=True)["started"] is True
    assert asks(conn) == [([ONE], "auto-scaling", "failed"), ([name], "ada", None)]
    assert deploy_takes(conn, planner.now) == {name: SMALL}, "with three tries of its own"
    assert _saved(conn)["autoscale"] is True


def test_try_again_is_held_to_the_limit_there_is_now(conn, planner, client):
    _failed(conn, planner)
    planner.limit = 0
    _refused(client, 409, now=True)
    assert asks(conn) == [([ONE], "auto-scaling", "failed")]


def test_with_nothing_to_start_the_press_says_so(conn, planner, client):
    assert _refused(client, 409, now=True).startswith("Muxxy waits for no deploy now.")


def test_a_deploy_github_would_not_start_leaves_the_ask_for_the_next_one(conn, planner, client):
    planner.github = code_hosts.CodeHostError("GitHub POST answered 403: Resource not accessible by integration", False)
    answer = _press(client, add=1)
    assert answer["started"] is False and "403" in answer["why"]
    # Muxxy does not try again at each turn: it starts one by itself a day after the press, or the next deploy takes it.
    planner.github = None
    planner.turn(after=23 * HOUR)
    assert planner.deploys == [{}] and asks(conn) == [([ONE], "ada", None)], "only the one GitHub would not start"
    assert deploy_takes(conn, planner.now) == {ONE: SMALL}


# The limit.


def _limit_as_saved(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        added,
        "budget",
        lambda: added.Budget(added.Decimal(_saved(conn).get(added.SETTING, 300)), KINDS[SMALL], KINDS),
    )


def test_raising_the_limit_lets_the_pass_add_what_the_work_needs(conn, planner, client, monkeypatch):
    _limit_as_saved(conn, monkeypatch)
    wants(conn, 26, days=7)
    planner.turn()
    assert asks(conn) == [([ONE], "auto-scaling", None)]
    assert _press(client, raise_to=600) == {"started": False, "why": ""}
    assert _saved(conn) == {"autoscale": True, "task_steps": 40, added.SETTING: 600}
    saved = config.active(conn, "advanced")
    assert saved["edited_by"] == "ada"
    [told] = planner.sent("config_changed")
    assert (told["kind"], told["version"]) == ("advanced", saved["version"])
    planner.turn(after=MINUTE)
    assert asks(conn)[-1] == ([ONE, TWO], "auto-scaling", None)
    assert _refused(client, 422, limit=1600) == (
        "Most to spend on added servers per month goes up to $1,500. Give an amount from $0 to $1,500."
    )
    assert _saved(conn)[added.SETTING] == 600


def test_the_raise_button_never_lowers_a_limit_another_sysadmin_raised_and_the_field_still_does(
    conn, planner, client, monkeypatch
):
    """The button's amount is from a page read before that raise. A lower limit removes servers."""
    _limit_as_saved(conn, monkeypatch)
    _press(client, raise_to=600)
    assert _saved(conn)[added.SETTING] == 600
    _press(client, limit=1200)
    for amount in (900, 1200):
        assert _press(client, raise_to=amount) == {"started": False, "why": ""}
        assert _saved(conn)[added.SETTING] == 1200
    assert len(planner.sent("config_changed")) == 2, "a press that changes nothing tells of nothing"
    _press(client, limit=900)
    assert _saved(conn)[added.SETTING] == 900
    assert "goes up to $1,500" in _refused(client, 422, raise_to=1600)


# Who may, and what a press says.


def test_only_a_sysadmin_changes_the_servers(conn, planner, client):
    for body in ({"add": 1}, {"now": True}, {"limit": 900}, {"raise_to": 900}):
        assert client.post("/v1/costs/scale/servers", json=body, headers=USER).status_code == 403
    assert asks(conn) == [] and _saved(conn)["autoscale"] is True


@pytest.mark.parametrize(
    "body",
    [{}, {"add": 1, "remove": ONE}, {"limit": 0, "raise_to": 0}, {"add": 0}, {"now": False}, {"machine_type": SMALL}],
)
def test_a_press_says_one_thing(conn, planner, client, body):
    assert client.post("/v1/costs/scale/servers", json=body).status_code == 422
    assert asks(conn) == []


def test_without_its_own_repo_or_the_key_muxxy_says_what_is_missing(conn, planner, client, monkeypatch):
    with monkeypatch.context() as unknown:
        unknown.setattr(restart, "own_repo", lambda: ("", "Muxxy's own repo is not known. Run Muxxy from a clone"))
        assert "own repo is not known" in _refused(client, 409, add=1)
    monkeypatch.setattr(clients, "has_servers_key", lambda: False)
    assert "deploy/README.md" in _refused(client, 409, add=1)
    assert asks(conn) == [] and _saved(conn)["autoscale"] is True


def test_the_routes_that_resized_the_main_server_are_gone(client):
    for path in ("restart", "move-now", "try-again"):
        assert client.post(f"/v1/costs/scale/{path}", json={"machine_type": SMALL}).status_code in (403, 404)
