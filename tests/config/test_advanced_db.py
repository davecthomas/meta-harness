"""The Advanced settings in the database: seeded from the task policy, saved and checked across kinds, served with
their defaults, read by the services, and given the sizes a release ships."""

import copy
import dataclasses
import json
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import db, display, fallback, migrations
from meta_harness import said as plain_words
from meta_harness.config import advanced, kinds, store
from meta_harness.config import api as config_api
from meta_harness.run_service import routing
from meta_harness.run_service.paths import REPO_ROOT

pytestmark = pytest.mark.db

REPOS = json.loads((REPO_ROOT / "config" / "repos.example.json").read_text())
POLICY = json.loads((REPO_ROOT / "config" / "task_policy.json").read_text())


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Each test starts with no versions, reads the database, and has no setting fallen back."""
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE config.active, config.config_version")
    monkeypatch.setitem(
        kinds.KINDS, "repos", dataclasses.replace(kinds.KINDS["repos"], seed=lambda: copy.deepcopy(REPOS))
    )
    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    monkeypatch.setattr(advanced, "_LEFT_OUT", set())
    store._cache.clear()
    routing._versioned_router.cache_clear()
    yield
    store._cache.clear()


class Events:
    def __init__(self):
        self.events = []

    def emit(self, event_type, payload=None, **fields):
        self.events.append((event_type, payload or {}, fields))
        return "id"


@pytest.fixture
def client():
    app = FastAPI()
    plain_words.install_scrubber(app)
    app.state.pool = db.pool()
    app.include_router(config_api.router(lambda: app.state.pool, lambda: "op@example.com", Events()))
    with TestClient(app) as test_client:
        yield test_client
    app.state.pool.close()


def test_one_setting_is_saved_by_itself_and_the_sizes_that_are_gone_leave_the_document(client):
    """Raise the limit, and a server added by hand, change one setting each (advanced.put)."""
    saved = {"autoscale": True, "step_up_turns": 40, "autoscale_ceiling": "n2-highmem-48", "autoscale_floor": None}
    with db.connect(autocommit=True) as conn:
        store.active(conn, "advanced")
        store._insert(conn, "advanced", saved, "ada", "", "edit", None)
        put = advanced.put(conn, {"added_servers_month_usd": 600}, "bo", "why")
        assert put and put["document"] == {"autoscale": True, "step_up_turns": 40, "added_servers_month_usd": 600}
        assert (put["edited_by"], put["note"]) == ("bo", "why")
        assert advanced.put(conn, {"added_servers_month_usd": 600}, "bo", "again") is None
        off = advanced.turn_off_autoscale(conn, "bo", "a server by hand")
        assert off and off["document"]["autoscale"] is False
        assert advanced.turn_off_autoscale(conn, "bo", "again") is None
    # The console's save of the page that still held them drops them too, and one by hand that names them is taken.
    assert client.put("/v1/config/advanced", json={"document": saved}).status_code == 200


def test_on_a_fresh_database_the_first_save_seeds_every_kind_without_waiting(client):
    """The task policy's save seeds Advanced inside it, which reads the task policy with settled_document: a read
    that took the seed's lock would wait on the save's own uncommitted seed for good."""
    policy = {**POLICY, "max_parallel": 3}
    saved = client.put("/v1/config/task_policy", json={"document": policy})
    assert saved.status_code == 200, saved.text
    seeded = client.get("/v1/config/advanced").json()
    assert (seeded["version"], seeded["origin"]) == (1, "seed")
    assert seeded["document"]["max_usd_by_size"] == POLICY["max_usd_by_size"]
    assert set(seeded["document"]) <= set(advanced.MOVED), "only what moved, from the stored kinds"


def test_on_a_fresh_database_a_first_save_refused_for_its_amounts_answers_at_once(client, monkeypatch):
    """The task policy's check names the Advanced size limits in dollars, with display.py, while the save holds its
    uncommitted seed of Advanced. display.py reads its settings settled, so the save answers at once: the usual read
    would ask a second connection for Advanced, which waits on that seed for good."""
    monkeypatch.setattr(display, "_held", None)
    refused = client.put("/v1/config/task_policy", json={"document": {**POLICY, "max_task_usd": "30.00"}})
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["reasons"] == [
        "max_task_usd is $30.00, below the $50.00 spend limit of a large task on the Advanced tab. Lower Task spend "
        "limit by size there first, or keep max_task_usd at $50.00 or more"
    ]


def test_the_seed_copies_the_stored_task_policys_limits_by_size():
    with db.connect(autocommit=True) as conn:
        policy = {**POLICY, "max_usd_by_size": {"small": "4.00", "medium": "9.00", "large": "30.00"}}
        store._insert(conn, "task_policy", policy, "op@example.com", "limits of our own", "edit", None)
        seeded = store.active(conn, "advanced")
    assert seeded["document"]["max_usd_by_size"] == {"small": "4.00", "medium": "9.00", "large": "30.00"}
    assert advanced.value("max_usd_by_size") == {
        "small": Decimal("4.00"),
        "medium": Decimal("9.00"),
        "large": Decimal("30.00"),
    }


def test_the_seed_holds_a_stored_size_above_the_ceiling_to_it(caplog):
    with db.connect(autocommit=True) as conn:
        policy = {**POLICY, "max_task_usd": "30", "max_usd_by_size": {"small": "4.00", "large": "40.00"}}
        store._insert(conn, "task_policy", policy, "op@example.com", "an old limit above the ceiling", "edit", None)
        with caplog.at_level("WARNING", logger="meta_harness.settings"):
            seeded = store.active(conn, "advanced")
    # A task's limit was always held to the ceiling, so the seed keeps the size there rather than dropping it.
    assert seeded["document"]["max_usd_by_size"] == {"small": "4.00", "large": "30.00"}
    assert "nearest value their check takes" in caplog.text and "max_usd_by_size" in caplog.text
    assert advanced.value("max_usd_by_size") == {"small": Decimal("4.00"), "large": Decimal("30.00")}


def test_a_save_refuses_a_size_limit_above_the_most_one_task_may_spend_and_the_reverse(client):
    advanced_document = client.get("/v1/config/advanced").json()["document"]
    above = {**advanced_document, "max_usd_by_size": {**advanced_document["max_usd_by_size"], "large": "150.00"}}
    refused = client.put("/v1/config/advanced", json={"document": above})
    assert refused.status_code == 422
    assert refused.json()["detail"]["reasons"] == [
        "max_usd_by_size.large is $150.00, above $100.00, the most one task may spend. Lower it, or raise Most one "
        "task may spend on Configuration, Task policy first"
    ]

    policy = client.get("/v1/config/task_policy").json()["document"]
    lowered = client.put("/v1/config/task_policy", json={"document": {**policy, "max_task_usd": "30.00"}})
    assert lowered.status_code == 422
    assert lowered.json()["detail"]["reasons"] == [
        "max_task_usd is $30.00, below the $50.00 spend limit of a large task on the Advanced tab. Lower Task spend "
        "limit by size there first, or keep max_task_usd at $50.00 or more"
    ]

    # Raise the ceiling first, and the size limit saves.
    assert (
        client.put("/v1/config/task_policy", json={"document": {**policy, "max_task_usd": "200.00"}}).status_code == 200
    )
    assert client.put("/v1/config/advanced", json={"document": above}).status_code == 200
    # The limit with no size is held to the ceiling, never refused for passing it.
    no_size = {**above, "default_task_usd": "500.00"}
    assert client.put("/v1/config/advanced", json={"document": no_size}).status_code == 200
    assert advanced.value("default_task_usd") == Decimal("500.00")
    assert advanced.no_size_limit() == Decimal("200.00")


def test_the_configuration_list_serves_each_advanced_default_and_range(client):
    served = client.get("/v1/config").json()["advanced"]
    assert served["default_task_usd"]["default"] == "10.00" and served["default_task_usd"]["most"] == "1000.00"
    assert served["max_usd_by_size"]["most"] == "100.00"
    assert served["max_usd_by_size"]["default"] == {"small": "10.00", "medium": "10.00", "large": "10.00"}

    policy = client.get("/v1/config/task_policy").json()["document"]
    client.put("/v1/config/task_policy", json={"document": {**policy, "max_task_usd": "250.00"}})
    document = client.get("/v1/config/advanced").json()["document"]
    client.put("/v1/config/advanced", json={"document": {**document, "default_task_usd": "20.00"}})
    served = client.get("/v1/config").json()["advanced"]
    assert served["max_usd_by_size"]["most"] == "250.00"
    assert served["max_usd_by_size"]["default"]["small"] == "20.00"


def test_the_configuration_list_serves_what_a_profile_or_a_repo_gets_as_the_deployment(client):
    """Database beside every run for a profile that leaves `services` out, and each repo's File headers and theme
    labels from the files and the Advanced settings, for an entry that leaves its own out."""
    document = client.get("/v1/config/advanced").json()["document"]
    client.put("/v1/config/advanced", json={"document": {**document, "sandbox_services": False, "file_headers": False}})
    names = list(client.get("/v1/config/repos").json()["document"]["repos"])

    deployment = client.get("/v1/config").json()["as_deployment"]

    assert deployment["sandbox_services"] is False
    assert set(deployment["repos"]) == {name.lower() for name in names}
    for each in deployment["repos"].values():
        assert each["file_headers"] is False and isinstance(each["themes"], list)
        assert isinstance(each["default_theme"], str)


def test_a_saved_value_reaches_the_readers_on_their_next_use(client):
    assert advanced.value("default_task_usd") == Decimal("10.00")
    document = client.get("/v1/config/advanced").json()["document"]
    sizes = {"small": "6.00", "medium": "12.00"}
    saved = client.put(
        "/v1/config/advanced", json={"document": {**document, "max_usd_by_size": sizes, "default_task_usd": "7.50"}}
    )
    assert saved.status_code == 200, saved.text
    assert advanced.value("default_task_usd") == Decimal("7.50")
    assert store.max_usd_for_size("small") == "6.00"
    assert store.max_usd_for_size("large") is None, "the size left out takes the limit with no size"


def test_the_locale_and_time_zone_a_sysadmin_saves_are_what_everyone_reads_and_writes_in(client, monkeypatch):
    from meta_harness import display

    monkeypatch.setattr(display, "_held", None)
    assert client.get("/v1/display", headers={"X-MH-Role": "operator"}).json() == {
        "locale": "en-US",
        "time_zone": "America/Chicago",
    }
    served = client.get("/v1/config").json()["advanced"]
    assert "de-DE" in served["locale"]["choices"] and "Europe/Berlin" in served["time_zone"]["choices"]
    refused = client.put("/v1/config/advanced", json={"document": {"locale": "de_DE"}})
    assert refused.status_code == 422 and "locale must be a value from its list" in refused.text

    document = client.get("/v1/config/advanced").json()["document"]
    saved = client.put(
        "/v1/config/advanced", json={"document": {**document, "locale": "de-DE", "time_zone": "Europe/Berlin"}}
    )
    assert saved.status_code == 200, saved.text
    assert client.get("/v1/display", headers={"X-MH-Role": "operator"}).json() == {
        "locale": "de-DE",
        "time_zone": "Europe/Berlin",
    }
    monkeypatch.setattr(display, "_held", None)
    assert display.money(1234.5) == "1.234,50\xa0$"


def test_a_stored_value_the_check_refuses_falls_back_until_a_save_fixes_it(client):
    with db.connect(autocommit=True) as conn:
        store.active(conn, "advanced")
        store._insert(conn, "advanced", {"default_task_usd": "-3"}, "op@example.com", "written by hand", "edit", None)
    advanced.check_settings()
    assert fallback.DEFAULTED["advanced.default_task_usd"]["default"] == "$10.00"
    assert advanced.no_size_limit() == Decimal("10.00")

    saved = client.put("/v1/config/advanced", json={"document": {"default_task_usd": "11.00"}})
    assert saved.status_code == 200, saved.text
    assert advanced.value("default_task_usd") == Decimal("11.00")
    assert fallback.DEFAULTED == {}


def test_a_release_adds_a_shipped_size_neither_advanced_nor_the_task_policy_ever_held(monkeypatch):
    with db.connect(autocommit=True) as conn:
        policy = {**POLICY, "max_usd_by_size": {"small": "10.00", "medium": "25.00"}}
        store._insert(conn, "task_policy", policy, "op@example.com", "no large limit", "edit", None)
        assert store.active(conn, "advanced")["document"]["max_usd_by_size"] == {"small": "10.00", "medium": "25.00"}

        saved = store.add_shipped(conn)

        assert [(s["kind"], s["note"]) for s in saved] == [("advanced", "added from the shipped file: large")]
        assert store.active(conn, "advanced")["document"]["max_usd_by_size"] == POLICY["max_usd_by_size"] | {
            "small": "10.00",
            "medium": "25.00",
        }
        assert store.add_shipped(conn) == [], "a second start adds nothing"


def test_a_size_the_task_policy_once_held_is_not_added_back_to_advanced():
    """A sysadmin who removed a size from the task policy meant to: its move to Advanced does not bring it back."""
    with db.connect(autocommit=True) as conn:
        store.active(conn, "task_policy")
        policy = {**POLICY, "max_usd_by_size": {"small": "10.00", "medium": "25.00"}}
        store._insert(conn, "task_policy", policy, "op@example.com", "large tasks take the default", "edit", None)
        store.active(conn, "advanced")

        assert store.add_shipped(conn) == []
        assert "large" not in store.active(conn, "advanced")["document"]["max_usd_by_size"]


def test_settings_that_moved_after_the_seed_are_copied_once_from_the_kinds_they_were_in(caplog):
    """A deployment seeded Advanced when only the size limits had moved. The settings that moved later reach it at
    the next planner start, with each value the sysadmin set, and never again once any version held them."""
    planning = {**kinds.KINDS["planning"].seed(), "max_split_parts": 5}
    planning["narratives"] = {**(planning.get("narratives") or {}), "enabled": False}
    policy = {**POLICY, "failed_run_days": 120, "closed_run_days": 3}
    with db.connect(autocommit=True) as conn:
        store._insert(conn, "task_policy", policy, "op@example.com", "our run days", "edit", None)
        store._insert(conn, "planning", planning, "op@example.com", "our planning", "edit", None)
        store._insert(conn, "advanced", {"max_usd_by_size": POLICY["max_usd_by_size"]}, "seed", "", "seed", None)
        with caplog.at_level("WARNING", logger="meta_harness.settings"):
            [saved] = advanced.add_moved(conn)
        assert saved["origin"] == "shipped" and saved["note"].startswith(advanced.COPIED_NOTE)
        assert advanced.add_moved(conn) == []
    store._cache.clear()
    assert advanced.value("max_split_parts") == 5
    assert advanced.value("narratives_enabled") is False
    assert advanced.value("closed_run_days") == 3
    # The old check took any number of days; Advanced takes at most 90, so 120 is held there, not dropped to 7.
    assert advanced.value("failed_run_days") == 90
    assert "as 90, the nearest value their check takes" in caplog.text
    assert advanced.value("max_usd_by_size") == {size: Decimal(v) for size, v in POLICY["max_usd_by_size"].items()}

    # A sysadmin empties a copied field: the next start leaves it at the default.
    with db.connect(autocommit=True) as conn:
        document = {k: v for k, v in store.active(conn, "advanced")["document"].items() if k != "max_split_parts"}
        store._insert(conn, "advanced", document, "op@example.com", "back to the default", "edit", None)
        assert advanced.add_moved(conn) == []
    store._cache.clear()
    assert advanced.value("max_split_parts") == advanced.SETTINGS["max_split_parts"].default()


def test_display_reads_its_settings_at_once_inside_a_transaction_that_holds_the_advanced_seed(monkeypatch):
    """A value written inside a transaction that has just seeded the Advanced kind on a fresh database, such as a
    save's reasons or a task's, reads the display settings at once: display.py reads them settled, with no seed and
    no lock. The usual read would seed the kind again on a second connection and wait on this one's lock for good."""
    import threading

    from meta_harness import display

    monkeypatch.setattr(display, "_held", None)
    read: list[tuple[str, str]] = []
    with db.connect() as conn:
        with conn.transaction():
            store.active(conn, advanced.KIND)
            reader = threading.Thread(target=lambda: read.append(display.settings()), daemon=True)
            reader.start()
            reader.join(timeout=10)
    assert read == [(display.DEFAULT_LOCALE, display.DEFAULT_TIME_ZONE)]
