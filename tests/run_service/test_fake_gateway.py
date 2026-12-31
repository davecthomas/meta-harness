"""The fake HTTP Gateway's scripted runs, which the zero-cost end-to-end check depends on."""

import asyncio
import re
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer

import httpx
import pytest
from jsonschema import Draft202012Validator

from meta_harness import ai, environment, issue_text, spend
from meta_harness.outbound import findings
from meta_harness.planner import completing, sizing
from meta_harness.run_service import fake_gateway
from meta_harness.work import Work


def _grant(run_id: str) -> dict:
    return {"run_id": run_id, "turns": 0, "engine": "claude", "model": "m"}


def test_a_run_writes_the_file_then_says_it_is_done():
    first = fake_gateway.scripted_turn(_grant("run-task-a:run-1"), [{"role": "user", "content": "do it"}], ["write"])
    assert first["tool_calls"][0]["name"] == "write"
    assert first["tool_calls"][0]["input"]["content"] == fake_gateway.EXPECTED_TEXT
    result = {"type": "tool_result", "tool_call_id": "call_1", "result": "ok", "is_error": False}
    done = fake_gateway.scripted_turn(_grant("run-task-a:run-1"), [result])
    assert done["finish_reason"] == "complete"


def test_a_review_run_submits_a_verdict_and_a_tasks_later_reviews_are_clean(monkeypatch):
    monkeypatch.setattr(fake_gateway, "FIRST_REVIEW", "changes")
    monkeypatch.setattr(fake_gateway, "REVIEWED", set())
    tools = ["read", "bash", "submit_review"]

    first = fake_gateway.scripted_turn(_grant("run-task-b:run-2"), [], tools)["tool_calls"][0]
    later = fake_gateway.scripted_turn(_grant("run-task-b:run-4"), [], tools)["tool_calls"][0]
    other = fake_gateway.scripted_turn(_grant("run-task-c:run-2"), [], tools)["tool_calls"][0]

    assert first["name"] == "submit_review" and first["input"]["verdict"] == "changes"
    assert first["input"]["findings"], "a changes verdict carries a finding"
    assert later["input"]["verdict"] == "clean"
    assert other["input"]["verdict"] == "changes", "each task's first review gets FAKE_FIRST_REVIEW"


def test_a_fix_run_changes_the_file_so_its_publish_has_a_new_commit():
    prompt = [{"role": "user", "content": "You are fixing a pull request in the repository /tmp/origin.git."}]

    call = fake_gateway.scripted_turn(_grant("run-task-d:run-3"), prompt, ["write"])["tool_calls"][0]

    assert call["input"]["content"] == fake_gateway.FIXED_TEXT != fake_gateway.EXPECTED_TEXT


def _checks_prompt() -> list[dict]:
    text = f"--- task ---\nCheck the sandbox. {fake_gateway.CHECKS_MARKER} uv sync && uv run pytest -q\n--- end of task ---"
    return [{"role": "user", "content": [{"type": "text", "text": text}]}]


def test_a_checks_run_runs_its_command_with_bash_then_records_that_it_passed():
    grant = _grant("run-task-e:run-1")
    prompt = _checks_prompt()

    first = fake_gateway.scripted_turn(grant, prompt, ["bash", "write"])
    assert first["finish_reason"] == "tool_use"
    assert first["tool_calls"][0]["name"] == "bash"
    assert first["tool_calls"][0]["input"] == {
        "command": f"uv sync && uv run pytest -q && echo {fake_gateway.CHECKS_OK}"
    }

    output = {
        "type": "tool_result",
        "tool_call_id": "call_1",
        "result": {"output": f"12 passed\n{fake_gateway.CHECKS_OK}\n"},
        "is_error": False,
    }
    second = fake_gateway.scripted_turn(grant, [*prompt, output], ["bash", "write"])["tool_calls"][0]
    assert second["name"] == "write" and second["input"]["path"] == fake_gateway.CHECKS_FILE
    assert second["input"]["content"].startswith("passed\n") and "12 passed" in second["input"]["content"]

    written = {"type": "tool_result", "tool_call_id": "call_2", "result": {"output": "ok"}, "is_error": False}
    done = fake_gateway.scripted_turn(grant, [*prompt, output, written], ["bash", "write"])
    assert done["finish_reason"] == "complete" and not done["tool_calls"]


def test_a_checks_run_whose_command_failed_records_that_with_its_output():
    prompt = _checks_prompt()
    failed = {
        "type": "tool_result",
        "tool_call_id": "call_1",
        "result": {"output": "sh: tsc: not found"},
        "is_error": True,
    }
    call = fake_gateway.scripted_turn(_grant("run-task-f:run-1"), [*prompt, failed], ["bash", "write"])["tool_calls"][0]
    assert call["input"]["content"].startswith("failed\n") and "tsc: not found" in call["input"]["content"]

    # Output that never reached the end marker is a failure too, whatever the tool said.
    cut = {"type": "tool_result", "tool_call_id": "call_1", "result": {"output": "12 passed"}, "is_error": False}
    call = fake_gateway.scripted_turn(_grant("run-task-g:run-1"), [*prompt, cut], ["bash", "write"])["tool_calls"][0]
    assert call["input"]["content"].startswith("failed\n")


def test_a_checks_tasks_review_run_still_submits_a_verdict(monkeypatch):
    monkeypatch.setattr(fake_gateway, "REVIEWED", set())
    call = fake_gateway.scripted_turn(_grant("run-task-h:run-2"), _checks_prompt(), ["read", "bash", "submit_review"])
    assert call["tool_calls"][0]["name"] == "submit_review"


def test_a_spend_limit_the_http_gateway_would_refuse_is_refused_and_the_unbounded_one_is_granted():
    from meta_harness.run_service.shared import DEFAULT_SPEND_LIMIT_USD, TASK_SPEND_CEILING_USD

    grants = fake_gateway.Grants()

    def issue(run_id: str, limit: str) -> int:
        body = {"run_id": run_id, "engine": "claude", "model": "m", "spend_limit_usd": limit}
        return grants.issue(body)[0]

    assert issue("r-1", "1000000.00") == 422, "seven digits before the point: the HTTP Gateway refuses it"
    assert issue("r-2", "ten") == 422
    assert issue("r-3", TASK_SPEND_CEILING_USD) == 200, "what a task gets under the track budget policy"
    assert issue("r-4", DEFAULT_SPEND_LIMIT_USD) == 200


def test_a_planning_run_drafts_its_tasks_in_the_goals_first_repo_then_says_it_is_done():
    grant = {"run_id": "t-plan:1", "engine": "claude", "model": "m", "turns": 0}
    prompt = "The goal's repositories: /tmp/origin.git, o/b. /workspace holds /tmp/origin.git. Every new task names one of them."
    tools = ["read", "bash", "create_issue", "plan_issue", "plan_summary"]

    first = fake_gateway.scripted_turn(grant, [{"role": "user", "content": prompt}], tools)

    assert first["finish_reason"] == "tool_use"
    assert [c["name"] for c in first["tool_calls"]] == ["create_issue", "create_issue", "plan_summary"]
    drafts = [c["input"] for c in first["tool_calls"][:2]]
    assert [d["draft_id"] for d in drafts] == list(fake_gateway.PLAN_DRAFTS)
    assert all(d["repo"] == "/tmp/origin.git" and d["depends_on"] == [] for d in drafts)
    # Each is complete, as the planning prompt asks, so approving the plan drafts nothing.
    assert all(
        issue_text.lacking(issue_text.acceptance_checks(d["body"]), issue_text.issue_paths(d["body"])) == []
        for d in drafts
    )

    result = {"type": "tool_result", "tool_call_id": "call_1_0", "result": {"text": "Recorded"}, "is_error": False}
    last = fake_gateway.scripted_turn(grant, [{"role": "user", "content": prompt}, result], tools)
    assert (last["finish_reason"], last["tool_calls"]) == ("complete", [])


def test_a_structured_answer_is_the_least_its_schema_allows():
    schema = {
        "type": "object",
        "properties": {
            "size": {"type": "string", "enum": ["small", "large"]},
            "headline": {"type": "string"},
            "needs_you": {"type": "array", "items": {"type": "object"}},
            "count": {"type": "integer"},
            "done": {"type": "boolean"},
        },
    }
    assert fake_gateway.from_schema(schema) == {
        "size": "small",
        "headline": "Fake headline",
        "needs_you": [],
        "count": 1,
        "done": False,
    }


def test_a_findings_writer_gets_its_lines_and_no_answers():
    """The writer of a finding's plain lines must fill each field of its schema, and may say null for the answers."""
    answer = fake_gateway.structured(findings.SCHEMA)

    Draft202012Validator(findings.SCHEMA).validate(answer)
    assert answer == {"purpose": "Fake purpose", "problem": "Fake problem", "fix": "Fake fix", "options": None}


def test_a_sizing_answer_is_small_so_the_issue_builder_splits_none_of_a_planned_goals_tasks():
    """A task sized large would be split into parts the zero-cost check does not plan for (planner/issue_builder.py)."""
    assert fake_gateway.structured(sizing.SIZE_SCHEMA)["size"] == "small"


def test_a_call_that_drafts_what_an_issue_lacks_gets_parts_the_issue_builder_files():
    """An empty answer would leave the issue incomplete, and the issue builder would file nothing."""
    data = fake_gateway.structured(completing.FIX_SCHEMA)
    data = {**data, "paths": completing.existing(data["paths"], [fake_gateway.REPO_FILE])}
    parts = {part: completing.draft_text(part, data) for part in completing.PARTS}

    assert parts == {
        "acceptance_checks": f"- `test -s {fake_gateway.EXPECTED_FILE}`",
        "paths": f"Paths: {fake_gateway.REPO_FILE}",
        "testable_outcome": f"{fake_gateway.EXPECTED_FILE} holds a greeting.",
    }
    # A call asks for the parts the issue lacks alone, and gets those alone.
    assert fake_gateway.structured(completing.schema_for(["paths"])) == {"paths": [fake_gateway.REPO_FILE]}
    other = {"type": "object", "properties": {"paths": {"type": "array"}, "title": {"type": "string"}}}
    assert fake_gateway.structured(other) == {"paths": [], "title": "Fake title"}


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The fake on a port of this machine, as the services' gateway."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), fake_gateway.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GATEWAY_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("GATEWAY_API_KEY", fake_gateway.API_KEY)
    yield
    server.shutdown()
    server.server_close()


def test_a_services_calls_are_told_which_call_each_was(
    served: None, monkeypatch: pytest.MonkeyPatch, spend_in_memory: spend.Memory
) -> None:
    async def ask() -> ai.Answer:
        work = Work.for_deployment("a test")
        return await ai.ask(work, "report", "claude:m", "system", "prompt", {"type": "object"}, max_tokens=5)

    first, second = asyncio.run(ask()), asyncio.run(ask())
    monkeypatch.setenv("GATEWAY_API_KEY", "wrong")
    with pytest.raises(ai.AiError, match="unknown API key"):
        asyncio.run(ask())

    called = [tried.call for tried in spend_in_memory.tries]
    assert called[:2] == [first.call, second.call] and spend_in_memory.tries[2].status == spend.FAILED
    assert len({call.request_id for call in called}) == 3
    assert all(re.fullmatch(r"[0-9a-f]{32}", call.request_id) for call in called)
    assert (first.call.provider, first.call.model_version) == ("fake-claude", "m-20260101")
    assert (first.call.served_by, first.call.fell_back) == ("claude:m", False)
    assert first.call.response_id and first.call.response_id != second.call.response_id


@pytest.mark.parametrize("key, status", [(fake_gateway.API_KEY, 200), ("wrong", 401)])
def test_an_answer_and_an_error_hold_the_id_their_header_names(served: None, key: str, status: int) -> None:
    said = httpx.post(
        f"{environment.GATEWAY_URL()}/v1/structured",
        json={"engine": "claude", "model": "m", "prompt": "p", "response_schema": {"type": "object"}},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert said.status_code == status, said.text
    assert said.json()["request_id"] == said.headers["X-Request-Id"] != ""


def test_a_turn_names_the_model_that_answered():
    turn = fake_gateway.scripted_turn(_grant("run-task-i:run-1"), [])
    assert (turn["engine"], turn["model"], turn["provider_reported_model"]) == ("claude", "m", "m-20260101")
    assert turn["provider"] and turn["provider_response_id"] and turn["served_by_fallback"] is False


def test_grants_kept_in_a_file_survive_a_restart(tmp_path):
    path = str(tmp_path / "grants.json")
    body = {"run_id": "run-task-e:run-1", "engine": "claude", "model": "m", "spend_limit_usd": "0.5"}
    first = fake_gateway.Grants(path)
    _, issued = first.issue(body)
    first.charge(first.by_key(issued["grant_key"]))

    second = fake_gateway.Grants(path)
    grant = second.by_key(issued["grant_key"])
    assert grant is not None and grant["spent_usd"] == str(fake_gateway.TURN_USD)
    assert second.by_key("rg_unknown") is None
    assert second.revoke("run-task-e:run-1")["revoked"]
    assert fake_gateway.Grants(path).by_key(issued["grant_key"]) is None
