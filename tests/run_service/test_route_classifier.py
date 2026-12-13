"""Which classifier picked a task's tier is kept: the main one, or a fallback when it could not answer
(docs/technical-design.md). The router itself, and its fallbacks, are ai-api-unified's."""

import asyncio
import json
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from ai_api_unified.classification.ai_openai_decisions_classifier import DECISIONS_DEFAULT_MODEL
from ai_api_unified.routing.route_decision import AIRouteDecision
from temporalio.testing import ActivityEnvironment

from meta_harness.run_service import activities, routing, task_activities
from meta_harness.run_service.shared import Candidate, RouteRecord, RouteRequest, RouteResult

ROOT = Path(__file__).resolve().parents[2]


class Router:
    """Answers as the library's router does when OpenAI's classifier failed and Jev picked the tier."""

    config = SimpleNamespace(
        tiers=[SimpleNamespace(name="simple"), SimpleNamespace(name="standard")], on_exhausted="escalate"
    )

    async def aclassify_route(self, prompt, provider_options=None):
        return AIRouteDecision(
            tier="simple", method="classifier", confidence=0.9, candidates=[], classifier_usd=Decimal("0.0001"),
            classifier="jev:jev-latest",
        )  # fmt: skip


def test_the_route_says_which_classifier_picked_the_tier(monkeypatch):
    async def nobody(task_id):
        return None

    monkeypatch.setattr(activities, "_who_pays", nobody)
    monkeypatch.setattr(routing, "router", lambda models=None: Router())

    found = ActivityEnvironment().run(activities.route, RouteRequest(task_id="t-1", prompt="Fix the typo"))
    result = asyncio.run(found) if asyncio.iscoroutine(found) else found

    assert (result.tier, result.method, result.classifier) == ("simple", "classifier", "jev:jev-latest")


def test_the_routing_record_and_the_event_name_the_classifier(monkeypatch):
    stored, sent = [], []
    monkeypatch.setattr(task_activities, "_insert_route", lambda record, labels: stored.append(record.route.classifier))
    monkeypatch.setattr(task_activities.events, "emit", lambda kind, payload, **fields: sent.append((kind, payload)))
    route = RouteResult(
        tier="simple", method="classifier", confidence=0.9,
        candidates=[Candidate(label="harness:p/claude:m", profile_name="p", engine="claude", model="m", profile={})],
        tiers=["simple"], on_exhausted="escalate", classifier_usd="0.0001", config_id=None, classifier="claude:claude-haiku-5-5",
    )  # fmt: skip

    found = ActivityEnvironment().run(
        task_activities.record_route, RouteRecord(task_id="t-1", route_no=1, floor="", ceiling="", route=route)
    )
    asyncio.run(found) if asyncio.iscoroutine(found) else found

    assert stored == ["claude:claude-haiku-5-5"]
    assert sent[0][0] == "task_routed" and sent[0][1]["classifier"] == "claude:claude-haiku-5-5"


def _route() -> RouteResult:
    return RouteResult(
        tier="standard", method="classifier", confidence=0.8, candidates=[], tiers=["standard"],
        on_exhausted="escalate", classifier_usd="0.0001", config_id=None, classifier="claude:claude-haiku-5-5",
    )  # fmt: skip


async def test_a_retried_tasks_first_route_records_a_second_row_and_a_second_event(conn, monkeypatch):
    """Each workflow numbered its routes from 1, so after a retry the store kept the first workflow's row and the
    event service dropped the new event: what read the task's tier read the first workflow's."""
    from meta_harness import migrations
    from meta_harness.run_service import resume_activities

    migrations.apply(conn)
    task_id = f"t-{uuid.uuid4().hex[:10]}"
    # What the event service keeps: one event for each event id.
    sent: dict[str, dict] = {}
    monkeypatch.setattr(
        task_activities.events, "emit", lambda kind, payload, **fields: sent.setdefault(fields["event_id"], payload)
    )

    class Tasks:
        def get(self, asked: str) -> dict:
            return {"id": asked, "repo": "owner/repo", "pr_url": None, "resume": None, "work_began_at": None}

    monkeypatch.setattr(resume_activities, "_tasks", lambda: Tasks())

    await ActivityEnvironment().run(task_activities.record_route, RouteRecord(task_id, 1, "", "", _route()))
    # A person retries it: its new workflow numbers its routes after the ones the task has.
    state = await ActivityEnvironment().run(resume_activities.resume_state, task_id)
    await ActivityEnvironment().run(
        task_activities.record_route, RouteRecord(task_id, state.route_no + 1, "", "", _route())
    )

    rows = conn.execute(
        "SELECT route_no FROM run_service.routing_decision WHERE task_id = %s ORDER BY route_no", (task_id,)
    ).fetchall()
    assert state.route_no == 1 and [r[0] for r in rows] == [1, 2]
    assert [p["route_no"] for p in sent.values()] == [1, 2], "the event service keeps both events"


def test_a_route_from_before_the_field_reads_back_with_no_classifier():
    """A workflow history from before this change holds a route result without the field."""
    route = RouteResult(
        tier="standard", method="default", confidence=None, candidates=[], tiers=["standard"], on_exhausted="fail",
        classifier_usd="0", config_id=None,
    )  # fmt: skip
    assert route.classifier is None


def test_the_shipped_router_falls_back_to_gemini_decisions_then_claude_and_builds_with_no_key(monkeypatch):
    for name in ("GOOGLE_GEMINI_API_KEY", "GOOGLE_API_KEY", "TYPESAFE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    document = json.loads((ROOT / "config" / "models.json").read_text())["router"]

    router = routing._versioned_router(-1, json.dumps(document, sort_keys=True))

    classifier = router.config.classifier
    assert classifier.engine == "openai-decisions"
    assert [(f.engine, f.model) for f in classifier.fallbacks] == [
        ("google-gemini-decisions", "gemini-decision-1"),
        ("claude", "claude-haiku-5-5"),
    ], "each fallback is on its own provider, so one provider's outage leaves the next to answer"


def test_a_classifier_that_names_no_model_runs_its_own_engines_default_model(monkeypatch):
    """The shipped chain's first classifier names no model. It runs OpenAI Decisions' own default model, never the
    model the process names for completions, which belongs to another engine (ai-api-unified 4.12.0)."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("COMPLETIONS_ENGINE", "claude")
    monkeypatch.setenv("COMPLETIONS_MODEL_NAME", "claude-haiku-5-5")
    document = json.loads((ROOT / "config" / "models.json").read_text())["router"]
    document["classifier"] = {**document["classifier"], "engine": "openai-decisions"}
    document["classifier"].pop("model", None)

    router = routing._versioned_router(-2, json.dumps(document, sort_keys=True))

    assert router.classifiers[0] == f"openai-decisions:{DECISIONS_DEFAULT_MODEL}"
