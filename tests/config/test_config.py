"""Configuration versions: seeded from the files, checked like the services check them, rolled back, read by the worker."""

import copy
import dataclasses
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import said as plain_words
from meta_harness import auth, db, inbound, migrations
from meta_harness.config import api as config_api
from meta_harness.config import ai_models, catalog, kinds, store
from meta_harness.run_service import routing
from meta_harness.run_service.paths import REPO_ROOT

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("model_catalog")]

TIERS = json.loads((REPO_ROOT / "config" / "models.json").read_text())["router"]
PROFILES = json.loads((REPO_ROOT / "config" / "harness_profiles.json").read_text())
REPOS = json.loads((REPO_ROOT / "config" / "repos.example.json").read_text())


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Each test starts with no versions, and seeds from the shipped files."""
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE config.active, config.config_version")
    monkeypatch.setitem(
        kinds.KINDS, "repos", dataclasses.replace(kinds.KINDS["repos"], seed=lambda: copy.deepcopy(REPOS))
    )
    store._cache.clear()
    routing._versioned_router.cache_clear()
    yield


class Events:
    def __init__(self):
        self.events = []

    def emit(self, event_type, payload=None, **fields):
        self.events.append((event_type, payload or {}, fields))
        return "id"


@pytest.fixture
def client():
    events = Events()
    # Held to the access table, as every service's app is.
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    plain_words.install_scrubber(app)  # as every service does, so an error is text a person reads
    app.state.pool = db.pool()
    app.include_router(config_api.router(lambda: app.state.pool, lambda: "op@example.com", events))
    with TestClient(app) as test_client:
        test_client.events = events
        yield test_client
    app.state.pool.close()


def test_every_kind_is_seeded_from_its_file_on_first_read(client):
    listed = client.get("/v1/config").json()["kinds"]

    # The order a goal runs, which is the order of the console's tabs (tests/config/test_kind_order.py).
    assert [k["kind"] for k in listed] == [
        "trackers",
        "repos",
        "planning",
        "task_policy",
        "tiers",
        "ai_models",
        "profiles",
        "skills",
        "system_health",
        "trust",
        "machine_prices",
        "other_harnesses",
        "advanced",
    ]
    assert all(k["version"] == 1 and k["edited_by"] == "seed" for k in listed)
    assert client.get("/v1/config/tiers").json()["document"] == TIERS
    assert client.get("/v1/config/profiles").json()["document"] == PROFILES


def test_the_planning_configuration_is_seeded_edited_and_checked_against_the_profiles(client):
    seeded = client.get("/v1/config/planning").json()
    assert seeded["version"] == 1 and seeded["document"]["goals"] == "all"

    edited = {**seeded["document"], "goals": "from_description", "track_new_tasks": False, "max_usd": "5.00"}
    saved = client.put("/v1/config/planning", json={"document": edited, "note": "plan only from descriptions"})
    assert saved.status_code == 200, saved.text
    assert client.get("/v1/config/planning").json()["document"]["track_new_tasks"] is False

    # A planning run records its plan with create_issue: a profile without it, or one that does not exist, is refused.
    for candidate, said in (
        ("harness:pi-lean/claude:claude-opus-5-5", "has no create_issue tool"),
        ("harness:pi-none/claude:x", "which does not exist"),
    ):
        refused = client.put("/v1/config/planning", json={"document": {**edited, "candidate": candidate}})
        assert refused.status_code == 422 and said in refused.json()["detail"]["reasons"][0]


def test_a_saved_edit_becomes_the_next_active_version_with_an_audit_event(client):
    edited = copy.deepcopy(PROFILES)
    edited["profiles"]["pi-lean"]["max_turns"] = 120

    saved = client.put("/v1/config/profiles", json={"document": edited, "note": "more turns"})

    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 2
    assert client.get("/v1/config/profiles").json()["document"]["profiles"]["pi-lean"]["max_turns"] == 120
    assert [v["version"] for v in client.get("/v1/config/profiles/versions").json()["versions"]] == [2, 1]
    event_type, payload, fields = client.events.events[-1]
    assert (event_type, payload["kind"], payload["version"], fields["actor"]) == (
        "config_changed",
        "profiles",
        2,
        "op@example.com",
    )


@pytest.mark.parametrize(
    ("kind", "change", "reason"),
    [
        ("tiers", lambda d: d.update(default_tier=None), "default_tier is required"),
        ("tiers", lambda d: d["tiers"][0]["models"].append("claude:claude-sonnet-5"), "is not harness:<profile>"),
        ("tiers", lambda d: d["tiers"][0]["models"].append("harness:pi-ghost/claude:x"), "pi-ghost"),
        ("tiers", lambda d: d["tiers"][0].update(thinking="extreme"), "thinking"),
        ("profiles", lambda d: d["profiles"].pop("pi-lean"), "still uses the profile pi-lean"),
        ("profiles", lambda d: d["profiles"]["pi-lean"].update(tools=["read", "teleport"]), "unknown tools teleport"),
        ("profiles", lambda d: d["profiles"]["pi-lean"].update(max_minutes=0), "max_minutes"),
        ("repos", lambda d: d["repos"].update({"not-a-repo": {}}), "owner/name"),
    ],
)
def test_a_document_the_service_would_refuse_is_refused_with_its_reasons(client, kind, change, reason):
    document = copy.deepcopy(client.get(f"/v1/config/{kind}").json()["document"])
    change(document)

    refused = client.put(f"/v1/config/{kind}", json={"document": document})

    assert refused.status_code == 422
    assert any(reason in r for r in refused.json()["detail"]["reasons"]), refused.json()
    assert client.get(f"/v1/config/{kind}").json()["version"] == 1


def test_the_system_health_settings_are_seeded_for_the_deployment_saved_and_checked(client, monkeypatch):
    # Read from the database, as in production: the first version is fitted to the saved trackers.
    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    # A first save of another kind seeds every kind it is checked against, this one too, and does not wait on
    # its own seeds.
    planning = client.get("/v1/config/planning").json()["document"]
    assert client.put("/v1/config/planning", json={"document": {**planning, "max_usd": "4.00"}}).status_code == 200
    seeded = client.get("/v1/config/system_health").json()
    assert seeded["version"] == 1 and seeded["edited_by"] == "seed"
    document = seeded["document"]
    # The shipped trackers set up GitHub alone. The repo is not a setting: a fix goes to Muxxy's own.
    assert (document["tracker"], document["project"]) == ("github", "")
    # Nor are what the self-healing goal sets for itself: when to start a fix, its level and its monthly budget.
    assert "repo" not in document and not {"auto_start", "level", "monthly_budget"} & set(document)

    saved = client.put("/v1/config/system_health", json={"document": {**document, "assignee": "octocat"}})
    assert saved.status_code == 200, saved.text
    from meta_harness.health import settings

    assert settings.current().assignee == "octocat"

    # A key the kind no longer has is ignored, even a value it would once have refused; a bad setting is refused.
    old = {
        **document, "assignee": "octocat", "autonomy": "yolo", "goal_budget": "500.00", "repo": "o/gone",
        "auto_start": "all", "level": "turbo", "monthly_budget": "0",
    }  # fmt: skip
    assert client.put("/v1/config/system_health", json={"document": old}).status_code == 200
    refused = client.put("/v1/config/system_health", json={"document": {**document, "file_issues": "never"}})
    assert refused.status_code == 422
    assert [r.split(" ")[0] for r in refused.json()["detail"]["reasons"]] == ["file_issues"]


def test_rollback_makes_an_earlier_document_active_as_a_new_version(client):
    edited = copy.deepcopy(PROFILES)
    edited["profiles"]["pi-careful"]["max_minutes"] = 90
    client.put("/v1/config/profiles", json={"document": edited})

    rolled = client.post("/v1/config/profiles/rollback", json={"version": 1})

    assert rolled.status_code == 200, rolled.text
    assert (rolled.json()["version"], rolled.json()["rolled_back_from"], rolled.json()["origin"]) == (3, 1, "rollback")
    assert client.get("/v1/config/profiles").json()["document"] == PROFILES
    assert client.post("/v1/config/profiles/rollback", json={"version": 99}).status_code == 404


def test_an_unknown_kind_is_404(client):
    assert client.get("/v1/config/secrets").status_code == 404


def test_the_worker_routes_with_the_active_versions_when_the_source_is_the_database(client, monkeypatch):
    monkeypatch.setenv(store.SOURCE_ENV, "db")
    profiles = copy.deepcopy(PROFILES)
    profiles["profiles"]["pi-swift"] = copy.deepcopy(profiles["profiles"]["pi-lean"])
    assert client.put("/v1/config/profiles", json={"document": profiles}).status_code == 200
    # The router a service reads is the models document's: the tiers kind is where it came from.
    models = client.get("/v1/config/ai_models").json()["document"]
    # A tier on Claude alone: the other tiers too, so no user with one provider's key is left without one.
    for tier in models["router"]["tiers"]:
        tier["models"] = [m for m in tier["models"] if "/claude:" in m]
    models["router"]["tiers"][0]["models"] = ["harness:pi-swift/claude:claude-sonnet-5-6"]
    models["allowed"].append("claude:claude-sonnet-5-6")
    saved = client.put("/v1/config/ai_models", json={"document": models})
    assert saved.status_code == 200, saved.text

    lines = routing.validate()

    assert lines[0] == "tier easy: harness:pi-swift/claude:claude-sonnet-5-6, thinking medium"
    assert routing.candidate("harness", "pi-swift/claude:claude-sonnet-5-6").profile["max_turns"] == 80


def test_the_worker_reads_the_files_by_default(monkeypatch):
    monkeypatch.delenv(store.SOURCE_ENV, raising=False)

    assert routing.profiles() == PROFILES["profiles"]


# --- What the shipped files add -----------------------------------------------------------------------


def _ship_profiles_without(monkeypatch, name: str) -> None:
    """Seed as if the deployment first ran code that did not have profile `name` yet."""
    older = copy.deepcopy(PROFILES)
    del older["profiles"][name]
    monkeypatch.setitem(
        kinds.KINDS, "profiles", dataclasses.replace(kinds.KINDS["profiles"], seed=lambda: copy.deepcopy(older))
    )


def _ship_profiles(monkeypatch, document: dict) -> None:
    monkeypatch.setitem(
        kinds.KINDS, "profiles", dataclasses.replace(kinds.KINDS["profiles"], seed=lambda: copy.deepcopy(document))
    )


def test_the_task_policys_merge_wait_is_whole_minutes_or_left_out(monkeypatch):
    monkeypatch.setenv("MH_MAX_SANDBOXES", "8")
    policy = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
    assert kinds.check_task_policy(policy) == []
    assert kinds.check_task_policy({**policy, "merge_wait_minutes": 0}) == []
    assert kinds.check_task_policy({**policy, "merge_wait_minutes": 90}) == []
    held = {**policy, "review": {**policy["review"], "hold_minutes": 15}}
    assert kinds.check_task_policy(held) == []
    assert kinds.check_task_policy({**policy, "review": {**policy["review"], "hold_minutes": -5}}) == [
        "review.hold_minutes must be a whole number of minutes, 0 or more (0: fix runs start at once)"
    ]
    # Moved to the Advanced settings, which hold its range: the old key keeps only its type.
    assert kinds.check_task_policy({**policy, "merge_wait_minutes": -1}) == []
    for bad in (1.5, "60", True):
        assert kinds.check_task_policy({**policy, "merge_wait_minutes": bad}) == [
            "merge_wait_minutes must be a whole number of minutes (0: the default branch is not repaired)"
        ]


def test_the_planning_profile_can_draft_issues_and_read_but_never_write():
    profiles = json.loads((REPO_ROOT / "config" / "harness_profiles.json").read_text())
    plan = profiles["profiles"]["pi-plan"]

    assert "create_issue" in plan["tools"]
    assert not {"write", "edit", "submit_review"} & set(plan["tools"])
    # Its bash names only programs that read: nothing that writes a file, installs, or runs the repo's code.
    writers = {
        "sed",
        "awk",
        "tee",
        "cp",
        "mv",
        "rm",
        "mkdir",
        "touch",
        "chmod",
        "python",
        "python3",
        "node",
        "npm",
        "uv",
        "make",
    }
    assert not writers & set(plan["bash_allow"])
    assert {"ls", "cat", "grep", "find", "git"} <= set(plan["bash_allow"])
    assert kinds.check_profiles(profiles, {"skills": kinds.KINDS["skills"].seed()}) == []
    assert "create_issue" in kinds.KNOWN_TOOLS


def test_the_run_activity_forwards_a_planning_runs_drafts():
    from meta_harness.events import types

    assert "issue_drafted" in types.HARNESS_EVENT_TYPES
    assert any(t.name == "issue_drafted" and t.schema_version == 1 for t in types.REGISTRY)


def test_a_profile_shipped_after_the_first_seed_is_added_as_a_new_version(monkeypatch):
    _ship_profiles_without(monkeypatch, "pi-review")
    with db.connect(autocommit=True) as conn:
        first = store.active(conn, "profiles")
        assert "pi-review" not in first["document"]["profiles"]
        _ship_profiles(monkeypatch, PROFILES)

        saved = store.add_shipped(conn)

        assert [(s["kind"], s["origin"], s["edited_by"]) for s in saved] == [("profiles", "shipped", "meta-harness")]
        assert saved[0]["note"] == "added from the shipped file: pi-review"
        now = store.active(conn, "profiles")
        assert now["version"] == first["version"] + 1
        assert now["document"]["profiles"]["pi-review"] == PROFILES["profiles"]["pi-review"]
        assert set(now["document"]["profiles"]) == set(PROFILES["profiles"])
        assert store.add_shipped(conn) == [], "a second start adds nothing"


def _seeded_with(conn, limits: dict) -> None:
    """Makes the task policy's first stored version hold these limits by size, as a deployment seeded when they
    shipped does, with no raise recorded yet."""
    store.active(conn, "task_policy")
    conn.execute(
        "DELETE FROM config.config_version WHERE kind = 'task_policy' AND note LIKE %s",
        (store.SIZE_LIMITS_RAISED + "%",),
    )
    conn.execute(
        "UPDATE config.config_version SET document = jsonb_set(document, '{max_usd_by_size}', %s) WHERE kind = "
        "'task_policy' AND version = (SELECT min(version) FROM config.config_version WHERE kind = 'task_policy')",
        (Jsonb(limits),),
    )


def test_a_size_limit_still_at_the_earlier_shipped_one_is_raised_once_and_a_chosen_one_stays():
    """A deployment's stored task policy keeps its limits when the shipped file changes. On 2026-12-05 a medium
    task's $8.00 was the limit a task waited six hours at."""
    with db.connect(autocommit=True) as conn:
        _seeded_with(conn, {"small": "3.00", "medium": "8.00", "large": "20.00"})
        policy = copy.deepcopy(store.active(conn, "task_policy")["document"])
        policy["max_usd_by_size"] = {"small": "3.00", "medium": "8", "large": "12.00"}
        store.save(conn, "task_policy", policy, "op@example.com", "as it shipped, with a large limit of our own")

        [saved] = store.raise_shipped_size_limits(conn)

        assert (saved["origin"], saved["edited_by"]) == ("shipped", "meta-harness")
        assert saved["note"].endswith("medium to $25.00, small to $10.00")
        now = store.active(conn, "task_policy")["document"]["max_usd_by_size"]
        assert now == {"small": "10.00", "medium": "25.00", "large": "12.00"}

        # A sysadmin who sets one back means it: the raise ran once.
        back = copy.deepcopy(store.active(conn, "task_policy")["document"])
        back["max_usd_by_size"]["medium"] = "8.00"
        store.save(conn, "task_policy", back, "op@example.com", "medium tasks stay small here")
        assert store.raise_shipped_size_limits(conn) == []
        assert store.active(conn, "task_policy")["document"]["max_usd_by_size"]["medium"] == "8.00"


def test_a_deployment_seeded_with_other_limits_keeps_a_limit_set_to_the_earlier_shipped_one():
    """Nothing was raised there, so nothing marks the raise as done: a limit a sysadmin sets to $8.00 later is
    their choice, and stays."""
    with db.connect(autocommit=True) as conn:
        _seeded_with(conn, {"small": "10.00", "medium": "25.00", "large": "50.00"})
        chosen = copy.deepcopy(store.active(conn, "task_policy")["document"])
        chosen["max_usd_by_size"]["medium"] = "8.00"
        store.save(conn, "task_policy", chosen, "op@example.com", "medium tasks stay small here")

        assert store.raise_shipped_size_limits(conn) == []
        assert store.active(conn, "task_policy")["document"]["max_usd_by_size"]["medium"] == "8.00"


def test_an_operator_change_is_kept_and_a_removed_profile_stays_removed(monkeypatch):
    with db.connect(autocommit=True) as conn:
        seeded = store.active(conn, "profiles")["document"]
        # A profile can go once no job runs on it: the reviews move to another profile with the review tool.
        spare = copy.deepcopy(seeded)
        spare["profiles"]["pi-second-look"] = copy.deepcopy(spare["profiles"]["pi-review"])
        store.save(conn, "profiles", spare, "op@example.com", "another review profile")
        models = copy.deepcopy(store.active(conn, "ai_models")["document"])
        for job in ("plan_review", "pr_review"):
            models["jobs"][job]["profile"] = "pi-second-look"
        store.save(conn, "ai_models", models, "op@example.com", "reviews on the new profile")
        edited = copy.deepcopy(spare)
        del edited["profiles"]["pi-review"]
        edited["profiles"]["pi-lean"]["max_turns"] = 12
        store.save(conn, "profiles", edited, "op@example.com", "no reviews here")

        assert store.add_shipped(conn) == []

        now = store.active(conn, "profiles")["document"]["profiles"]
        assert "pi-review" not in now and now["pi-lean"]["max_turns"] == 12


def test_a_shipped_profile_the_check_would_refuse_is_not_added(monkeypatch):
    with db.connect(autocommit=True) as conn:
        before = store.active(conn, "profiles")
        broken = copy.deepcopy(PROFILES)
        broken["profiles"]["pi-broken"] = {"tools": ["teleport"], "max_turns": 5, "max_minutes": 5}
        _ship_profiles(monkeypatch, broken)

        assert store.add_shipped(conn) == []
        assert store.active(conn, "profiles")["version"] == before["version"]


def test_a_deploy_sets_a_locked_skill_to_its_shipped_files_and_leaves_the_others():
    from meta_harness.config import skills

    shipped = skills.seed_skills()["skills"]
    with db.connect(autocommit=True) as conn:
        assert store.sync_locked(conn) == [], "the seeded version already holds the shipped files"
        # A version from before the lock: the scanner changed, and a skill imported beside it.
        old = copy.deepcopy(shipped)
        old["no-ai-slop2"]["files"]["no-ai-slop-scan.py"] = "print('changed')"
        old["no-ai-slop2"]["source"] = {"kind": "shipped"}
        head = "---\nname: tidy-notes\ndescription: Tidy the notes.\n---\n"
        old["tidy-notes"] = {
            "description": "Tidy the notes.",
            "source": {"kind": "upload"},
            "files": {"SKILL.md": head},
        }
        store._insert(conn, "skills", {"skills": old}, "op@example.com", "before the lock", "edit", None)

        [saved] = store.sync_locked(conn)

        assert (saved["kind"], saved["origin"], saved["edited_by"]) == ("skills", "shipped", "meta-harness")
        assert saved["note"] == "locked skills set to the shipped files: no-ai-slop2"
        now = store.active(conn, "skills")["document"]["skills"]
        assert now["no-ai-slop2"] == shipped["no-ai-slop2"] and now["tidy-notes"] == old["tidy-notes"]
        assert store.sync_locked(conn) == [], "a second start changes nothing"

        with pytest.raises(store.ConfigError) as refused:
            store.save(conn, "skills", {"skills": old}, "op@example.com", "change the scanner")
        assert refused.value.reasons[0].startswith("no-ai-slop2 is locked and cannot be changed here")


def test_an_import_under_a_locked_skills_name_is_refused(client):
    files = {"SKILL.md": "---\nname: no-ai-slop2\ndescription: Another one.\n---\n"}
    response = client.post("/v1/config/skills/read", json={"files": files})
    assert response.status_code == 422
    assert response.json()["detail"].startswith("no-ai-slop2 is locked")


def test_the_planner_adds_shipped_profiles_at_startup_and_records_it(monkeypatch):
    from meta_harness.planner.service import add_shipped_configuration

    _ship_profiles_without(monkeypatch, "pi-review")
    with db.connect(autocommit=True) as conn:
        store.active(conn, "profiles")
    _ship_profiles(monkeypatch, PROFILES)
    events = Events()

    with db.pool() as pool:
        add_shipped_configuration(pool, events)

    assert [(t, p["kind"], p["origin"], f["actor"]) for t, p, f in events.events] == [
        ("config_changed", "profiles", "shipped", "meta-harness")
    ]


def test_a_tier_candidate_on_the_openai_engine_is_refused_with_the_engine_to_use(client):
    tiers = copy.deepcopy(TIERS)
    tiers["tiers"][1]["models"][1] = "harness:pi-careful/openai:gpt-6-sol"

    response = client.put("/v1/config/tiers", json={"document": tiers, "note": "chat completions"})

    assert response.status_code == 422
    assert any("name openai-responses" in reason for reason in response.json()["detail"]["reasons"])


def test_the_active_tiers_move_off_the_openai_engine_once_and_keep_everything_else(monkeypatch):
    old = copy.deepcopy(TIERS)
    old["tiers"][1]["models"][1] = "harness:pi-careful/openai:gpt-6-sol"
    monkeypatch.setitem(
        kinds.KINDS, "tiers", dataclasses.replace(kinds.KINDS["tiers"], seed=lambda: copy.deepcopy(old))
    )
    with db.connect(autocommit=True) as conn:
        first = store.active(conn, "tiers")

        saved = store.replace_engines(conn)

        assert [(s["origin"], s["edited_by"]) for s in saved] == [("shipped", "meta-harness")]
        assert (
            "harness:pi-careful/openai:gpt-6-sol to harness:pi-careful/openai-responses:gpt-6-sol" in saved[0]["note"]
        )
        now = store.active(conn, "tiers")
        assert now["version"] == first["version"] + 1
        assert now["document"]["tiers"][1]["models"][1] == "harness:pi-careful/openai-responses:gpt-6-sol"
        assert now["document"]["tiers"][0] == old["tiers"][0]
        assert store.replace_engines(conn) == [], "a second start changes nothing"


def test_a_deploy_takes_out_a_locked_skill_muxxy_no_longer_ships_and_no_other():
    """The check refuses every save of a document that holds one, an import of another skill included."""
    from meta_harness.config import skills

    def of(name: str, source: dict) -> dict:
        text = f"---\nname: {name}\ndescription: x\n---\n"
        return {"description": "x", "source": source, "files": {"SKILL.md": text}}

    locked = {"kind": "shipped", "locked": True}
    renamed = next(iter(skills.renamed()))
    with db.connect(autocommit=True) as conn:
        store.sync_locked(conn)
        held = copy.deepcopy(store.active(conn, "skills")["document"]["skills"])
        held |= {"chat-skeptic": of("chat-skeptic", locked), "adr-review": of("adr-review", locked)}
        held |= {"tidy-notes": of("tidy-notes", {"kind": "upload"}), renamed: of(renamed, locked)}
        store._insert(conn, "skills", {"skills": held}, "op@example.com", "the release before", "edit", None)
        with pytest.raises(store.ConfigError):
            store.save(conn, "skills", {"skills": held}, "op@example.com", "any save")

        [saved] = store.sync_locked(conn)

        assert (saved["kind"], saved["origin"], saved["edited_by"]) == ("skills", "shipped", "meta-harness")
        assert saved["note"] == "removed the locked skills Muxxy no longer ships: adr-review, chat-skeptic"
        now = store.active(conn, "skills")["document"]["skills"]
        assert now == {name: skill for name, skill in held.items() if name not in ("chat-skeptic", "adr-review")}, (
            "an imported skill stays, and so does a renamed one, which rename_skills moves"
        )
        assert store.sync_locked(conn) == [], "a second start changes nothing"
        store.save(conn, "skills", {"skills": now}, "op@example.com", "any save")


def test_a_renamed_skill_moves_every_profile_to_its_new_name_once_and_then_goes():
    from meta_harness.config import skills

    old, new = "architectural-coherence", "design-and-scope"
    assert skills.renamed() == {old: new}
    with db.connect(autocommit=True) as conn:
        store.sync_locked(conn)
        held = copy.deepcopy(store.active(conn, "skills")["document"])
        held["skills"][old] = {
            "description": "x",
            "source": {"kind": "shipped", "locked": True},
            "files": {"SKILL.md": f"---\nname: {old}\ndescription: x\n---\n"},
        }
        store.save(conn, "skills", held, "op@example.com", "the release before kept the old skill")
        profiles = copy.deepcopy(store.active(conn, "profiles")["document"])
        profiles["profiles"]["pi-lean"]["skills"] = ["no-ai-slop2", old]
        profiles["profiles"]["pi-review"]["skills"] = ["no-ai-slop2", old, new]
        store.save(conn, "profiles", profiles, "op@example.com", "the release before named it")

        saved = store.rename_skills(conn)

        assert [(s["kind"], s["origin"]) for s in saved] == [("profiles", "shipped"), ("skills", "shipped")]
        now = store.active(conn, "profiles")["document"]["profiles"]
        assert now["pi-lean"]["skills"] == ["no-ai-slop2", new], "the new name takes the old one's place"
        assert now["pi-review"]["skills"] == ["no-ai-slop2", new], "a profile with both keeps the new one once"
        assert old not in store.active(conn, "skills")["document"]["skills"]
        assert store.rename_skills(conn) == [], "a second start changes nothing"


def test_a_deployment_on_a_skills_old_name_starts_on_the_new_one_and_a_profile_an_operator_took_it_off_stays_off(
    monkeypatch,
):
    from meta_harness.config import skills

    old, new = "architectural-coherence", "design-and-scope"
    before = copy.deepcopy(PROFILES)
    for profile in before["profiles"].values():
        profile["skills"] = [old if name == new else name for name in profile.get("skills") or []]
    _ship_profiles(monkeypatch, before)
    with db.connect(autocommit=True) as conn:
        held = copy.deepcopy(store.active(conn, "skills")["document"])
        held["skills"].pop(new, None)
        held["skills"][old] = {
            "description": "x",
            "source": {"kind": "shipped", "locked": True},
            "files": {"SKILL.md": f"---\nname: {old}\ndescription: x\n---\n"},
        }
        conn.execute("UPDATE config.config_version SET document = %s WHERE kind = 'skills'", (Jsonb(held),))
        profiles = copy.deepcopy(store.active(conn, "profiles")["document"])
        assert profiles["profiles"]["pi-lean"]["skills"] == ["no-ai-slop2", "speak-simply", old], (
            "the release before named it"
        )
        profiles["profiles"]["pi-careful"]["skills"] = ["no-ai-slop2"]
        store.save(conn, "profiles", profiles, "op@example.com", "the old skill off pi-careful")
        _ship_profiles(monkeypatch, PROFILES)

        # The planner's startup steps, in order (planner/service.py add_shipped_configuration).
        store.sync_locked(conn)
        store.add_shipped_to_profiles(conn)
        store.rename_skills(conn)

        now = store.active(conn, "profiles")["document"]["profiles"]
        assert now["pi-lean"]["skills"] == ["no-ai-slop2", "speak-simply", new], "the new name in the old one's place"
        assert now["pi-careful"]["skills"] == ["no-ai-slop2"], "a profile an operator took the skill off stays off"
        stored = store.active(conn, "skills")["document"]["skills"]
        assert new in stored and old not in stored
        assert [s["name"] for s in skills.for_run(stored, ["no-ai-slop2", old])] == ["no-ai-slop2", new], (
            "a task routed before the rename keeps its profile, and loads the new skill"
        )


def test_profiles_stay_on_a_skills_old_name_while_the_stored_skills_lack_the_new_one(monkeypatch, caplog):
    from meta_harness.config import skills

    monkeypatch.setattr(skills, "renamed", lambda: {"no-ai-slop2": "a-skill-not-stored"})
    with db.connect(autocommit=True) as conn, caplog.at_level("ERROR", logger="meta_harness.settings"):
        assert store.rename_skills(conn) == []
        assert "no-ai-slop2" in store.active(conn, "skills")["document"]["skills"]
    assert "a-skill-not-stored" in caplog.text and "Skills page" in caplog.text


def test_the_model_catalog_offers_priced_chat_models_on_the_engines_a_harness_uses(client):
    names = {m["name"] for m in client.get("/v1/config/models").json()["models"]}
    assert "claude:claude-sonnet-5" in names and "openai-responses:gpt-6-sol" in names
    assert not any(n.startswith("openai:") for n in names), "OpenAI is reached through openai-responses"
    assert not any("embedding" in n or "/" in n.split(":", 1)[1] for n in names)


def test_the_task_policy_is_a_kind_whose_parallel_limit_the_vm_caps(client, monkeypatch):
    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")
    policy = client.get("/v1/config/task_policy").json()["document"]
    assert policy["max_parallel"] == 10
    assert (client.get("/v1/config").json()["max_sandboxes"], client.get("/v1/config").json()["servers"]) == (12, 1)
    # The spend ceilings' defaults and highest amounts, which the Task policy page's fields show.
    assert client.get("/v1/config").json()["spend_ceilings"] == {
        "max_goal_usd": {"default": "100.00", "most": "1000.00"},
        "max_task_usd": {"default": "100.00", "most": "1000.00"},
    }
    # No slots are kept for System health's goals: their tasks run in max_parallel's, as every task does.
    assert "default_system_parallel" not in client.get("/v1/config").json() and "system_parallel" not in policy

    too_many = {**policy, "max_parallel": 13}
    refused = client.put("/v1/config/task_policy", json={"document": too_many})
    assert refused.status_code == 422
    assert refused.json()["detail"]["reasons"] == [
        "max_parallel 13 is more than the 12 task sandboxes the server can run. Set it to 12 or fewer"
    ]

    gone = {**policy, "review": {**policy["review"], "reviewers": ["harness:pi-gone/claude:claude-opus-5-5"]}}
    reasons = client.put("/v1/config/task_policy", json={"document": gone}).json()["detail"]["reasons"]
    assert reasons == [
        "reviewer harness:pi-gone/claude:claude-opus-5-5 names the profile pi-gone, which does not exist. Pick a saved profile"
    ]

    assert client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 3}}).status_code == 200


def test_an_old_task_policy_that_keeps_slots_for_system_health_loads_and_every_slot_is_max_parallels(
    client, monkeypatch
):
    """system_parallel kept slots for System health's goals beside max_parallel. It is gone: a stored policy that
    names it loads, whatever its value, and max_parallel may take every sandbox the VM holds."""
    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")
    policy = client.get("/v1/config/task_policy").json()["document"]
    for old in (3, 2, 0, -1, 1.5, "2", True):
        assert kinds.check_task_policy({**policy, "max_parallel": 12, "system_parallel": old}) == [], old
    saved = client.put(
        "/v1/config/task_policy", json={"document": {**policy, "max_parallel": 12, "system_parallel": 2}}
    )
    assert saved.status_code == 200, saved.text
    assert store.max_parallel(report=True) == 12


def test_a_policy_the_vm_outgrew_runs_on_the_room_left_and_says_so_until_it_fits(client, monkeypatch, caplog):
    """The VM shrank under a saved policy: the scheduler keeps running, on the room the VM has, and lists the
    setting in what needs the operator until it fits, sending its report on each change. Other readers, such as the
    planner's `/v1/limits`, read the same number and record nothing."""
    from meta_harness import fallback

    sent = []
    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.setenv("MH_MAX_SANDBOXES", "14")
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: sent.append(dict(fallback.DEFAULTED)))
    policy = client.get("/v1/config/task_policy").json()["document"]
    client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 12}})
    assert store.max_parallel(report=True) == 12

    monkeypatch.setenv("MH_MAX_SANDBOXES", "10")
    assert store.max_parallel() == 10
    assert fallback.DEFAULTED == {} and sent == []
    assert store.max_parallel(report=True) == 10
    assert store.max_parallel(report=True) == 10
    assert fallback.DEFAULTED["task_policy.max_parallel"] == {
        "setting": "task_policy.max_parallel",
        "value": "12",
        "default": "10",
        "fix": "Set Task sandboxes at once in the task policy (Configuration) to 10 or fewer",
    }
    assert len(sent) == 1
    # With one server the line keeps its words, which System health knows the problem by.
    [said] = [r.getMessage() for r in caplog.records if r.name == store.log.name]
    assert said.startswith("the task policy asks for 12 tasks at once, more than the 10 this VM has room for")

    monkeypatch.setenv("MH_MAX_SANDBOXES", "1")
    assert store.max_parallel(report=True) == 1
    assert fallback.DEFAULTED["task_policy.max_parallel"]["fix"] == (
        "Set Task sandboxes at once in the task policy (Configuration) to 1 or fewer"
    )

    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")
    assert client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 10}}).status_code == 200
    assert store.max_parallel(report=True) == 10
    assert fallback.DEFAULTED == {} and sent[-1] == {} and len(sent) == 3


def _policies(conn) -> list[tuple[int, str]]:
    """The most task sandboxes at once of each saved task policy, oldest first, with who saved it."""
    return conn.execute(
        "SELECT (document->>'max_parallel')::int, edited_by FROM config.config_version WHERE kind = 'task_policy' "
        "ORDER BY version"
    ).fetchall()


def test_a_policy_that_allowed_every_task_sandbox_goes_on_doing_so_as_servers_come_and_go(client, monkeypatch, caplog):
    from datetime import UTC, datetime, timedelta

    from meta_harness import fallback
    from meta_harness.costs import machine
    from meta_harness.scheduler import servers

    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: None)
    policy = client.get("/v1/config/task_policy").json()["document"]
    client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 12}})
    with db.connect(autocommit=True) as conn:
        saved = store.follow_the_servers(conn, 12, 19)
        assert saved and (saved["document"]["max_parallel"], saved["edited_by"]) == (19, store.SHIPPED_BY)
        assert saved["note"] == ("the servers can now run 19 task sandboxes at once, and the policy allowed them all")
        assert store.follow_the_servers(conn, 19, 19) is None

        # A server is gone, and the pass has not recorded it yet. The policy still says what it held, and is no mistake.
        conn.execute("DELETE FROM costs.machine_size")
        main = machine.Size("e2-highmem-16", 12)
        one = main.with_servers({"mh-server-1": machine.added("e2-highmem-8", 7)})
        machine.write(conn, one, datetime.now(UTC) - timedelta(days=1), None, "planner")
        monkeypatch.setattr(servers, "added_room", lambda: servers.Room(0, 0, 0))
        assert store.max_parallel(report=True) == 12 and fallback.DEFAULTED == {} and caplog.records == []
        store.follow_the_servers(conn, 19, 12)

        # A number a person chose stays theirs.
        client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 8}})
        assert store.follow_the_servers(conn, 12, 19) is None
        assert [most for most, _ in _policies(conn)][-3:] == [19, 12, 8]
        conn.execute("DELETE FROM costs.machine_size")


def test_added_servers_raise_the_limit_and_one_that_stops_lowers_it_and_makes_no_saved_policy_wrong(
    client, monkeypatch, caplog
):
    from meta_harness import fallback
    from meta_harness.planner import service as planner_service
    from meta_harness.scheduler import servers

    def added(now: int, every: int) -> None:
        """The added servers hold this many task sandboxes: those that answer, and all of them."""
        monkeypatch.setattr(servers, "added_room", lambda: servers.Room(now, every, every // 7))

    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: None)
    policy = client.get("/v1/config/task_policy").json()["document"]
    added(14, 14)
    assert client.get("/v1/config").json()["max_sandboxes"] == planner_service.most_sandboxes() == 26
    assert client.get("/v1/config").json()["servers"] == 3
    refused = client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 27}})
    assert refused.json()["detail"]["reasons"] == [
        "max_parallel 27 is more than the 26 task sandboxes the servers can run. Set it to 26 or fewer"
    ]
    saved = {**policy, "max_parallel": 20}
    assert client.put("/v1/config/task_policy", json={"document": saved}).status_code == 200
    assert store.max_parallel(report=True) == planner_service.system_max_parallel() == 20

    added(7, 14)
    assert store.max_parallel(report=True) == planner_service.system_max_parallel() == 19, "one stopped answering"
    assert fallback.DEFAULTED == {}, "its trouble is told by its own name"
    assert client.put("/v1/config/task_policy", json={"document": saved}).status_code == 200, "a save still fits"

    added(7, 7)
    assert store.max_parallel(report=True) == 19, "and then it was removed"
    assert fallback.DEFAULTED["task_policy.max_parallel"]["default"] == "19"
    assert [r.getMessage() for r in caplog.records if r.name == store.log.name] == [
        "the task policy asks for 20 task sandboxes at once, more than the 19 the servers can run. "
        "Set Task sandboxes at once in the task policy (Configuration) to 19 or fewer"
    ]

    advanced = client.get("/v1/config/advanced").json()["document"]
    client.put("/v1/config/advanced", json={"document": {**advanced, "autoscale": True}})
    added(35, 42)
    assert store.max_parallel(report=True) == 47 and fallback.DEFAULTED == {}, "with auto-scaling, all that answers"


def test_a_deployment_that_sets_no_ceiling_still_has_none(client, monkeypatch):
    from meta_harness.scheduler import servers

    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.delenv("MH_MAX_SANDBOXES", raising=False)
    monkeypatch.setattr(servers, "added_room", lambda: servers.Room(7, 7, 1))
    policy = client.get("/v1/config/task_policy").json()["document"]
    assert client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 40}}).status_code == 200
    assert store.max_parallel(report=True) == 40 and kinds.most_sandboxes() is None


def test_with_auto_scaling_on_the_limit_is_the_vms_slots_and_every_reader_says_the_same(client, monkeypatch):
    """The scheduler's limit and the planner's `/v1/limits` follow the VM as Muxxy moves it, whatever Sandboxes at
    once says. With auto-scaling off, Task sandboxes at once limits the sandboxes again."""
    from meta_harness import fallback
    from meta_harness.planner import service as planner_service

    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: None)
    policy = {**client.get("/v1/config/task_policy").json()["document"], "max_parallel": 10}
    assert client.put("/v1/config/task_policy", json={"document": policy}).status_code == 200
    advanced = client.get("/v1/config/advanced").json()["document"]
    assert client.get("/v1/config").json()["autoscale"] is False and store.max_parallel() == 10

    # The switch is all it takes: no size is picked first.
    on = {**advanced, "autoscale": True}
    assert "autoscale_ceiling" not in on
    assert client.put("/v1/config/advanced", json={"document": on}).status_code == 200

    assert client.get("/v1/config").json()["autoscale"] is True
    for slots in ("12", "28", "4"):
        monkeypatch.setenv("MH_MAX_SANDBOXES", slots)
        assert store.max_parallel(report=True) == planner_service.system_max_parallel() == int(slots)
    assert fallback.DEFAULTED == {}, "a policy above the VM is no mistake while the limit follows the VM"
    # A save of the policy says nothing of a number that is not used.
    assert client.put("/v1/config/task_policy", json={"document": policy}).status_code == 200

    assert client.put("/v1/config/advanced", json={"document": {**on, "autoscale": False}}).status_code == 200
    monkeypatch.setenv("MH_MAX_SANDBOXES", "28")
    assert store.max_parallel(report=True) == planner_service.system_max_parallel() == 10


def test_a_worker_starts_on_a_vm_smaller_than_the_policy_it_was_saved_for(client, monkeypatch):
    """The VM shrank below Task sandboxes at once: the worker starts, and prints the limit it runs on."""
    from meta_harness.run_service import routing

    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")
    policy = client.get("/v1/config/task_policy").json()["document"]
    client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 10}})
    monkeypatch.setenv("MH_MAX_SANDBOXES", "4")
    assert routing.review_policy_lines()[0] == "task sandboxes: up to 4 at once"


def test_the_scheduler_reads_max_parallel_from_the_active_version(client, monkeypatch):
    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.delenv("MH_MAX_SANDBOXES", raising=False)
    policy = client.get("/v1/config/task_policy").json()["document"]
    client.put("/v1/config/task_policy", json={"document": {**policy, "max_parallel": 5}})

    assert store.max_parallel() == 5
    monkeypatch.setenv("MH_MAX_SANDBOXES", "lots")
    with pytest.raises(kinds.ConfigError, match="MH_MAX_SANDBOXES must be a positive whole number"):
        store.max_parallel()


def test_the_budget_policy_blocks_unless_it_is_set_to_track(monkeypatch):
    monkeypatch.setenv("MH_MAX_SANDBOXES", "8")
    policy = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
    for ok in ("block", "track"):
        assert kinds.check_task_policy({**policy, "budget_policy": ok}) == []
    [reason] = kinds.check_task_policy({**policy, "budget_policy": "off"})
    assert reason.startswith("budget_policy must be one of block, track")

    from meta_harness.config import store

    document = dict(policy)
    monkeypatch.setattr(store, "current_document", lambda kind: document)
    assert store.budget_policy(fresh=True) == "block", "left out, budgets stop work as each says"
    document["budget_policy"] = "track"
    assert store.budget_policy() == "block", "a save reaches a service within a few seconds, not at once"
    assert store.budget_policy(fresh=True) == "track"

    def unreadable(kind):
        raise RuntimeError("no database")

    monkeypatch.setattr(store, "current_document", unreadable)
    assert store.budget_policy(fresh=True) == "block", "a policy that cannot be read unbounds nothing"


def test_the_task_policys_writing_pass_is_a_switch_or_left_out(monkeypatch):
    monkeypatch.setenv("MH_MAX_SANDBOXES", "8")
    policy = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
    assert kinds.check_task_policy({**policy, "writing_pass": False}) == []
    assert kinds.check_task_policy({**policy, "writing_pass": True}) == []
    for bad in ("off", 0, []):
        [reason] = kinds.check_task_policy({**policy, "writing_pass": bad})
        assert reason.startswith("writing_pass must be true or false")


def test_the_task_policys_credential_redaction_is_a_switch_or_left_out(monkeypatch):
    monkeypatch.setenv("MH_MAX_SANDBOXES", "8")
    policy = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
    assert kinds.check_task_policy({**policy, "credential_redaction": True}) == []
    assert kinds.check_task_policy({**policy, "credential_redaction": False}) == []
    for bad in ("on", 1, []):
        [reason] = kinds.check_task_policy({**policy, "credential_redaction": bad})
        assert reason.startswith("credential_redaction must be true or false.")


def test_every_profile_that_writes_for_people_names_the_writing_skill():
    from meta_harness.run_service import writing

    profiles = json.loads((REPO_ROOT / "config" / "harness_profiles.json").read_text())["profiles"]
    skill = writing.settings()["skill"]
    for name in ("pi-lean", "pi-careful", "pi-review", "pi-plan"):
        assert skill in profiles[name]["skills"], name
    # A run that can run the skill's scanner has python3; the planning profile reads only, and applies the
    # skill's rules by reading them.
    for name in ("pi-lean", "pi-careful", "pi-review"):
        assert "python3" in profiles[name]["bash_allow"], name


def test_a_skill_a_shipped_profile_starts_to_name_reaches_the_deployments_profile_once(monkeypatch):
    older = copy.deepcopy(PROFILES)
    for profile in older["profiles"].values():
        profile.pop("skills", None)
    older["profiles"]["pi-review"]["bash_allow"] = [
        c for c in older["profiles"]["pi-review"]["bash_allow"] if c != "python3"
    ]
    _ship_profiles(monkeypatch, older)
    with db.connect(autocommit=True) as conn:
        first = store.active(conn, "profiles")
        assert "skills" not in first["document"]["profiles"]["pi-review"]
        _ship_profiles(monkeypatch, PROFILES)

        [saved] = store.add_shipped_to_profiles(conn)

        assert (saved["kind"], saved["origin"], saved["edited_by"]) == ("profiles", "shipped", "meta-harness")
        assert "pi-review skills: no-ai-slop2" in saved["note"] and "pi-review bash_allow: python3" in saved["note"]
        now = store.active(conn, "profiles")["document"]["profiles"]
        coding = ["no-ai-slop2", "speak-simply", "design-and-scope"]
        # A deployment's reviewer profile gets the pull request review skill the same way.
        assert now["pi-review"]["skills"] == [*coding, "pull-request-review"]
        assert "python3" in now["pi-review"]["bash_allow"]
        assert now["pi-lean"]["skills"] == coding and now["pi-plan"]["skills"] == ["no-ai-slop2"]
        assert store.add_shipped_to_profiles(conn) == [], "a second start adds nothing"

        # An operator who takes the skill off a profile keeps it off.
        edited = copy.deepcopy(store.active(conn, "profiles")["document"])
        edited["profiles"]["pi-lean"]["skills"] = []
        store.save(conn, "profiles", edited, "op@example.com", "no skill on pi-lean")
        assert store.add_shipped_to_profiles(conn) == []
        assert store.active(conn, "profiles")["document"]["profiles"]["pi-lean"]["skills"] == []


def test_the_task_policys_ceiling_on_one_tasks_spend_is_an_amount_within_reach(monkeypatch):
    monkeypatch.setenv("MH_MAX_SANDBOXES", "8")
    policy = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
    for good in ("100.00", "25", 250, "1000"):
        assert kinds.check_task_policy({**policy, "max_task_usd": good}) == [], good
    for bad in ("0", "-1", "1000.01", "999999", "lots", True, "Infinity"):
        [reason] = kinds.check_task_policy({**policy, "max_task_usd": bad})
        assert reason.startswith("max_task_usd must be an amount above 0 and at most 1000"), bad
    shipped = json.loads((REPO_ROOT / "config" / "task_policy.json").read_text())
    assert shipped["max_task_usd"] == "100.00"


def test_the_task_policys_ceiling_on_one_goals_spend_is_an_amount_within_reach(monkeypatch):
    """Every goal's budget is a hard cap at or below max_goal_usd, so a policy that names an unusable one is
    refused, and the service stops at startup with its name."""
    monkeypatch.setenv("MH_MAX_SANDBOXES", "8")
    policy = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
    for good in ("100.00", "25", 250, "1000"):
        assert kinds.check_task_policy({**policy, "max_goal_usd": good}) == [], good
    for bad in ("0", "-1", "1000.01", "lots", True, "Infinity"):
        [reason] = kinds.check_task_policy({**policy, "max_goal_usd": bad})
        assert reason.startswith("max_goal_usd must be an amount above 0 and at most 1000"), bad
    shipped = json.loads((REPO_ROOT / "config" / "task_policy.json").read_text())
    assert shipped["max_goal_usd"] == "100.00"


def test_the_task_policys_remedy_tries_are_0_to_3_and_name_a_remedy(monkeypatch):
    monkeypatch.setenv("MH_MAX_SANDBOXES", "8")
    policy = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
    assert kinds.check_task_policy({**policy, "remedies": {"retry_stronger": 0, "fix_again": 2}}) == []
    assert kinds.remedy_tries(policy, "fix_again") == 1, "a policy that sets none gets the default"
    assert kinds.remedy_tries({"remedies": {"fix_again": 0}}, "fix_again") == 0
    [unknown] = kinds.check_task_policy({**policy, "remedies": {"pray": 1}})
    assert "remedies.pray is no remedy" in unknown
    [many] = kinds.check_task_policy({**policy, "remedies": {"fix_again": 9}})
    assert "from 0 to 3" in many


def test_restart_checks_is_on_or_off_and_a_policy_stored_with_more_still_reads_as_on(client, monkeypatch):
    """Muxxy restarts a pull request's checks once for each commit, whatever the number, so a save takes
    only 0 or 1. A policy an earlier save took with more reads as on: it stops no service, its restart's ledger row
    says "of 1", and what needs the operator names the setting until it is fixed."""
    from meta_harness import fallback
    from meta_harness.supervisor.remedies.restart_checks import RestartChecks

    sent = []
    monkeypatch.setenv("MH_CONFIG_SOURCE", "db")
    monkeypatch.setenv("MH_MAX_SANDBOXES", "14")
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: sent.append(dict(fallback.DEFAULTED)))
    policy = client.get("/v1/config/task_policy").json()["document"]
    for tries in (0, 1):
        on_or_off = {**policy, "remedies": {**policy.get("remedies", {}), "restart_checks": tries}}
        assert client.put("/v1/config/task_policy", json={"document": on_or_off}).status_code == 200
        assert RestartChecks().of({}) == tries
    assert fallback.DEFAULTED == {} and sent == []

    refused = client.put("/v1/config/task_policy", json={"document": {**policy, "remedies": {"restart_checks": 2}}})
    assert refused.status_code == 422
    assert refused.json()["detail"]["reasons"] == [
        "remedies.restart_checks must be 0 or 1: Muxxy restarts a pull request's checks once for each commit, or "
        "not at all (0)"
    ]

    stored = {**policy, "remedies": {"restart_checks": 3}}
    with db.connect(autocommit=True) as conn:
        store._insert(conn, "task_policy", stored, "op@example.com", "before the rule", "edit", None)
    store._cache.clear()
    assert store.max_parallel() == policy["max_parallel"], "the scheduler still reads the policy"
    assert routing.review_policy_lines()[0] == f"task sandboxes: up to {policy['max_parallel']} at once", (
        "so does the worker"
    )
    assert RestartChecks().of({}) == 1
    assert RestartChecks().of({}) == 1
    assert fallback.DEFAULTED["task_policy.remedies.restart_checks"] == {
        "setting": "task_policy.remedies.restart_checks",
        "value": "3",
        "default": "1",
        "fix": "Set remedies.restart_checks in the task policy (Configuration) to 1, or to 0 to turn it off",
    }
    assert len(sent) == 1, "the report goes once, not on each read"

    fixed = {**policy, "remedies": {"restart_checks": 1}}
    assert client.put("/v1/config/task_policy", json={"document": fixed}).status_code == 200
    assert RestartChecks().of({}) == 1
    assert fallback.DEFAULTED == {} and sent[-1] == {}


@pytest.fixture
def as_planner(client):
    """The configuration API as the planner serves it: the edge's key names who is asking and their role, so a
    request runs as their work (inbound.identify)."""
    events = Events()
    caller = inbound.identify({"svc-key": "edge"}, always_a_user=True)

    async def operator(who: inbound.Caller = Depends(caller)) -> str:
        return who.actor

    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    plain_words.install_scrubber(app)
    app.state.pool = db.pool()
    app.include_router(config_api.router(lambda: app.state.pool, operator, events))
    with TestClient(app) as test_client:
        yield test_client
    app.state.pool.close()


def _as(role: str) -> dict[str, str]:
    return {"Authorization": "Bearer svc-key", "X-MH-Actor": "pat@example.com", "X-MH-Role": role}


PAGE = "/v1/config/ai-models"
PREVIEW = PAGE + "/preview"
DRAFT = PAGE + "/draft"
REPLACE = PAGE + "/replace"
MODELS = "/v1/config/ai_models"
SEARCH = "openai:text-embedding-3-small"
NEXT_SEARCH = "openai:text-embedding-3-large"
VOICE = "openai-realtime:gpt-realtime-2.1"
NEXT_VOICE = "openai-realtime:gpt-realtime-2"


def test_the_catalog_shows_provider_setup_without_changing_gateway_models_or_exposing_keys(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("GOOGLE_GEMINI_API_KEY", " \t")
    monkeypatch.setenv("TYPESAFE_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "private-key-for-catalog-test")
    response = client.get("/v1/config/catalog")
    assert "private-key-for-catalog-test" not in response.text
    served = response.json()
    assert served["provider_setup"] == {
        "anthropic": {"configured": False, "setting": "ANTHROPIC_API_KEY"},
        "google": {"configured": False, "setting": "GOOGLE_GEMINI_API_KEY"},
        "openai": {"configured": True, "setting": "OPENAI_API_KEY"},
        "typesafe": {"configured": False, "setting": "TYPESAFE_API_KEY"},
        "bedrock": {"configured": False, "setting": None},
        "openai-compatible": {"configured": False, "setting": None},
        "voyage": {"configured": False, "setting": None},
    }
    models = {m["name"]: m for m in served["models"]}
    assert models["anthropic:deepseek.v3.2"]["provider"] == "bedrock"
    assert models["bedrock:deepseek.v3.2"]["selectable"]
    assert models["claude:claude-opus-5-5"]["selectable"]
    assert models["google-gemini-decisions"]["selectable"]


def test_provider_setup_is_known_before_the_gateway_answers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "current", lambda: None)
    served = client.get("/v1/config/catalog").json()
    assert served["models"] == served["engines"] == []
    assert served["provider_setup"] == {
        "anthropic": {"configured": True, "setting": "ANTHROPIC_API_KEY"},
        "google": {"configured": True, "setting": "GOOGLE_GEMINI_API_KEY"},
        "openai": {"configured": True, "setting": "OPENAI_API_KEY"},
        "typesafe": {"configured": True, "setting": "TYPESAFE_API_KEY"},
    }


def test_old_model_pickers_offer_only_configured_providers(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_GEMINI_API_KEY")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    page = client.get(PAGE).json()
    assert "openai-decisions" in page["router_known"]["classifiers"]
    assert "google-gemini-decisions" not in page["router_known"]["classifiers"]
    assert "claude:claude-opus-5-5" not in page["router_known"]["tiers"]
    assert "bedrock:deepseek.v3.2" not in page["known"]
    assert "anthropic:deepseek.v3.2" not in page["known"]
    assert "google-gemini:gemini-3.8-flash" not in next(job["known"] for job in page["jobs"] if job["key"] == "report")
    classifiers = client.get("/v1/config/classifiers").json()["engines"]
    assert {e["engine"] for e in classifiers} == {"openai", "openai-responses", "openai-decisions", "jev", "none"}
    embeddings = client.get("/v1/config/embedding-models").json()["models"]
    assert {m["name"] for m in embeddings} == {SEARCH, NEXT_SEARCH}


def test_only_an_admin_can_preview_a_swap_and_it_stays_in_the_draft(as_planner: TestClient) -> None:
    active = as_planner.get(MODELS, headers=_as("admin")).json()
    old, new = "claude:claude-opus-5-5", "claude:claude-opus-5-6"
    draft = copy.deepcopy(active["document"])
    assert new not in draft["allowed"]
    draft["router"]["tiers"][0]["thinking"] = "high"
    draft["jobs"]["size"]["models"] = [old]
    body = {"document": draft, "model": old}

    assert as_planner.post(PREVIEW, json=body, headers=_as("user")).status_code == 403
    assert as_planner.post(PREVIEW, json=body, headers=_as("muxxy_dev")).status_code == 403
    choices = as_planner.post(PREVIEW, json=body, headers=_as("admin")).json()["choices"]
    assert new in choices and old not in choices
    response = as_planner.post(PREVIEW, json={**body, "replacement": new}, headers=_as("admin"))
    assert response.status_code == 200, response.text
    # The shipped names occur only in assignments, including every tier's harness pairs.
    assert response.json() == {"document": json.loads(json.dumps(draft).replace(old, new))}
    assert as_planner.get(MODELS, headers=_as("admin")).json() == active
    saved = as_planner.put(MODELS, json=response.json(), headers=_as("admin"))
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 2


@pytest.mark.parametrize(
    ("old", "invalid"),
    [
        ("claude:claude-haiku-5-5", "openai-responses:gpt-6-sol"),  # The main classifier uses OpenAI.
        ("openai-decisions", "openai:gpt-6-sol"),  # Hidden alias.
        ("openai-decisions", "openai-responses"),  # No named model.
        ("claude:claude-haiku-4-5", "claude:claude-opus-4-5"),  # Deprecated.
        (VOICE, VOICE),
        (VOICE, SEARCH),
    ],
)
def test_preview_refuses_a_pick_it_did_not_offer(client: TestClient, old: str, invalid: str) -> None:
    body = {"document": client.get(MODELS).json()["document"], "model": old}
    assert invalid not in client.post(PREVIEW, json=body).json()["choices"]
    assert client.post(PREVIEW, json={**body, "replacement": invalid}).status_code == 422
    assert not client.events.events


def test_preview_cannot_switch_the_search_model(client: TestClient) -> None:
    body = {"document": client.get(MODELS).json()["document"], "model": SEARCH, "replacement": NEXT_SEARCH}
    refused = client.post(PREVIEW, json=body)
    assert refused.status_code == 422 and ai_models.EMBEDDING_CHANGE in refused.text


@pytest.mark.parametrize(
    "bad",
    [
        {"allowed": [[]]},
        {"jobs": {"plan": {"models": [None]}}},
        {"jobs": {"unknown": {"models": [VOICE]}}},
        {"router": {"tiers": [{"name": "easy"}]}},
        {"router": {"tiers": [{"name": "easy", "models": []}, {"name": "easy", "models": []}]}},
        {"router": {"tiers": [], "classifier": {"fallbacks": [None]}}},
    ],
)
def test_preview_rejects_malformed_draft_lists(client: TestClient, bad: dict) -> None:
    draft = {**client.get(MODELS).json()["document"], **bad}
    response = client.post(PREVIEW, json={"document": draft, "model": VOICE})
    assert response.status_code == 422, response.text


@pytest.fixture
def expiring(client, model_catalog):
    """Two jobs need attention. The new choices are not allowed yet."""
    client.get(MODELS).raise_for_status()
    rows = model_catalog.models
    rows[SEARCH] = dataclasses.replace(rows[SEARCH], status="deprecated", replacement=NEXT_SEARCH)
    rows[VOICE] = dataclasses.replace(rows[VOICE], status="retired", selectable=False)
    rows[NEXT_VOICE] = dataclasses.replace(rows[NEXT_VOICE], status="active", sunset_date=None)
    return rows


def test_only_a_sysadmin_can_apply_a_choice_from_the_panel(expiring, as_planner):
    assert as_planner.get("/v1/config/catalog", headers=_as("user")).json()["service_version"] == "3.3.0"
    # A user picks coding models in Settings and never opens the page, which names each model's harness profile.
    assert as_planner.get(PAGE, headers=_as("user")).status_code == 403
    rows = as_planner.get(PAGE, headers=_as("muxxy_dev")).json()["to_replace"]
    assert [row["model"]["name"] for row in rows] == [VOICE, SEARCH]
    assert rows[1]["used_by"] == ["Search goals", "Match what a person asks for"]
    assert rows[1]["choices"][0]["name"] == NEXT_SEARCH
    body = {"replacements": {SEARCH: NEXT_SEARCH}}
    assert as_planner.post(REPLACE, json=body, headers=_as("user")).status_code == 403
    assert as_planner.post(REPLACE, json=body, headers=_as("muxxy_dev")).status_code == 403
    # The draft route is the sysadmin's too.
    draft = {"document": as_planner.get(MODELS, headers=_as("admin")).json()["document"]}
    assert as_planner.post(DRAFT, json=draft, headers=_as("user")).status_code == 403
    assert as_planner.post(DRAFT, json=draft, headers=_as("muxxy_dev")).status_code == 403
    assert as_planner.post(DRAFT, json=draft, headers=_as("admin")).status_code == 200
    # A reader is served the page's state too, so the page draws for them.
    assert as_planner.get(PAGE, headers=_as("muxxy_dev")).json()["state"]["places"]
    assert as_planner.get(PAGE, headers=_as("admin")).json()["state"]["places"]
    result = as_planner.post(REPLACE, json=body, headers=_as("admin"))
    assert result.status_code == 200, result.text
    assert result.json()["version"] == 2
    assert result.json()["edited_by"] == "pat@example.com"


def test_one_save_for_the_chosen_rows_and_no_second_save_from_an_old_page(client, expiring):
    body = {"replacements": {SEARCH: NEXT_SEARCH, VOICE: NEXT_VOICE}}
    result = client.post(REPLACE, json=body)
    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved["version"] == 2
    assert saved["document"]["jobs"]["similar_goals"]["models"] == [NEXT_SEARCH]
    assert saved["document"]["jobs"]["talk"]["models"] == [NEXT_VOICE]
    assert SEARCH in saved["note"] and NEXT_SEARCH in saved["note"]
    assert VOICE in saved["note"] and NEXT_VOICE in saved["note"]
    assert client.get(PAGE).json()["to_replace"] == []
    assert client.post(REPLACE, json=body).status_code == 422
    assert client.get(MODELS).json()["version"] == 2
    assert [(name, payload["version"]) for name, payload, _ in client.events.events] == [("config_changed", 2)]


@pytest.mark.parametrize("invalid", [None, NEXT_VOICE, "voyage:voyage-4", "not:a-model"])
def test_a_bad_choice_refuses_the_whole_replacement(client, expiring, invalid):
    result = client.post(REPLACE, json={"replacements": {VOICE: NEXT_VOICE, SEARCH: invalid}})
    assert result.status_code == 422, result.text
    assert result.json()["detail"]["reasons"][0].startswith(SEARCH)
    assert client.get(MODELS).json()["version"] == 1
    assert not client.events.events


def test_a_replacement_no_longer_active_since_the_page_opened_is_refused(client, expiring):
    assert client.get(PAGE).json()["to_replace"][1]["choices"][0]["name"] == NEXT_SEARCH
    expiring[NEXT_SEARCH] = dataclasses.replace(expiring[NEXT_SEARCH], status="deprecated")
    result = client.post(REPLACE, json={"replacements": {SEARCH: NEXT_SEARCH}})
    assert result.status_code == 422
    assert client.get(MODELS).json()["version"] == 1


def test_a_swap_that_removes_the_only_other_reviewer_saves_when_it_leaves_nobody_without_reviews(
    client: TestClient, model_catalog: catalog.Catalog
) -> None:
    """A missing reviewer stops no save. With a person it would leave without reviews, the page's swap is held for
    the review instead (tests/config/test_ai_models_state.py)."""
    old = "claude:claude-opus-5-5"
    model_catalog.models[old] = dataclasses.replace(model_catalog.models[old], status="deprecated")
    result = client.post(REPLACE, json={"replacements": {old: "claude:claude-sonnet-5-5"}, "review": True})
    assert result.status_code == 200, result.text
    assert result.json()["saved"] is True and result.json()["version"] == 2
    assert result.json()["state"]["warnings"] == []


class Page(TestClient):
    """The `page` fixture's client, with what the planner gives the API and what the API told."""

    events: "Events"
    holders: dict[frozenset[str], int]
    replaced: list[tuple]


@pytest.fixture
def page():
    """The configuration API with what the planner gives it: the keys people hold, and what follows a replacement."""
    events = Events()
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    plain_words.install_scrubber(app)
    app.state.pool = db.pool()
    holders: dict[frozenset[str], int] = {}
    replaced: list[tuple] = []
    app.include_router(
        config_api.router(
            lambda: app.state.pool,
            lambda: "op@example.com",
            events,
            key_sets=lambda: holders,
            on_replaced=lambda *told: replaced.append(told),
        )
    )
    with Page(app) as test_client:
        test_client.events, test_client.holders, test_client.replaced = events, holders, replaced
        yield test_client
    app.state.pool.close()


SONNET, OPUS, NEXT_OPUS = "claude:claude-sonnet-5-5", "claude:claude-opus-5-5", "claude:claude-opus-5-6"
NO_REVIEWS = "1 person has only an Anthropic key. Their pull requests would get no reviews."


def test_the_page_reads_one_state_for_the_saved_version_and_for_a_draft_which_saves_nothing(page) -> None:
    served = page.get(PAGE).json()
    state = served["state"]
    assert served["version"] == 1 and set(state) == {"places", "problems", "warnings", "offers", "replace_all"}
    assert state["problems"] == [] and state["warnings"] == []
    # What a page opened before the deploy reads is still there.
    assert {"jobs", "known", "router_known", "embedding", "to_replace"} <= set(served)
    # The page sends a tier's profile once and its models alone. The answer is the form a save stores.
    draft = page.get(MODELS).json()["document"]
    tier = draft["router"]["tiers"][0]
    tier.update(profile="pi-careful", models=["claude:claude-opus-5-6", "claude:not-a-model"])
    draft["jobs"]["plan"]["models"] = []

    answer = page.post(DRAFT, json={"document": draft})

    assert answer.status_code == 200, answer.text
    checked = answer.json()["document"]["router"]["tiers"][0]
    assert checked["models"] == ["harness:pi-careful/claude:claude-opus-5-6", "harness:pi-careful/claude:not-a-model"]
    assert "profile" not in checked
    problems = answer.json()["state"]["problems"]
    assert {problem["at"] for problem in problems} == {f"tier:{tier['name']}", "job:plan"}
    # The problems the review shows are the reasons the save would give.
    refused = page.put(MODELS, json={"document": draft})
    assert refused.status_code == 422
    assert sorted(refused.json()["detail"]["reasons"]) == sorted(problem["says"] for problem in problems)
    assert page.get(MODELS).json()["version"] == 1 and not page.events.events


def test_a_draft_sent_with_replacements_comes_back_swapped_in_each_job_tier_and_classifier_and_saves_nothing(
    page,
) -> None:
    """Replace everywhere on a page that holds unsaved edits: the swap is made in the draft, and the page stages it."""
    draft = page.get(MODELS).json()["document"]
    # An edit the page has not saved. The swap reaches it too.
    draft["router"]["classifier"]["fallbacks"][-1] = {"engine": "claude", "model": "claude-opus-5-5"}
    jobs = [key for key, job in draft["jobs"].items() if OPUS in job["models"]]
    tiers = [tier["name"] for tier in draft["router"]["tiers"] if OPUS in ai_models.tier_models(tier)]
    assert {"plan", "pr_review"} <= set(jobs) and {"easy", "complex"} <= set(tiers)

    answer = page.post(DRAFT, json={"document": draft, "replacements": {OPUS: NEXT_OPUS}})

    assert answer.status_code == 200, answer.text
    document = answer.json()["document"]
    assert OPUS not in json.dumps(document), "no job, tier or classifier still names the old model"
    assert all(NEXT_OPUS in document["jobs"][key]["models"] for key in jobs)
    swapped = {tier["name"]: tier for tier in document["router"]["tiers"]}
    assert all(NEXT_OPUS in ai_models.tier_models(swapped[name]) for name in tiers)
    assert f"harness:pi-careful/{NEXT_OPUS}" in swapped["complex"]["models"], "as a save stores it: a pair"
    assert document["router"]["classifier"]["fallbacks"][-1]["model"] == "claude-opus-5-6"
    # The state beside it is the swapped draft's: nothing stops its save, and the row is gone.
    state = answer.json()["state"]
    assert state["problems"] == [] and "claude-opus-5-5" not in {row["model"] for row in state["offers"]}
    # Nothing is saved, so nobody is told and no pick moves.
    saved = page.get(MODELS).json()
    assert saved["version"] == 1 and OPUS in ai_models.named(saved["document"])
    assert not page.events.events and not page.replaced


def test_a_version_whose_only_fault_is_a_missing_reviewer_saves_and_warns_while_a_person_is_affected(page) -> None:
    document = page.get(MODELS).json()["document"]
    document["jobs"]["pr_review"]["models"] = ["openai-responses:gpt-6-sol"]

    assert page.put(MODELS, json={"document": document}).status_code == 200
    assert page.get(PAGE).json()["state"]["warnings"] == [], "nobody is affected, so nothing is said"
    page.holders[frozenset({"anthropic"})] = 1

    (warning,) = page.get(PAGE).json()["state"]["warnings"]
    assert (warning["at"], warning["says"]) == ("job:pr_review", NO_REVIEWS)
    assert warning["fix"]["label"] == "Add claude-sonnet-5-5 and claude-opus-5-5 to Review a pull request"
    # The fix is a draft the page stages: checked, it has no warning left and nothing that stops a save.
    fixed = page.post(DRAFT, json={"document": warning["fix"]["document"]}).json()["state"]
    assert fixed["warnings"] == [] and fixed["problems"] == []


def test_replace_everywhere_changes_each_job_tier_and_classifier_in_one_version(page) -> None:
    document = page.get(MODELS).json()["document"]
    document["router"]["classifier"]["fallbacks"][-1] = {"engine": "claude", "model": "claude-opus-5-5"}
    page.put(MODELS, json={"document": document}).raise_for_status()
    page.events.events.clear()
    row = next(row for row in page.get(PAGE).json()["state"]["offers"] if row["model"] == "claude-opus-5-5")
    assert (row["to"], row["costs"], row["swap"]) == ("claude-opus-5-6", "same", {OPUS: NEXT_OPUS})
    used = {place["at"] for place in row["used_by"]}
    assert {"job:plan", "job:pr_review", "tier:easy", "tier:complex", "classifier"} <= used

    result = page.post(REPLACE, json={"replacements": row["swap"], "review": True})

    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved["saved"] is True and saved["version"] == 3
    assert OPUS not in json.dumps(saved["document"]) and ai_models.named(saved["document"]).count(NEXT_OPUS) == 1
    assert NEXT_OPUS in saved["document"]["jobs"]["plan"]["models"]
    assert [ai_models.split(m) for m in saved["document"]["router"]["tiers"][0]["models"]][0][0] == "pi-lean"
    assert f"harness:pi-careful/{NEXT_OPUS}" in saved["document"]["router"]["tiers"][2]["models"]
    assert saved["document"]["router"]["classifier"]["fallbacks"][-1]["model"] == "claude-opus-5-6"
    assert "claude-opus-5-5" not in {row["model"] for row in saved["state"]["offers"]}
    assert [(name, payload["version"]) for name, payload, _ in page.events.events] == [("config_changed", 3)]
    # The planner is told once, with what was replaced, the saved version and who did it.
    ((swaps, version, who),) = page.replaced
    assert (swaps, version["version"], who) == ({OPUS: NEXT_OPUS}, 3, "op@example.com")


def test_a_reader_gets_the_pages_state_without_the_warnings_that_count_other_peoples_keys() -> None:
    caller = inbound.identify({"svc-key": "edge"}, always_a_user=True)

    async def operator(who: inbound.Caller = Depends(caller)) -> str:
        return who.actor

    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    app.state.pool = db.pool()
    holders = {frozenset({"anthropic"}): 1}
    app.include_router(config_api.router(lambda: app.state.pool, operator, Events(), key_sets=lambda: holders))
    try:
        with TestClient(app) as asking:
            document = asking.get(MODELS, headers=_as("admin")).json()["document"]
            document["jobs"]["pr_review"]["models"] = ["openai-responses:gpt-6-sol"]
            assert asking.put(MODELS, json={"document": document}, headers=_as("admin")).status_code == 200

            (warning,) = asking.get(PAGE, headers=_as("admin")).json()["state"]["warnings"]
            assert (warning["at"], warning["says"]) == ("job:pr_review", NO_REVIEWS)
            reader = asking.get(PAGE, headers=_as("muxxy_dev")).json()["state"]
            assert reader["places"] and reader["warnings"] == []
    finally:
        app.state.pool.close()


def test_replace_all_sends_the_states_own_map_and_leaves_out_a_model_that_costs_more(page) -> None:
    state = page.get(PAGE).json()["state"]
    sol = "openai-responses:gpt-6-sol"
    assert {row["model"]: row["costs"] for row in state["offers"]}["gpt-6-sol"] == "more"
    assert len(state["replace_all"]) == 4 and sol not in state["replace_all"]

    result = page.post(REPLACE, json={"replacements": state["replace_all"], "review": True})

    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved["saved"] is True and saved["version"] == 2, "one version for every row"
    named = ai_models.named(saved["document"])
    assert not set(state["replace_all"]) & set(named) and set(state["replace_all"].values()) <= set(named)
    assert sol in named
    assert [row["model"] for row in saved["state"]["offers"]] == ["gpt-6-sol"] and saved["state"]["replace_all"] == {}
    assert page.replaced[0][0] == state["replace_all"]


def test_a_swap_that_would_leave_a_person_without_reviews_opens_the_review_and_saves_nothing(
    page, model_catalog: catalog.Catalog
) -> None:
    old = "claude:claude-opus-5-5"
    page.holders[frozenset({"anthropic"})] = 1
    assert page.get(PAGE).json()["state"]["warnings"] == []
    body = {"replacements": {old: SONNET}}

    held = page.post(REPLACE, json={**body, "review": True})

    assert held.status_code == 200, held.text
    answer = held.json()
    assert answer["saved"] is False and "version" not in answer
    assert old not in ai_models.named(answer["document"])
    assert [(w["at"], w["says"]) for w in answer["state"]["warnings"]] == [("job:pr_review", NO_REVIEWS)]
    assert page.get(MODELS).json()["version"] == 1 and not page.events.events and not page.replaced
    # A page opened before the deploy has no review to open: its swap saves, as a save of its own would.
    saved = page.post(REPLACE, json=body)
    assert saved.status_code == 200 and saved.json()["version"] == 2 and saved.json()["saved"] is True


@pytest.mark.overlapping
def test_two_admins_replacing_different_models_keep_both_changes(client, expiring, monkeypatch):
    together = Barrier(2, timeout=10)
    change = store.change

    def simultaneous(*args, **kwargs):
        together.wait()
        return change(*args, **kwargs)

    monkeypatch.setattr(store, "change", simultaneous)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(client.post, REPLACE, json={"replacements": {SEARCH: NEXT_SEARCH}})
        second = pool.submit(client.post, REPLACE, json={"replacements": {VOICE: NEXT_VOICE}})
        assert {first.result().json()["version"], second.result().json()["version"]} == {2, 3}
    active = client.get(MODELS).json()["document"]
    assert active["jobs"]["similar_goals"]["models"] == [NEXT_SEARCH]
    assert active["jobs"]["talk"]["models"] == [NEXT_VOICE]


def test_each_role_reads_the_kinds_the_access_table_gives_it_and_only_a_sysadmin_changes_one(as_planner, client):
    """A user and a Muxxy dev read most kinds, their versions and notes, and change none. The other harnesses'
    prices are the sysadmin's alone. The Self-healing settings are for a Muxxy dev too, and so are the four kinds
    about harness profiles, which a user meets nowhere.
    Nobody but a sysadmin is told there are trust numbers. The list of kinds holds the kinds the asker reads."""
    every = set(kinds.KINDS)
    about_profiles = {"ai_models", "tiers", "profiles", "skills"}
    user_reads = every - {"other_harnesses", "system_health", "trust"} - about_profiles
    dev_reads = user_reads | {"system_health"} | about_profiles
    for role, reads in (("user", user_reads), ("muxxy_dev", dev_reads), ("admin", every)):
        listed = as_planner.get("/v1/config", headers=_as(role))
        assert listed.status_code == 200, (role, listed.text)
        assert {k["kind"] for k in listed.json()["kinds"]} == reads, role
        for name in every:
            for path in (f"/v1/config/{name}", f"/v1/config/{name}/versions"):
                answer = as_planner.get(path, headers=_as(role))
                hidden = 404 if name == "trust" else 403
                assert answer.status_code == (200 if name in reads else hidden), (role, path, answer.text)
        changed = as_planner.put("/v1/config/repos", json={"document": {}}, headers=_as(role))
        if role == "admin":
            assert changed.status_code != 403, changed.text
        else:
            assert changed.status_code == 403 and changed.json()["detail"] == (
                "pat@example.com can read this, but not change it. Only a sysadmin can change it. Ask a sysadmin."
            )
    refused = as_planner.get("/v1/config/other_harnesses", headers=_as("user"))
    assert refused.json()["detail"] == "pat@example.com cannot see this. Only a sysadmin can see it. Ask a sysadmin."
    # A service or an operator key acting for itself names no role, and reads and changes as before.
    for path in ("/v1/config", "/v1/config/repos", "/v1/config/task_policy/versions", "/v1/config/other_harnesses"):
        assert client.get(path).status_code == 200, path


# --- The models document ------------------------------------------------------------------------------


def test_the_models_document_starts_as_what_each_service_read_and_changes_nothing(client, monkeypatch):
    monkeypatch.setenv(store.SOURCE_ENV, "db")
    before = {
        kind: client.get(f"/v1/config/{kind}").json()["document"] for kind in ("tiers", "planning", "task_policy")
    }

    seeded = client.get("/v1/config/ai_models").json()

    assert seeded["version"] == 1 and seeded["note"] == "from the models each service was reading"
    router = seeded["document"]["router"]
    assert "allowed" not in router and all("allowed" not in t for t in router["tiers"])
    assert set(seeded["document"]["allowed"]) == set(ai_models.named(seeded["document"]))
    assert ai_models.overlay("tiers", before["tiers"], seeded["document"]) == before["tiers"]
    assert store.current_document("tiers") == before["tiers"]
    assert store.current_document("task_policy") == before["task_policy"]
    now = store.current_document("planning")
    # The first model of each job is what the service used; the shipped second model follows it.
    assert now["candidate"] == before["planning"]["candidate"] and now["candidates"][0] == now["candidate"]
    assert now["candidates"][1:] == ["harness:pi-plan/openai-responses:gpt-6-sol"]
    for section in ("updates", "overview", "narratives", "similar_goals"):
        assert now[section]["model"] == before["planning"][section]["model"]
    # Every model named is allowed, so the first save is not refused for what was already running.
    assert client.put("/v1/config/ai_models", json={"document": seeded["document"]}).status_code == 200


@pytest.mark.parametrize("job", ai_models.ADDED_LATER)
def test_an_older_models_version_shows_each_added_jobs_default_and_an_admin_can_clear_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, job: str
) -> None:
    monkeypatch.setenv(store.SOURCE_ENV, "db")
    path = "/v1/config/ai_models"
    document = client.get(path).json()["document"]
    shipped = document["jobs"].pop(job)
    assert client.put(path, json={"document": document}).status_code == 200

    older = client.get(path).json()
    assert older["document"]["jobs"][job] == shipped
    assert ai_models.call_models(job) == shipped["models"]

    edited = older["document"]
    edited["jobs"][job]["models"] = []
    assert client.put(path, json={"document": edited}).status_code == 200
    assert client.get(path).json()["document"]["jobs"][job] == {**shipped, "models": []}
    assert ai_models.call_models(job) == []

    rolled_back = client.post(f"{path}/rollback", json={"version": older["version"]})
    assert rolled_back.json()["document"]["jobs"][job] == shipped
    assert ai_models.call_models(job) == shipped["models"]


def test_an_admin_can_remove_and_reorder_a_jobs_fallbacks(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(store.SOURCE_ENV, "db")
    path = "/v1/config/ai_models"
    document = client.get(path).json()["document"]
    job = document["jobs"]["report"]
    first, second = job["models"]
    job["models"] = [first]
    assert client.put(path, json={"document": document}).status_code == 200
    assert ai_models.call_models("report") == [first]
    job["models"] = [second, first]
    assert client.put(path, json={"document": document}).status_code == 200
    assert ai_models.call_models("report") == [second, first]


def test_a_version_saved_with_a_job_of_an_earlier_release_loads_and_an_admin_can_save_and_go_back_to_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(store.SOURCE_ENV, "db")
    path = "/v1/config/ai_models"
    seeded = client.get(path).json()["document"]
    gone = {"chatroom": {"models": ["claude:claude-haiku-4-5"]}, "decision": {"models": []}}
    with db.connect(autocommit=True) as conn:
        older = {**seeded, "jobs": {**seeded["jobs"], **gone}}
        saved = store._insert(conn, "ai_models", older, "op@example.com", "with Agent Chat", "edit", None)

    now = client.get(path).json()
    assert now["version"] == saved["version"] and now["document"] == seeded
    assert ai_models.call_models("report") == seeded["jobs"]["report"]["models"]
    assert client.put(path, json={"document": now["document"]}).status_code == 200
    back = client.post(f"{path}/rollback", json={"version": saved["version"]})
    assert back.status_code == 200 and back.json()["document"] == seeded


def test_a_job_reads_its_models_from_the_models_document_once_saved(client, monkeypatch):
    monkeypatch.setenv(store.SOURCE_ENV, "db")
    from meta_harness.planner import sizing
    from meta_harness.run_service import writing

    document = client.get("/v1/config/ai_models").json()["document"]
    document["jobs"]["report"]["models"] = ["claude:claude-haiku-5-5"]
    document["jobs"]["clean_up"]["models"] = ["claude:claude-haiku-5-5"]
    document["jobs"]["size"]["models"] = []
    document["jobs"]["plan"]["models"] = ["openai-responses:gpt-6-sol", "claude:claude-opus-5-5"]
    # Sol first; each provider keeps a second model, so a user with one key still gets a review.
    reviewers = ["openai-responses:gpt-6-sol", "openai-responses:gpt-5.6-luna", "claude:claude-opus-5-5"]
    document["jobs"]["pr_review"]["models"] = [*reviewers, "claude:claude-sonnet-5-5"]
    saved = client.put("/v1/config/ai_models", json={"document": document})
    assert saved.status_code == 200, saved.text

    planning = store.current_document("planning")
    assert planning["updates"]["model"] == planning["overview"]["model"] == "claude:claude-haiku-5-5"
    assert planning["candidate"] == "harness:pi-plan/openai-responses:gpt-6-sol"
    # Every planning model, in order: a planning task is pinned to them all and tries the next when it must.
    assert planning["candidates"] == [
        "harness:pi-plan/openai-responses:gpt-6-sol",
        "harness:pi-plan/claude:claude-opus-5-5",
    ]
    assert store.current_document("task_policy")["review"]["reviewers"] == [
        f"harness:pi-review/{model}" for model in document["jobs"]["pr_review"]["models"]
    ]
    assert (writing.settings()["engine"], writing.settings()["model"]) == ("claude", "claude-haiku-5-5")
    assert writing.settings()["max_response_tokens"] == 8000, "the file's other settings stay"
    assert not sizing.enabled(), "a size job with no model turns sizing off"


@pytest.mark.parametrize(
    "change, reason",
    [
        (
            lambda d: d["jobs"]["report"]["models"].append("claude:no-such-model"),
            "Report on work uses claude:no-such-model. Pick a text model for this job.",
        ),
        (lambda d: d["jobs"]["plan"].update(models=[]), "Plan a goal has no model"),
        (
            lambda d: d["jobs"]["plan"].update(models=[*d["jobs"]["plan"]["models"][:1], ""]),
            "Plan a goal: model 2 is blank",
        ),
        (lambda d: d["jobs"]["plan"].update(profile="pi-review"), "lacks the create_issue tool"),
        (lambda d: d["jobs"]["pr_review"].update(profile="pi-gone"), "which does not exist"),
        (
            lambda d: d["jobs"]["similar_goals"]["models"].append("openai:text-embedding-3-large"),
            "Search goals takes one model",
        ),
        (
            lambda d: d["jobs"]["plan"].update(models=["openai:text-embedding-3-small"]),
            "Plan a goal uses openai:text-embedding-3-small",
        ),
        (lambda d: d["jobs"]["similar_goals"].update(models=[]), "Search goals has no model"),
        (lambda d: d["jobs"]["report"]["models"].append("claude:claude-opus-4-1"), "its provider no longer runs"),
        (lambda d: d["jobs"].update(dance={"models": ["claude:claude-opus-5-5"]}), "jobs.dance is not a job"),
    ],
)
def test_a_models_document_is_refused_with_what_to_do(client, change, reason):
    document = client.get("/v1/config/ai_models").json()["document"]
    change(document)

    refused = client.put("/v1/config/ai_models", json={"document": document})

    assert refused.status_code == 422
    assert any(reason in r for r in refused.json()["detail"]["reasons"]), refused.json()


def test_a_coding_model_with_only_the_default_limit_saves_in_a_tier(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A model config/output_limits.json does not name, such as one the gateway listed today, can be saved in a
    coding tier, and the catalog serves the limit its run is sent: the default."""
    edited = copy.deepcopy(client.get(MODELS).json()["document"])
    name = "claude:claude-opus-5-6"
    edited["router"]["tiers"][0]["models"].append(f"harness:pi-lean/{name}")
    limits = json.loads(routing.OUTPUT_LIMITS_PATH.read_text())
    del limits["models"]["claude-opus-5-6"]
    path = tmp_path / "output_limits.json"
    path.write_text(json.dumps(limits))
    monkeypatch.setattr(routing, "OUTPUT_LIMITS_PATH", path)
    current = catalog.parse(json.loads(Path(__file__).with_name("gateway_catalog.json").read_text()))
    monkeypatch.setattr(catalog, "current", lambda conn=None: current)
    assert current.models[name].served()["coding_output_limit"] == 64_000

    save = client.put(MODELS, json={"document": edited})

    assert save.status_code == 200, save.text
    assert f"harness:pi-lean/{name}" in save.json()["document"]["router"]["tiers"][0]["models"]
    assert routing.output_limit("claude-opus-5-6") == 64_000


def test_the_allowed_list_decides_nothing_and_is_filled_with_what_the_version_uses(client: TestClient) -> None:
    """A save never fails over `allowed`. Whatever the caller sends, the saved list is the models the version uses,
    so a service of the release before, which checks a save against it, still works."""
    first = client.get(MODELS).json()["document"]
    edited = copy.deepcopy(first)
    edited["jobs"]["report"]["models"].append("claude:claude-opus-5-6")
    edited["allowed"] = ["claude:no-such-model"]
    edited["router"]["tiers"][0]["allowed"] = ["claude:claude-opus-4-1"]

    saved = client.put(MODELS, json={"document": edited})

    assert saved.status_code == 200, saved.text
    document = saved.json()["document"]
    assert document["allowed"] == ai_models.named(document)
    assert "claude:claude-opus-5-6" in document["allowed"] and "claude:no-such-model" not in document["allowed"]
    assert "allowed" not in document["router"]["tiers"][0]


def test_talk_with_muxxy_off_saves_and_an_older_version_with_an_unused_retired_model_comes_back(
    client: TestClient, model_catalog: catalog.Catalog
) -> None:
    """Two saves the allowed list used to stop. A job that may be off is saved with no model. And going back to a
    version works when it lists a model that has since retired and that no place in it uses."""
    first = client.get(MODELS).json()["document"]
    unused = "claude:claude-opus-5-6"
    with db.connect(autocommit=True) as conn:
        # Version 1 as a release before saved it: its list names a model no place uses.
        conn.execute(
            "UPDATE config.config_version SET document = %s WHERE kind = 'ai_models' AND version = 1",
            (json.dumps({**first, "allowed": [*first["allowed"], unused]}),),
        )
    store._cache.clear()
    off = copy.deepcopy(first)
    off["jobs"]["talk"]["models"] = []

    saved = client.put(MODELS, json={"document": off})

    assert saved.status_code == 200, saved.text
    assert saved.json()["document"]["jobs"]["talk"]["models"] == []
    model_catalog.models[unused] = dataclasses.replace(model_catalog.models[unused], status="retired", selectable=False)
    back = client.post(f"{MODELS}/rollback", json={"version": 1})
    assert back.status_code == 200, back.text
    assert back.json()["document"]["jobs"] == first["jobs"] and unused not in back.json()["document"]["allowed"]


def test_every_model_in_a_tier_is_saved_on_the_tiers_one_profile(client: TestClient) -> None:
    """The page sends a tier's profile once and its models by name alone. The saved form is harness pairs, all on
    that profile, and a tier sent with pairs on two profiles is saved on its first model's."""
    document = client.get(MODELS).json()["document"]
    easy, standard, complex_ = document["router"]["tiers"]
    names = ["claude:claude-opus-5-6", "openai-responses:gpt-6-luna"]
    easy.update(profile="pi-careful", models=names)
    standard["models"] = ["harness:pi-careful/claude:claude-opus-5-5", "harness:pi-lean/claude:claude-sonnet-5-5"]

    saved = client.put(MODELS, json={"document": document})

    assert saved.status_code == 200, saved.text
    tiers = saved.json()["document"]["router"]["tiers"]
    assert tiers[0]["models"] == [f"harness:pi-careful/{name}" for name in names] and "profile" not in tiers[0]
    assert tiers[1]["models"] == [
        "harness:pi-careful/claude:claude-opus-5-5",
        "harness:pi-careful/claude:claude-sonnet-5-5",
    ]
    assert tiers[2] == complex_


def test_a_tier_saved_with_two_profiles_routes_as_saved_until_the_next_save(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = client.get(MODELS).json()["document"]
    mixed = ["harness:pi-lean/claude:claude-sonnet-5-5", "harness:pi-careful/claude:claude-opus-5-5"]
    document["router"]["tiers"][0]["models"] = mixed
    with db.connect(autocommit=True) as conn:
        # A version from before a tier had one profile.
        conn.execute("UPDATE config.config_version SET document = %s WHERE kind = 'ai_models'", (json.dumps(document),))
    store._cache.clear()
    monkeypatch.setenv(store.SOURCE_ENV, "db")

    assert store.current_document("tiers")["tiers"][0]["models"] == mixed
    assert client.get(MODELS).json()["document"]["router"]["tiers"][0]["models"] == mixed

    client.put(MODELS, json={"document": client.get(MODELS).json()["document"]}).raise_for_status()
    assert store.current_document("tiers")["tiers"][0]["models"] == [
        "harness:pi-lean/claude:claude-sonnet-5-5",
        "harness:pi-lean/claude:claude-opus-5-5",
    ]


def test_missing_keys_allow_unrelated_edits_and_moving_away_but_not_restoring_a_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = client.get(MODELS).json()["document"]
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    document["jobs"]["size"]["models"] = []
    client.put(MODELS, json={"document": document}).raise_for_status()
    document["jobs"]["report"]["models"] = ["openai-responses:gpt-6-luna"]
    client.put(MODELS, json={"document": document}).raise_for_status()

    refused = client.post(f"{MODELS}/rollback", json={"version": 2})
    assert refused.status_code == 422
    assert "Report on work uses" in refused.text and "no key for anthropic" in refused.text
    assert client.get(MODELS).json()["version"] == 3


def test_make_active_accepts_the_same_retired_use_but_cannot_restore_one_that_stopped(
    client: TestClient, model_catalog: catalog.Catalog
) -> None:
    path = "/v1/config/ai_models"
    document = client.get(path).json()["document"]
    name = "claude:claude-opus-4-5"
    document["jobs"]["report"]["models"] = [name]
    assert client.put(path, json={"document": document}).status_code == 200, "deprecated models still run"
    model_catalog.models[name] = dataclasses.replace(model_catalog.models[name], status="retired", selectable=False)
    document["jobs"]["size"]["models"] = []
    assert client.put(path, json={"document": document}).status_code == 200
    assert client.post(f"{path}/rollback", json={"version": 2}).status_code == 200
    document["jobs"]["report"]["models"] = ["claude:claude-haiku-4-5"]
    assert client.put(path, json={"document": document}).status_code == 200
    refused = client.post(f"{path}/rollback", json={"version": 2})
    assert refused.status_code == 422
    assert "Report on work uses" in refused.text and "no longer runs" in refused.text


def test_no_catalog_blocks_model_changes_including_make_active(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "/v1/config/ai_models"
    first = client.get(path).json()["document"]
    edited = copy.deepcopy(first)
    edited["jobs"]["plan"]["models"].reverse()
    assert client.put(path, json={"document": edited}).status_code == 200
    monkeypatch.setattr(catalog, "current", lambda conn=None: None)
    assert client.get(path).json()["document"] == edited
    assert client.get(PAGE).json()["known"] == []
    refused = client.put(path, json={"document": first})
    rollback = client.post(f"{path}/rollback", json={"version": 1})
    assert refused.status_code == rollback.status_code == 422
    assert "first complete model list" in refused.text and "first complete model list" in rollback.text
    assert client.get(path).json()["version"] == 2
    assert client.put(path, json={"document": edited}).status_code == 200


def test_only_replacement_and_make_active_can_switch_embeddings(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, model_catalog: catalog.Catalog
) -> None:
    from unittest.mock import Mock

    path = "/v1/config/ai_models"
    first = client.get(path).json()["document"]
    edited = copy.deepcopy(first)
    edited["jobs"]["similar_goals"]["models"] = ["openai:text-embedding-3-large"]
    edited["allowed"] = ai_models.named(edited)
    refused = client.put(path, json={"document": edited})
    assert refused.status_code == 422
    # The console puts a reason that starts with a job's name on that job.
    assert ai_models.EMBEDDING_CHANGE.startswith("Search goals ") and ai_models.EMBEDDING_CHANGE in refused.text
    read = Mock(return_value=model_catalog)
    monkeypatch.setattr(catalog, "current", read)
    update = Mock(return_value=(edited, "Replace the embedding model."))
    with db.connect(autocommit=True) as conn:
        saved = store.change(conn, "ai_models", "op@example.com", update)
    update.assert_called_once_with(first, model_catalog)
    read.assert_called_once_with(conn)
    assert saved["version"] == 2 and saved["document"] == edited
    rolled_back = client.post(f"{path}/rollback", json={"version": 1})
    assert rolled_back.status_code == 200 and rolled_back.json()["document"] == first


def test_change_checks_the_result_before_writing_a_version(client: TestClient) -> None:
    path = "/v1/config/ai_models"
    document = client.get(path).json()["document"]
    document["jobs"]["plan"]["models"] = []
    with db.connect(autocommit=True) as conn, pytest.raises(kinds.ConfigError, match="Plan a goal has no model"):
        store.change(conn, "ai_models", "op@example.com", lambda active, current: (document, "Invalid edit"))
    assert client.get(path).json()["version"] == 1


def test_a_profile_a_job_runs_on_cannot_be_removed(client):
    profiles = client.get("/v1/config/profiles").json()["document"]
    del profiles["profiles"]["pi-plan"]

    refused = client.put("/v1/config/profiles", json={"document": profiles})

    assert refused.status_code == 422
    assert any("plan still runs on the profile pi-plan" in r for r in refused.json()["detail"]["reasons"])


@pytest.mark.parametrize("beside", [{}, {"enabled": True, "cutoff": 0.7, "most": 3}], ids=["alone", "with the rest"])
def test_a_planning_configuration_saves_and_loads_with_the_embedding_model_alone_or_with_what_was_beside_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, beside: dict[str, Any]
) -> None:
    from meta_harness.planner import goal_search, planning

    monkeypatch.setenv(store.SOURCE_ENV, "db")
    path = "/v1/config/planning"
    document = client.get(path).json()["document"]
    assert document["similar_goals"] == {"model": SEARCH}
    document["similar_goals"] |= beside
    saved = client.put(path, json={"document": document})
    assert saved.status_code == 200, saved.text
    assert client.get(path).json()["document"] == document
    for module in (planning, goal_search):
        module.check_settings()
    assert goal_search.embedding_model() == SEARCH


@pytest.mark.parametrize("inherited", [None, "openai:text-embedding-3-large"])
@pytest.mark.usefixtures("extra_model_providers")
def test_the_planner_and_page_use_the_same_inherited_embedding_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, inherited: str | None
) -> None:
    """Production's case: a planning configuration saved before the embedding setting uses the file's model.
    The models document made from it has none for that job, and must not blank the file's: the planner
    refused to start."""
    from meta_harness.planner import completing, drafting, goal_search, planning, sizing

    monkeypatch.setenv(store.SOURCE_ENV, "db")
    saved = client.get("/v1/config/planning").json()["document"]
    if inherited:
        saved["similar_goals"]["model"] = inherited
    else:
        saved.pop("similar_goals", None)
    for section in ("overview", "narratives"):
        saved.pop(section, None)
    assert client.put("/v1/config/planning", json={"document": saved}).status_code == 200
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM config.active WHERE kind = 'ai_models'")
        conn.execute("DELETE FROM config.config_version WHERE kind = 'ai_models'")
    store._cache.clear()
    # The document as the first deploy made it, before the file's embedding model was read into it.
    made = client.get("/v1/config/ai_models").json()["document"]
    expected = inherited or "openai:text-embedding-3-small"
    made["allowed"].remove(expected)
    made["jobs"]["similar_goals"]["models"] = []
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE config.config_version SET document = %s WHERE kind = 'ai_models'", (json.dumps(made),))
    store._cache.clear()

    for module in (drafting, sizing, completing, planning, goal_search):
        module.check_settings()
    assert goal_search.embedding_model() == expected
    path = "/v1/config/ai_models"
    document = client.get(path).json()["document"]
    assert document["jobs"]["similar_goals"]["models"] == [expected]
    assert expected in document["allowed"]
    assert client.get(f"{path}/versions").json()["versions"][0]["document"] == document
    assert client.put(path, json={"document": document}).status_code == 200
    assert goal_search.embedding_model() == expected
    document["jobs"]["similar_goals"]["models"] = ["voyage:voyage-4"]
    refused = client.put(path, json={"document": document})
    assert refused.status_code == 422 and ai_models.EMBEDDING_CHANGE in refused.text
    restored = client.post(f"{path}/rollback", json={"version": 1})
    assert restored.json()["document"]["jobs"]["similar_goals"]["models"] == [expected]


def test_an_inherited_embedding_tracks_planning_until_the_models_document_is_saved(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(store.SOURCE_ENV, "db")
    path = "/v1/config/ai_models"
    older = client.get(path).json()["document"]
    older["jobs"]["similar_goals"]["models"] = []
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE config.config_version SET document = %s WHERE kind = 'ai_models'", (Jsonb(older),))
    assert ai_models.call_models("similar_goals") == ["openai:text-embedding-3-small"]
    planning = client.get("/v1/config/planning").json()["document"]
    planning["similar_goals"]["model"] = "openai:text-embedding-3-large"
    client.put("/v1/config/planning", json={"document": planning}).raise_for_status()
    assert ai_models.call_models("similar_goals") == ["openai:text-embedding-3-large"]
    explicit = client.get(path).json()["document"]
    client.put(path, json={"document": explicit}).raise_for_status()
    client.post("/v1/config/planning/rollback", json={"version": 1}).raise_for_status()
    assert ai_models.call_models("similar_goals") == ["openai:text-embedding-3-large"]


def test_the_turns_a_task_may_use_by_size_are_checked_on_save_and_default_when_left_out(monkeypatch):
    from meta_harness import fallback
    from meta_harness.config import kinds, store

    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    assert kinds.check_turn_limits(None) == [] and kinds.check_turn_limits({"medium": 150}) == []
    reasons = kinds.check_turn_limits({"medium": 1.5, "huge": 5, "small": True})
    assert len(reasons) == 3 and all(r.startswith("max_turns_by_size") for r in reasons)
    assert kinds.check_turn_limits({"medium": 0}) == [], "the Advanced settings hold its range: here only its type"
    assert kinds.check_turn_limits([1]) != []
    # The limit moved to the Advanced settings, which a reader asks.
    documents: dict = {"advanced": {}}
    monkeypatch.setattr(store, "current_document", lambda kind: documents.get(kind, {}))
    assert kinds.max_turns_for("medium") == 200, "left out: the default"
    documents["advanced"] = {"max_turns_by_size": {"medium": 150}}
    assert kinds.max_turns_for("medium") == 150
    documents["advanced"] = {"max_turns_by_size": {"medium": "lots"}}
    assert kinds.max_turns_for("medium") == 200
    assert kinds.max_turns_for(None) is None, "a task with no sized issue has no turn limit"
    shipped = kinds.KINDS["task_policy"].seed()
    assert shipped["max_turns_by_size"] == kinds.DEFAULT_MAX_TURNS and kinds.check_task_policy(shipped) == []


def test_a_tiers_save_is_refused_while_services_read_the_tiers_from_ai_models(client):
    """2026-12-06: the easy tier was saved to tiers v4, and production kept routing on two tiers, since services
    read the AI models router. A save nobody reads is refused, with where to save instead."""
    document = copy.deepcopy(client.get("/v1/config/tiers").json()["document"])
    document["tiers"][0]["thinking"] = "high"

    refused = client.put("/v1/config/tiers", json={"document": document})

    assert refused.status_code == 409
    assert "Configuration, AI models" in str(refused.json()["detail"])
    assert client.get("/v1/config/tiers").json()["version"] == 1
    assert client.post("/v1/config/tiers/rollback", json={"version": 1}).status_code == 409
