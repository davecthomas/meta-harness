# Created by the meta-harness in run t-23e7d5ec4fc0:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Every model-written planner channel calls the writing pass, which ends with `said.checked`."""

import inspect

import httpx

from meta_harness.planner import narratives, next_steps, overview, review_run, sizing, updates
from meta_harness.planner.tracker import Issue
from meta_harness.run_service import writing

# Each model-written channel the console shows, with the module whose code writes it.
MODEL_WRITTEN = {
    "goal updates": updates,
    "overview reports and answers": overview,
    "narratives": narratives,
    "next steps": next_steps,
    "plan findings and gaps": review_run,
    "sizing reasons": sizing,
}


def skips_the_pass(source: str) -> bool:
    """Whether a module's source never sends a text through the outbound pipeline, whose deslop stage is the pass:
    with `outbound.prepare`, or with `outbound.plain`, which sends each text of one of Muxxy's own pages to it."""
    return "outbound.prepare(" not in source and "outbound.plain(" not in source


def test_every_model_written_channel_calls_the_writing_pass():
    skipping = [name for name, module in MODEL_WRITTEN.items() if skips_the_pass(inspect.getsource(module))]
    assert skipping == [], f"these model-written channels skip the writing pass: {skipping}"


def test_a_channel_that_skips_the_pass_is_found():
    assert skips_the_pass("async def write():\n    return model_text\n")
    assert not skips_the_pass("text = await outbound.prepare(text, where)\n")
    assert not skips_the_pass("texts = await outbound.plain(texts, reader=outbound.ENGINEER)\n")


async def test_a_sizing_reason_with_a_commit_hash_is_served_without_it(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    monkeypatch.setattr(writing, "enabled", lambda: True)
    monkeypatch.setattr(writing, "scanner_source", lambda: "")
    monkeypatch.setattr(writing, "findings", lambda text, source: [])
    answer = {
        "size": "medium",
        "reasons": ["Commit 0123456789abcdef0123 touched both modules. It spans two modules.", "0123456789abcdef0123"],
        "missing": [],
        "missing_reason": "",
        "split": [],
    }
    transport = httpx.MockTransport(
        lambda r: httpx.Response(200, json={"data": answer, "finish_reason": "complete", "usd_cost": "0"})
    )
    issue = Issue(
        ref="github:o/r#1",
        repo="o/r",
        number=1,
        title="t",
        body="b",
        labels=[],
        state="open",
        paths=["a"],
        checks=["c"],
    )

    sized = await sizing.size_issue(issue, transport)

    assert sized.reasons == ["It spans two modules."]
