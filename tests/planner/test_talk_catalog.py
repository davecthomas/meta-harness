# Created by Muxxy in run t-d340391b453a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The settings of the talk_find job: config/planner.json's `cutoff` and `most`."""

import pytest

from meta_harness import fallback
from meta_harness.config import ai_models
from meta_harness.planner import talk_catalog


def _file(monkeypatch: pytest.MonkeyPatch, section: object) -> None:
    monkeypatch.setattr(ai_models, "planner_file", lambda: {"talk_find": section})
    fallback.DEFAULTED.clear()


def test_the_shipped_file_sets_both():
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.4, most=5)


def test_good_values_are_read(monkeypatch: pytest.MonkeyPatch):
    _file(monkeypatch, {"cutoff": 0, "most": 2})
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.0, most=2)
    assert not fallback.DEFAULTED


@pytest.mark.parametrize("cutoff", [1.5, -0.1, "high", True, float("nan")])
def test_a_bad_cutoff_falls_back_and_is_recorded(monkeypatch: pytest.MonkeyPatch, cutoff: object):
    _file(monkeypatch, {"cutoff": cutoff, "most": 3})
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.4, most=3)
    assert list(fallback.DEFAULTED) == ["talk_find.cutoff"]


@pytest.mark.parametrize("most", [0, -1, 2.5, "5", True])
def test_a_bad_most_falls_back_and_is_recorded(monkeypatch: pytest.MonkeyPatch, most: object):
    _file(monkeypatch, {"cutoff": 0.5, "most": most})
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.5, most=5)
    assert list(fallback.DEFAULTED) == ["talk_find.most"]


def test_a_missing_key_uses_the_defaults(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ai_models, "planner_file", lambda: {})
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.4, most=5)


# The catalog: the entries it holds, when it reads a service again, and the vectors of their phrases.

import asyncio  # noqa: E402
import logging  # noqa: E402

from meta_harness import ai  # noqa: E402


def _entry(id: str, *phrases: str, **more: object) -> dict:
    return {"id": id, "says": f"It does {id}.", "phrases": list(phrases), "takes": {}, "changes": True, **more}


class Service:
    """A service's `spoken()`, counting the reads."""

    def __init__(self, *entries: dict) -> None:
        self.entries, self.hash, self.reads, self.down = list(entries), "h1", 0, False

    def spoken(self) -> dict:
        self.reads += 1
        if self.down:
            raise ConnectionError("no answer")
        return {"hash": self.hash, "entries": self.entries}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def embedded(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """A stand-in for ai.embed: each call's texts are recorded, and a vector counts a few words."""
    calls: list[list[str]] = []
    words = ["pause", "goal", "export", "stop", "task"]

    async def embed(work, job, model, texts, **_):
        calls.append(list(texts))
        return [[float(w in t) for w in words] for t in texts]

    monkeypatch.setattr(ai, "embed", embed)
    return calls


def test_it_holds_the_planners_routes_and_a_services_and_reads_again_only_after_five_minutes():
    clock, tasks = Clock(), Service(_entry("POST /v1/tasks/{task_id}/stop", "stop {task}", "stop it"))
    planner = Service(_entry("POST /v1/goals/{goal_id}/pause", "pause {goal}"))
    catalog = talk_catalog.Catalog({"planner": planner.spoken, "tasks": tasks.spoken}, clock)
    catalog.refresh()
    assert [one["id"] for one in catalog.entries()] == [
        "POST /v1/goals/{goal_id}/pause",
        "POST /v1/tasks/{task_id}/stop",
    ]
    clock.now += 299
    catalog.refresh()
    assert (planner.reads, tasks.reads) == (1, 1)
    clock.now += 2
    catalog.refresh()
    assert (planner.reads, tasks.reads) == (2, 2)


def test_an_unchanged_hash_makes_no_embedding_call(embedded: list[list[str]]):
    clock, tasks = Clock(), Service(_entry("a", "pause {goal}"))
    catalog = talk_catalog.Catalog({"tasks": tasks.spoken}, clock)
    catalog.refresh()
    asyncio.run(catalog.embed("fake:m"))
    clock.now += 301
    catalog.refresh()
    asyncio.run(catalog.embed("fake:m"))
    assert embedded == [["pause this goal"]]


def test_a_changed_phrase_gets_a_new_vector_and_a_dropped_one_loses_its_vector(embedded: list[list[str]]):
    clock, tasks = Clock(), Service(_entry("a", "pause {goal}", "stop it"))
    catalog = talk_catalog.Catalog({"tasks": tasks.spoken}, clock)
    catalog.refresh()
    asyncio.run(catalog.embed("fake:m"))
    tasks.entries, tasks.hash = [_entry("a", "pause {goal}", "halt it")], "h2"
    clock.now += 301
    catalog.refresh()
    assert catalog.vector("fake:m", "stop it") is None
    assert catalog.vector("fake:m", "pause this goal") is not None
    asyncio.run(catalog.embed("fake:m"))
    assert embedded == [["pause this goal", "stop it"], ["halt it"]]
    assert catalog.vector("fake:m", "halt it") is not None


def test_a_service_that_cannot_be_read_keeps_its_last_entries(caplog: pytest.LogCaptureFixture):
    clock, tasks = Clock(), Service(_entry("a", "pause {goal}"))
    catalog = talk_catalog.Catalog({"tasks": tasks.spoken}, clock)
    catalog.refresh()
    tasks.down = True
    clock.now += 301
    with caplog.at_level(logging.WARNING):
        catalog.refresh()
    assert [one["id"] for one in catalog.entries()] == ["a"]
    assert "tasks" in caplog.text


def test_a_service_never_read_is_left_out_and_the_warning_names_it(caplog: pytest.LogCaptureFixture):
    events = Service()
    events.down = True
    catalog = talk_catalog.Catalog({"events": events.spoken, "planner": Service(_entry("a", "x")).spoken})
    with caplog.at_level(logging.WARNING):
        catalog.refresh()
    assert [one["id"] for one in catalog.entries()] == ["a"]
    assert "events" in caplog.text


def test_a_conversations_pages_are_its_own_and_go_when_it_ends(embedded: list[list[str]]):
    catalog = talk_catalog.Catalog({})
    catalog.set_pages("c1", [_entry("page:goals", "open the goals", kind="page")])
    assert [one["id"] for one in catalog.entries("c1")] == ["page:goals"]
    assert catalog.entries("c2") == []
    asyncio.run(catalog.embed("fake:m", "c1"))
    catalog.drop_pages("c1")
    assert catalog.entries("c1") == []
    assert catalog.vector("fake:m", "open the goals") is None


def test_a_pages_frame_over_the_limits_is_cut_to_300_pages_of_six_phrases_of_80_characters():
    phrases = [f"{n} " + "x" * 100 for n in range(9)]
    page = {"id": "p", "label": "L" * 999, "says": "Opens it.", "phrases": phrases, "address": "/p"}
    kept = talk_catalog.pages_sent({"pages": [{**page, "id": f"p{n}"} for n in range(305)]})
    assert len(kept) == 300
    assert len(kept[0]["phrases"]) == 6 and all(len(phrase) == 80 for phrase in kept[0]["phrases"])
    assert kept[0]["kind"] == "page" and kept[0]["address"] == "/p" and kept[0]["may_open"] is True
    assert kept[0]["label"] == "L" * 300


def test_a_page_with_no_id_sentence_or_address_is_left_out():
    whole = {"id": "p", "says": "Opens it.", "address": "/p", "may_open": False}
    kept = talk_catalog.pages_sent({"pages": [whole, {**whole, "id": ""}, {**whole, "address": ""}, "x"]})
    assert [(one["id"], one["may_open"]) for one in kept] == [("p", False)]
