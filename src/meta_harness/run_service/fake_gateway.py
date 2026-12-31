"""A fake HTTP Gateway for the zero-cost end-to-end check. It makes no model calls.

    python -m meta_harness.run_service.fake_gateway [--host 127.0.0.1] [--port 8099]

It answers the calls the sample makes to ai-api-unified-http 1.19.0, with
the same paths, status codes and JSON fields:

  GET    /healthz                    service_version "fake"
  GET    /v1/catalog                 a sample of the gateway's offline export
  POST   /v1/run-grants              issue a run grant, or a new key for a live one
  GET    /v1/run-grants/{run_id}     the grant, without its key
  DELETE /v1/run-grants/{run_id}     revoke it and report what it spent
  POST   /v1/conversations/turn      a scripted model turn, on a grant key
  POST   /v1/structured              an answer made from the request's response_schema

As version 3.7.0 does, every answer carries an id of its own in X-Request-Id,
which a turn, a structured answer and an error also hold as request_id. A model's
answer names its provider, its exact version and the provider's id for it.

The scripted run: the first turn asks pi to write hello.txt with
EXPECTED_TEXT, and any turn after a tool result answers that it is done.
The review loop's runs are scripted too. A review run (its tools include
submit_review) submits a verdict: FAKE_FIRST_REVIEW (default clean) for a
task's first review, clean after that. A fix run (its prompt is the fix
prompt) appends a line to hello.txt, so its publish pushes a new commit.
Tool results count only in the HTTP Gateway's neutral shape
({"type": "tool_result", "tool_call_id", "result", "is_error"}), and a
malformed one gets 400, so the check fails if pi sends an engine's own shape.
A task whose text holds CHECKS_MARKER followed by a command is a checks run
(make image-checks): the first turn runs that command with pi's bash tool,
as a task's agent would run its acceptance checks, and the second writes
CHECKS_FILE saying passed or failed, with the end of the command's output.
A planning run (its tools include create_issue) drafts PLAN_DRAFTS, two
complete tasks that depend on nothing, in the first of the goal's repos its
prompt names, and records a summary with plan_summary. A structured call, which
the planner makes to name a goal, size an issue and write its update on a
goal, is answered with the least its response_schema allows: each string
"Fake <its name>", each enum its first value, each list empty. A call that
drafts what an issue lacks (planner/completing.py) is answered with the parts
of FIX_PARTS it asks for, which name a file the repo has: the issue builder
files no issue a model left without its checks or paths.
Each turn takes FAKE_TURN_SECONDS (default 2) and costs TURN_USD, so the
cancel and restart demos have time to act and the spend-limit demo trips
on turn 2. Grants live in memory, or in the FAKE_GATEWAY_GRANTS file. Run grants work as on the real gateway:
the worker authenticates with GATEWAY_API_KEY, pi with the grant key, and a
run that has spent its limit gets 402 run_grant_spend_limit.

A restart (SIGTERM) works as the HTTP Gateway's does: it stops taking new
connections, waits for the calls in flight to answer, and exits. With
FAKE_GATEWAY_GRANTS set to a file path, grants and grant keys are kept in that
file and read back at startup, so a run's grant survives a restart, as it does in
the real gateway's Redis. The grant check is the same either way.

Environment: GATEWAY_API_KEY (default local-dev-key), FAKE_TURN_SECONDS,
FAKE_GATEWAY_GRANTS (optional).
"""

import argparse
import json
import os
import re
import secrets
import signal
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from meta_harness import environment

EXPECTED_FILE = "hello.txt"
EXPECTED_TEXT = "Hello from the fake HTTP Gateway."
TURN_USD = Decimal("0.002")
TURN_SECONDS = float(environment.FAKE_TURN_SECONDS())
FIRST_REVIEW = environment.FAKE_FIRST_REVIEW()
FIX_MARKER = "You are fixing a pull request"
# A checks run: the command after this marker goes to pi's bash tool, and its result into CHECKS_FILE.
CHECKS_MARKER = "Run this command with the bash tool, and nothing else:"
CHECKS_FILE = "image-checks.txt"
# The command ends by printing this, so a pass is told from the output, whatever the tool calls an error.
CHECKS_OK = "MH_CHECKS_OK"
FIXED_TEXT = EXPECTED_TEXT + "\nFixed after review.\n"
API_KEY = environment.GATEWAY_API_KEY() or "local-dev-key"
# The routes a model answers.
MODEL_ROUTES = ("/v1/conversations/turn", "/v1/structured")
GRANT_PATH = re.compile(r"^/v1/run-grants/([^/]+)$")


def log(text: str) -> None:
    print(f"[fake-gateway] {text}", flush=True)


# What the HTTP Gateway accepts as a run grant's spend limit: at most six digits before the decimal point.
SPEND_LIMIT_PATTERN = re.compile(r"[0-9]{1,6}(\.[0-9]{1,12})?")


class Grants:
    """Run grants in memory, keyed by run id, with each grant key pointing at its run."""

    def __init__(self, path: str | None = None) -> None:
        self.lock = threading.Lock()
        self.grants: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, str] = {}
        self.path = path
        if path and os.path.exists(path):
            with open(path) as handle:
                saved = json.load(handle)
            self.grants, self.keys = saved["grants"], saved["keys"]

    def save(self) -> None:
        """Writes the grants to the file, if there is one. The caller holds the lock."""
        if not self.path:
            return
        temporary = f"{self.path}.{os.getpid()}.tmp"
        with open(temporary, "w") as handle:
            json.dump({"grants": self.grants, "keys": self.keys}, handle)
        os.replace(temporary, self.path)

    def issue(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        run_id = str(body.get("run_id", ""))
        if not run_id:
            return 422, {"detail": "run_id is required"}
        # The HTTP Gateway's own rule for a spend limit, so a limit it would refuse fails here too.
        if not SPEND_LIMIT_PATTERN.fullmatch(str(body.get("spend_limit_usd", ""))):
            return 422, {"detail": f"spend_limit_usd should match pattern '{SPEND_LIMIT_PATTERN.pattern}'"}
        terms = (str(body.get("engine")), str(body.get("model")), str(Decimal(str(body.get("spend_limit_usd")))))
        key = "rg_" + secrets.token_urlsafe(32)
        with self.lock:
            grant = self.grants.get(run_id)
            created = grant is None
            if grant and (grant["engine"], grant["model"], grant["spend_limit_usd"]) != terms:
                return 409, {"detail": f"run {run_id} already has a grant with other terms"}
            if grant is None:
                expires = datetime.now(UTC) + timedelta(seconds=int(body.get("ttl_seconds", 900)))
                grant = {
                    "run_id": run_id,
                    "engine": terms[0],
                    "model": terms[1],
                    "spend_limit_usd": terms[2],
                    "spent_usd": "0",
                    "expires_at": expires.isoformat(timespec="seconds"),
                    "turns": 0,
                }
                self.grants[run_id] = grant
            self.keys[key] = run_id
            self.save()
            return 200, {**self.public(grant), "grant_key": key, "created": created}

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self.lock:
            grant = self.grants.get(run_id)
            return self.public(grant) if grant else None

    def revoke(self, run_id: str) -> dict[str, Any]:
        with self.lock:
            grant = self.grants.pop(run_id, None)
            for key in [k for k, v in self.keys.items() if v == run_id]:
                del self.keys[key]
            self.save()
        return {"run_id": run_id, "revoked": grant is not None, "spent_usd": grant["spent_usd"] if grant else "0"}

    def by_key(self, key: str) -> dict[str, Any] | None:
        with self.lock:
            run_id = self.keys.get(key)
            return self.grants.get(run_id) if run_id else None

    def charge(self, grant: dict[str, Any]) -> None:
        with self.lock:
            grant["spent_usd"] = str(Decimal(grant["spent_usd"]) + TURN_USD)
            self.save()

    @staticmethod
    def public(grant: dict[str, Any]) -> dict[str, Any]:
        return {k: grant[k] for k in ("run_id", "engine", "model", "spend_limit_usd", "spent_usd", "expires_at")}


GRANTS = Grants(environment.FAKE_GATEWAY_GRANTS() or None)


def tool_result_problem(messages: list[Any]) -> str | None:
    """What is wrong with the first malformed neutral tool result, as the real gateway checks it."""
    for index, message in enumerate(messages):
        if not (isinstance(message, dict) and message.get("type") == "tool_result" and "role" not in message):
            continue
        unknown = set(message) - {"type", "tool_call_id", "result", "is_error"}
        if unknown:
            return f"messages[{index}] (a tool_result) has unknown fields {sorted(unknown)}"
        if not isinstance(message.get("tool_call_id"), str) or not message["tool_call_id"]:
            return f"messages[{index}] (a tool_result) needs tool_call_id"
        if not isinstance(message.get("result"), dict):
            return f"messages[{index}] (a tool_result) needs result as a JSON object"
        if not isinstance(message.get("is_error", False), bool):
            return f"messages[{index}] (a tool_result) needs is_error as true or false"
    return None


def has_tool_result(messages: list[Any]) -> bool:
    """True once pi has sent back a tool result in the HTTP Gateway's neutral shape."""
    return any(isinstance(m, dict) and m.get("type") == "tool_result" and "role" not in m for m in messages)


def _strings(value: Any) -> list[str]:
    """Every string anywhere in a JSON value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def checks_command(messages: list[Any]) -> str | None:
    """The command a checks run names: the rest of the line after CHECKS_MARKER in the task's text."""
    for text in _strings([m for m in messages if not (isinstance(m, dict) and m.get("type") == "tool_result")]):
        if CHECKS_MARKER in text:
            return text.split(CHECKS_MARKER, 1)[1].strip().splitlines()[0].strip() or None
    return None


def checks_turn(command: str, messages: list[Any], turn: int) -> tuple[str | None, list[dict[str, Any]]]:
    """A checks run's next step: run the command, then record how it went, then say so. Returns (text, calls)."""
    results = [m for m in messages if isinstance(m, dict) and m.get("type") == "tool_result" and "role" not in m]
    if not results:
        return None, [{"id": f"call_{turn}", "name": "bash", "input": {"command": f"{command} && echo {CHECKS_OK}"}}]
    if len(results) == 1:
        output = "\n".join(_strings(results[0].get("result")))
        passed = CHECKS_OK in output and not results[0].get("is_error", False)
        content = f"{'passed' if passed else 'failed'}\n\n{command}\n\n{output[-6000:]}\n"
        return None, [{"id": f"call_{turn}", "name": "write", "input": {"path": CHECKS_FILE, "content": content}}]
    return f"Done. I wrote {CHECKS_FILE}.", []


# What a planning run drafts: each a task whose check the scripted run meets by writing EXPECTED_FILE. Each names an
# area of its own on its Paths: line, so the scheduler runs them side by side (scheduler/admission.py): with one area
# the second would wait for the first's pull request to close, which the check's goal leaves to a person.
PLAN_DRAFTS = ("greeting", "second-greeting")
PLAN_SUMMARY = "Two small tasks, each writing the greeting file. Neither waits on the other."
PLAN_REPOS = re.compile(r"The goal's repositories: (.+?)\. /workspace holds")


def plan_calls(messages: list[Any], turn: int) -> list[dict[str, Any]]:
    """A planning run's tool calls: one create_issue for each of PLAN_DRAFTS, then plan_summary."""
    found = next((m for text in _strings(messages) if (m := PLAN_REPOS.search(text))), None)
    repo = found.group(1).split(", ")[0] if found else ""
    calls = [
        {
            "id": f"call_{turn}_{index}",
            "name": "create_issue",
            "input": {
                "draft_id": draft_id,
                "repo": repo,
                "title": f"Write the {draft_id.replace('-', ' ')}",
                "body": f"Create {EXPECTED_FILE} with one short friendly greeting.\n\nPaths: {draft_id}\n\n"
                f"## Acceptance checks\n\n- test -s {EXPECTED_FILE}",
                "labels": [],
                "depends_on": [],
            },
        }
        for index, draft_id in enumerate(PLAN_DRAFTS)
    ]
    summary = {"id": f"call_{turn}_summary", "name": "plan_summary", "input": {"summary": PLAN_SUMMARY, "gaps": []}}
    return [*calls, summary]


# A file every repo of the check has from its first commit (stack.sh's make_origin).
REPO_FILE = "README.md"
# The answer to a call that drafts what an issue lacks: its acceptance checks, its paths and its outcome. A drafted
# path the repo does not have is dropped, as it is from a model's answer.
FIX_PARTS = {
    "acceptance_checks": [f"test -s {EXPECTED_FILE}"],
    "paths": [REPO_FILE],
    "testable_outcome": f"{EXPECTED_FILE} holds a greeting.",
}


def structured(schema: Any) -> Any:
    """A structured call's answer: for a call that drafts what an issue lacks, whose schema holds the parts it asks for
    and nothing else, those of FIX_PARTS. Else from_schema."""
    asked = set(schema.get("properties") or {}) if isinstance(schema, dict) else set()
    if asked and asked <= set(FIX_PARTS):
        return {part: value for part, value in FIX_PARTS.items() if part in asked}
    return from_schema(schema)


def from_schema(schema: Any, name: str = "answer") -> Any:
    """The least a JSON schema allows, for a structured call's answer: no model is asked."""
    if not isinstance(schema, dict):
        return None
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        return {key: from_schema(value, key) for key, value in (schema.get("properties") or {}).items()}
    if kind == "array":
        return []
    if kind == "string":
        return f"Fake {name.replace('_', ' ')}"
    if kind in ("integer", "number"):
        return 1
    if kind == "boolean":
        return False
    return None


# The tasks (workflow ids) whose first review has been given, so each task's later reviews are clean.
REVIEWED: set[str] = set()


def review_call(grant: dict[str, Any]) -> dict[str, Any]:
    """A submit_review call: the first review of a task gets FAKE_FIRST_REVIEW, the rest clean."""
    task = grant["run_id"].rsplit(":", 1)[0]
    verdict = FIRST_REVIEW if task not in REVIEWED else "clean"
    REVIEWED.add(task)
    findings = [] if verdict == "clean" else [{"path": EXPECTED_FILE, "line": 1, "body": "Say that it was fixed."}]
    summary = "The change does the task." if verdict == "clean" else "One change is needed."
    arguments = {"verdict": verdict, "summary": summary, "findings": findings}
    return {"id": f"call_{grant['turns']}", "name": "submit_review", "input": arguments}


def answered_by(engine: Any, model: Any) -> dict[str, Any]:
    """What an answer says of the call that made it."""
    return {
        "engine": engine,
        "model": model,
        "provider": f"fake-{engine}",
        "provider_reported_model": f"{model}-20260101",
        "provider_response_id": f"msg_{secrets.token_hex(8)}",
        "served_by_fallback": False,
    }


def scripted_turn(grant: dict[str, Any], messages: list[Any], tools: list[str] | None = None) -> dict[str, Any]:
    grant["turns"] += 1
    usage = {
        "input_tokens": 1000,
        "output_tokens": 50,
        "cached_input_tokens": 0,
        "cache_write_5m_tokens": 0,
        "cache_write_1h_tokens": 0,
        "total_tokens": 1050,
    }
    base = {
        "usage": usage,
        "usd_cost": str(TURN_USD),
        "cache_hit": False,
        "conversation_token": f"fake-{grant['run_id']}-{grant['turns']}",
        **answered_by(grant["engine"], grant["model"]),
    }
    command = checks_command(messages)
    if command and "submit_review" not in (tools or []):
        text, calls = checks_turn(command, messages, grant["turns"])
        return {**base, "text": text, "tool_calls": calls, "finish_reason": "tool_use" if calls else "complete"}
    if "create_issue" in (tools or []):
        calls = [] if has_tool_result(messages) else plan_calls(messages, grant["turns"])
        text = None if calls else "Done. The plan is recorded."
        return {**base, "text": text, "tool_calls": calls, "finish_reason": "tool_use" if calls else "complete"}
    if has_tool_result(messages):
        return {**base, "text": f"Done. I wrote {EXPECTED_FILE}.", "tool_calls": [], "finish_reason": "complete"}
    if "submit_review" in (tools or []):
        return {**base, "text": None, "tool_calls": [review_call(grant)], "finish_reason": "tool_use"}
    content = FIXED_TEXT if FIX_MARKER in json.dumps(messages) else EXPECTED_TEXT
    call = {"id": f"call_{grant['turns']}", "name": "write", "input": {"path": EXPECTED_FILE, "content": content}}
    return {**base, "text": None, "tool_calls": [call], "finish_reason": "tool_use"}


class Handler(BaseHTTPRequestHandler):
    server_version = "fake-gateway"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, status: int, body: dict[str, Any]) -> None:
        request_id = uuid.uuid4().hex
        if status >= 400 or self.path in MODEL_ROUTES:
            body = {**body, "request_id": request_id}
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("X-Request-Id", request_id)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _bearer(self) -> str:
        header = self.headers.get("authorization", "")
        return header[7:] if header.startswith("Bearer ") else ""

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("content-length") or 0)
        try:
            parsed = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def do_GET(self) -> None:
        if self.path == "/v1/catalog":
            if self._bearer() != API_KEY:
                return self._send(401, {"detail": "unknown API key"})
            sample = Path(__file__).resolve().parents[3] / "tests/config/gateway_catalog.json"
            return self._send(200, json.loads(sample.read_text(encoding="utf-8")))
        if self.path == "/healthz":
            return self._send(
                200, {"status": "ok", "service_version": "fake", "api_version": "v1", "library_version": "none"}
            )
        match = GRANT_PATH.match(self.path)
        if match:
            if self._bearer() != API_KEY:
                return self._send(401, {"detail": "unknown API key"})
            grant = GRANTS.get(match.group(1))
            return self._send(200, grant) if grant else self._send(404, {"detail": "no grant for that run"})
        self._send(404, {"detail": f"no route GET {self.path}"})

    def do_DELETE(self) -> None:
        match = GRANT_PATH.match(self.path)
        if not match:
            return self._send(404, {"detail": f"no route DELETE {self.path}"})
        if self._bearer() != API_KEY:
            return self._send(401, {"detail": "unknown API key"})
        revoked = GRANTS.revoke(match.group(1))
        log(f"grant for {revoked['run_id']} revoked, spent ${revoked['spent_usd']}")
        self._send(200, revoked)

    def do_POST(self) -> None:
        if self.path == "/v1/run-grants":
            if self._bearer() != API_KEY:
                return self._send(401, {"detail": "unknown API key"})
            status, body = GRANTS.issue(self._body())
            if status == 200:
                log(f"grant for {body['run_id']} {'issued' if body['created'] else 'still live, new key added'}")
            return self._send(status, body)
        if self.path == "/v1/conversations/turn":
            return self._turn()
        if self.path == "/v1/structured":
            if self._bearer() != API_KEY:
                return self._send(401, {"detail": "unknown API key"})
            body = self._body()
            answer = {
                "data": structured(body.get("response_schema")),
                "finish_reason": "complete",
                "usd_cost": "0.0001",
                **answered_by(body.get("engine"), body.get("model")),
            }
            log(f"structured call answered from its schema: {sorted(answer['data'] or {})}")
            return self._send(200, answer)
        self._send(404, {"detail": f"no route POST {self.path}"})

    def _turn(self) -> None:
        body = self._body()
        grant = GRANTS.by_key(self._bearer())
        if grant is None:
            return self._send(401, {"detail": "unknown or revoked grant key"})
        if Decimal(grant["spent_usd"]) >= Decimal(grant["spend_limit_usd"]):
            log(f"turn refused for {grant['run_id']}: spent ${grant['spent_usd']} of ${grant['spend_limit_usd']}")
            return self._send(
                402,
                {
                    "error": "run_grant_spend_limit",
                    "detail": f"Run '{grant['run_id']}' has spent ${grant['spent_usd']} of its "
                    f"${grant['spend_limit_usd']} limit, so no further turns are allowed on this grant.",
                },
            )
        messages = body.get("messages") or []
        problem = tool_result_problem(messages)
        if problem:
            log(f"turn refused for {grant['run_id']}: {problem}")
            return self._send(400, {"detail": problem})
        time.sleep(TURN_SECONDS)
        tools = [t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
        result = scripted_turn(grant, messages, tools)
        GRANTS.charge(grant)
        result["run_grant"] = {**{k: grant[k] for k in ("run_id", "spent_usd", "spend_limit_usd", "expires_at")}}
        calls = ",".join(c["name"] for c in result["tool_calls"]) or "none"
        log(f"turn {grant['turns']} for {grant['run_id']}: finish={result['finish_reason']} tool_calls={calls}")
        try:
            self._send(200, result)
        except (BrokenPipeError, ConnectionResetError):
            log(f"turn {grant['turns']} for {grant['run_id']}: the caller went away")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    # A restart waits for the calls in flight: server_close joins their threads.
    server.daemon_threads = False
    log(f"listening on http://{args.host}:{args.port}, {TURN_SECONDS:g}s and ${TURN_USD} per turn, no model calls")
    # shutdown() waits for serve_forever, so it runs in another thread, not in the signal handler.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        log("stopping: no new connections, waiting for calls in flight")
        server.server_close()
        log("stopped")


if __name__ == "__main__":
    main()
