/**
 * Tests the harness server end to end against a fake HTTP Gateway, so no
 * model is called and nothing is billed. Each test starts its own server
 * process, because a server holds one session.
 *
 *   npm test
 */

import assert from "node:assert/strict";
import { type ChildProcess, spawn } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";

const PACKAGE_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
const SERVER_TOKEN = "test-server-token";

// ---------------------------------------------------------------- fake gateway

type TurnReply = { status?: number; delayMs?: number; headers?: Record<string, string>; body: Record<string, unknown> };
interface FakeGateway {
	url: string;
	requests: { authorization: string | undefined; body: Record<string, unknown> }[];
	close: () => Promise<void>;
}

function turn(fields: { text?: string | null; tool_calls?: unknown[]; finish_reason: string; token: string }): Record<string, unknown> {
	return {
		text: fields.text ?? null,
		tool_calls: fields.tool_calls ?? [],
		finish_reason: fields.finish_reason,
		usage: {
			input_tokens: 100,
			output_tokens: 20,
			cached_input_tokens: 40,
			cache_write_5m_tokens: 0,
			cache_write_1h_tokens: 10,
			total_tokens: 120,
		},
		usd_cost: "0.001000",
		cache_hit: false,
		conversation_token: fields.token,
		engine: "claude",
		model: "claude-haiku-4-5",
		served_by_fallback: false,
	};
}

const WRITE_TURN = turn({
	finish_reason: "tool_use",
	tool_calls: [{ id: "toolu_1", name: "write", input: { path: "hello.txt", content: "hi there\n" } }],
	token: "tok-1",
});
const DONE_TURN = turn({ text: "Done.", finish_reason: "complete", token: "tok-2" });
const LS_TURN = turn({ finish_reason: "tool_use", tool_calls: [{ id: "toolu_ls", name: "ls", input: {} }], token: "tok-ls" });

/** The gateway's id for its nth request. */
const requestId = (n: number) => String(n).repeat(32).slice(0, 32);

/** The turn as a gateway that names each call answers it, on its nth request. */
function named(n: number, body: Record<string, unknown>): Record<string, unknown> {
	return {
		...body,
		request_id: requestId(n),
		provider: "anthropic",
		provider_reported_model: "claude-haiku-4-5-20251001",
		provider_response_id: `msg_${n}`,
		served_by_fallback: true,
	};
}

/** What the events say of the call `named` answered. Its time is checked and left out. */
const answeredBy = (n: number) => ({
	request_id: requestId(n),
	provider: "anthropic",
	model_version: "claude-haiku-4-5-20251001",
	served_by: "claude:claude-haiku-4-5",
	response_id: `msg_${n}`,
	fell_back: true,
});
const UNANSWERED = { request_id: "", provider: "", model_version: "", served_by: "", response_id: "", fell_back: false };

/** The model call an event names, without its time, which must be a UTC time. */
function callOf(data: Record<string, unknown>): Record<string, unknown> {
	assert.match(String(data.at), /^\d{4}-\d\d-\d\dT[\d:.]+Z$/);
	return Object.fromEntries(Object.keys(UNANSWERED).map((key) => [key, data[key]]));
}

async function startGateway(reply: (callNumber: number) => TurnReply): Promise<FakeGateway> {
	const requests: FakeGateway["requests"] = [];
	const server: Server = createServer(async (request, response) => {
		if (request.url === "/healthz") {
			response.writeHead(200, { "content-type": "application/json" });
			return response.end('{"status":"ok"}');
		}
		const chunks: Buffer[] = [];
		for await (const chunk of request) chunks.push(chunk as Buffer);
		requests.push({ authorization: request.headers.authorization, body: JSON.parse(Buffer.concat(chunks).toString("utf8")) });
		const r = reply(requests.length);
		if (r.delayMs) {
			// Ends early when the caller hangs up, so a pending delay never holds the test process open.
			await new Promise<void>((resolve) => {
				const timer = setTimeout(resolve, r.delayMs);
				response.once("close", () => {
					clearTimeout(timer);
					resolve();
				});
			});
		}
		if (response.destroyed) return;
		response.writeHead(r.status ?? 200, { "content-type": "application/json", ...r.headers });
		response.end(JSON.stringify(r.body));
	});
	await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
	const address = server.address() as { port: number };
	return {
		url: `http://127.0.0.1:${address.port}`,
		requests,
		close: () =>
			new Promise((resolve) => {
				server.closeAllConnections();
				server.close(() => resolve());
			}),
	};
}

// ---------------------------------------------------------------- harness server process

interface HarnessServer {
	url: string;
	workspace: string;
	process: ChildProcess;
	output: () => string;
	stop: () => Promise<void>;
}

const started: HarnessServer[] = [];
after(async () => {
	for (const server of started) await server.stop();
});

async function startServer(gatewayUrl: string, extraEnv: Record<string, string> = {}): Promise<HarnessServer> {
	const workspace = mkdtempSync(join(tmpdir(), "harness-test-workspace-"));
	const child = spawn(process.execPath, ["server/main.ts"], {
		cwd: PACKAGE_DIR,
		env: {
			PATH: process.env.PATH,
			HOME: process.env.HOME,
			HARNESS_SERVER_TOKEN: SERVER_TOKEN,
			PORT: "0",
			GATEWAY_URL: gatewayUrl,
			WORKSPACE_DIR: workspace,
			HEARTBEAT_SECONDS: "1",
			...extraEnv,
		},
		stdio: ["ignore", "pipe", "pipe"],
	});
	let output = "";
	child.stdout!.on("data", (chunk) => (output += chunk));
	child.stderr!.on("data", (chunk) => (output += chunk));
	const url = await new Promise<string>((resolve, reject) => {
		const timer = setTimeout(() => reject(new Error(`server did not start:\n${output}`)), 15_000);
		const check = () => {
			const match = output.match(/listening on (http:\/\/[\d.]+:\d+)/);
			if (match) {
				clearTimeout(timer);
				child.stdout!.off("data", check);
				resolve(match[1]!);
			}
		};
		child.stdout!.on("data", check);
		child.on("exit", (code) => reject(new Error(`server exited with ${code}:\n${output}`)));
	});
	const server: HarnessServer = {
		url,
		workspace,
		process: child,
		output: () => output,
		stop: async () => {
			if (child.exitCode === null && child.signalCode === null) {
				child.kill("SIGKILL");
				await new Promise((resolve) => child.once("exit", resolve));
			}
		},
	};
	started.push(server);
	return server;
}

async function api(
	server: HarnessServer,
	method: string,
	path: string,
	body?: unknown,
	token: string | null = SERVER_TOKEN,
): Promise<{ status: number; json: Record<string, unknown> }> {
	const headers: Record<string, string> = { "content-type": "application/json" };
	if (token) headers.authorization = `Bearer ${token}`;
	const response = await fetch(`${server.url}${path}`, {
		method,
		headers,
		body: body === undefined ? undefined : JSON.stringify(body),
	});
	return { status: response.status, json: (await response.json()) as Record<string, unknown> };
}

interface SseEvent {
	id: number;
	type: string;
	run_id: string;
	data: Record<string, unknown>;
}

/** Reads GET /events until `run_finished` for `runId`, starting after `lastEventId`. */
async function eventsUntilFinished(server: HarnessServer, runId: string, lastEventId = 0): Promise<SseEvent[]> {
	const controller = new AbortController();
	const timer = setTimeout(() => controller.abort(), 20_000);
	const response = await fetch(`${server.url}/events`, {
		headers: { authorization: `Bearer ${SERVER_TOKEN}`, "last-event-id": String(lastEventId) },
		signal: controller.signal,
	});
	const decoder = new TextDecoder();
	const events: SseEvent[] = [];
	let buffer = "";
	try {
		for await (const chunk of response.body!) {
			buffer += decoder.decode(chunk as Uint8Array, { stream: true });
			let boundary: number;
			while ((boundary = buffer.indexOf("\n\n")) >= 0) {
				const frame = buffer.slice(0, boundary);
				buffer = buffer.slice(boundary + 2);
				// The worker's HTTP reader splits on Unicode line breaks too.
				const data = frame.split(/[\n\u0085\u2028\u2029]/).find((line) => line.startsWith("data: "));
				if (!data) continue;
				const event = JSON.parse(data.slice(6)) as SseEvent;
				events.push(event);
				if (event.type === "run_finished" && event.run_id === runId) return events;
			}
		}
	} finally {
		clearTimeout(timer);
		controller.abort();
	}
	throw new Error(`the event stream ended before run_finished for ${runId}`);
}

function runBody(overrides: Record<string, unknown> = {}): Record<string, unknown> {
	return {
		run_id: "task-1:0",
		harness_session_id: "task-1",
		prompt: "Create hello.txt containing a greeting.",
		acceptance_checks: ["test -f hello.txt"],
		profile: { name: "pi-lean", tools: ["read", "write", "edit", "ls"], max_turns: 10, max_minutes: 5 },
		grant_key: "rg_grant-key-1",
		max_output_tokens: 4096,
		...overrides,
	};
}

function checkNoteOffer(request: FakeGateway["requests"][number], ...noteTools: string[]): void {
	const tools = request.body.tools as {
		name: string;
		description: string;
		input_schema: { properties: Record<string, unknown>; required?: string[] };
	}[];
	assert.deepEqual(tools.filter((t) => t.input_schema.properties?.chat_note).map((t) => t.name).sort(), noteTools.sort());
	for (const tool of tools) {
		if (!noteTools.includes(tool.name)) {
			assert.doesNotMatch(tool.description, /chat note/);
			continue;
		}
		assert.deepEqual(tool.input_schema.properties.chat_note, { type: "string", minLength: 1, maxLength: 300, description: "Plain text only." });
		assert.ok(!tool.input_schema.required?.includes("chat_note"));
		assert.ok(tool.description.endsWith(
			"Add a chat note only for an architectural choice that will guide future work. " +
			"Name the options, what each costs and what future developers would do differently. " +
			"Skip progress, routine fixes and edits to AGENTS.md or CLAUDE.md that make no such choice. " +
			"Send at most one note in a run. Never make another call just to send a note.",
		));
	}
}

// ---------------------------------------------------------------- tests

test("with no token in its environment, the server takes one from the first POST /token and no other", async () => {
	// The worker starts the server with no token in its environment, where anything the agent runs could read
	// it, and sends it once the server is up, before any run exists.
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url, { HARNESS_SERVER_TOKEN: "" });
	const sent = "a".repeat(43);

	assert.equal((await api(server, "GET", "/health", undefined, sent)).status, 401, "nothing is authorized before it");
	assert.equal((await api(server, "POST", "/token", { token: "short" }, null)).status, 400);
	assert.equal((await api(server, "POST", "/token", { token: sent }, null)).status, 200);
	assert.equal((await api(server, "GET", "/health", undefined, sent)).status, 200);
	const second = await api(server, "POST", "/token", { token: "b".repeat(43) }, null);
	assert.equal(second.status, 409, "a second token is refused: whoever sent the first keeps the server");
	assert.equal((await api(server, "GET", "/health", undefined, "b".repeat(43))).status, 401);
	assert.equal((await api(server, "GET", "/health", undefined, sent)).status, 200);
	await server.stop();
	await gateway.close();
});

test("a server given its token in the environment, by a worker from before, refuses a POST /token", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	assert.equal((await api(server, "POST", "/token", { token: "c".repeat(43) }, null)).status, 409);
	assert.equal((await api(server, "GET", "/health")).status, 200);
	await server.stop();
	await gateway.close();
});

test("rejects a request without the server token", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	assert.equal((await api(server, "GET", "/health", undefined, null)).status, 401);
	assert.equal((await api(server, "GET", "/health", undefined, "wrong-token")).status, 401);
	const health = await api(server, "GET", "/health");
	assert.equal(health.status, 200);
	assert.equal((health.json.checks as Record<string, boolean>).gateway_reachable, true);
	await server.stop();
	await gateway.close();
});

test("runs a task, streams typed events, re-attaches by run_id, and continues the session in a follow-up", async () => {
	const gateway = await startGateway((n) => ({ body: n === 1 ? WRITE_TURN : DONE_TURN }));
	const server = await startServer(gateway.url);

	const run = await api(server, "POST", "/run", runBody());
	assert.equal(run.status, 202);
	assert.equal(run.json.run_id, "task-1:0");
	assert.equal(run.json.grant_key, undefined, "the grant key never appears in run state");

	const events = await eventsUntilFinished(server, "task-1:0");
	const types = events.map((e) => e.type);
	for (const type of ["turn_started", "model_call", "tool_call", "tool_result", "file_changed", "turn_finished", "run_finished"]) {
		assert.ok(types.includes(type), `missing ${type} in ${types.join(",")}`);
	}
	assert.deepEqual(
		events.map((e) => e.id),
		events.map((_, i) => i + 1),
		"event ids count up from 1",
	);
	assert.equal(events.find((e) => e.type === "file_changed")!.data.path, "hello.txt");
	// This gateway is from before it named its calls: the event says what answered and leaves the rest blank.
	const first = events.find((e) => e.type === "model_call")!;
	assert.deepEqual(callOf(first.data), { ...UNANSWERED, served_by: "claude:claude-haiku-4-5" });
	// The model's words come as its call returns, ahead of the turn's end, and the turn says they were shown.
	const said = events.findIndex((e) => e.type === "model_text" && e.data.text === "Done.");
	const ended = events.findIndex((e, i) => i > said && e.type === "turn_finished");
	assert.ok(said >= 0 && ended > said, `model_text before turn_finished in ${types.join(",")}`);
	assert.equal(events[ended]!.data.text_shown, true);
	assert.equal(events.filter((e) => e.type === "turn_finished")[0]!.data.text_shown, false, "a turn with no words shows none");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "FINISHED");
	assert.equal(finished.data.end_reason, "completed");
	assert.equal(readFileSync(join(server.workspace, "hello.txt"), "utf8"), "hi there\n");
	assert.deepEqual(readdirSync(server.workspace), ["hello.txt"], "pi's session file stays out of the workspace");

	// The model client sent the run's grant key, no engine or model, the session id as the cache key,
	// and the tool result in the HTTP Gateway's one shape for every engine.
	assert.equal(gateway.requests.length, 2);
	assert.equal(gateway.requests[0]!.authorization, "Bearer rg_grant-key-1");
	assert.ok(String(gateway.requests[0]!.body.system_prompt).includes("Before each tool call, write one short line"), "the agent is asked to say what it does next");
	assert.equal(gateway.requests[0]!.body.engine, undefined, "the grant decides the engine");
	assert.equal(gateway.requests[0]!.body.model, undefined, "the grant decides the model");
	assert.deepEqual(gateway.requests[0]!.body.prompt_cache, { retention: "extended", key: "task-1" });
	const secondMessages = gateway.requests[1]!.body.messages as Record<string, unknown>[];
	assert.deepEqual(secondMessages[1], { role: "assistant", content: "tok-1" });
	assert.equal(secondMessages[2]!.type, "tool_result");
	assert.equal(secondMessages[2]!.tool_call_id, "toolu_1");
	assert.equal(secondMessages[2]!.is_error, false);
	assert.equal(typeof (secondMessages[2]!.result as Record<string, unknown>).output, "string");
	assert.equal(secondMessages[2]!.role, undefined, "a neutral tool result has no role");

	const status = await api(server, "GET", "/status");
	assert.equal(status.json.status, "FINISHED");
	assert.equal(status.json.turns, 2);
	const usage = await api(server, "GET", "/usage?run_id=task-1:0");
	assert.deepEqual(
		{ ...usage.json },
		{
			run_id: "task-1:0",
			status: "FINISHED",
			input_tokens: 200,
			output_tokens: 40,
			cached_input_tokens: 80,
			cache_write_5m_tokens: 0,
			cache_write_1h_tokens: 20,
			calls: 2,
			failed_calls: 0,
			usd: 0.002,
		},
	);

	// The same run_id again re-attaches: no new pi run, no model call.
	const again = await api(server, "POST", "/run", runBody());
	assert.equal(again.status, 200);
	assert.equal(again.json.status, "FINISHED");
	assert.equal(gateway.requests.length, 2);

	// A different run_id cannot start a second session in this sandbox.
	assert.equal((await api(server, "POST", "/run", runBody({ run_id: "task-2:0", harness_session_id: "task-2" }))).status, 409);

	// Last-Event-ID resumes after the given event.
	const lastId = finished.id;
	const followup = await api(server, "POST", "/followup", {
		run_id: "task-1:followup-1",
		prompt: "Now say goodbye.",
		grant_key: "rg_grant-key-2",
	});
	assert.equal(followup.status, 202);
	assert.equal(followup.json.kind, "followup");
	assert.equal(followup.json.harness_session_id, "task-1");
	const followupEvents = await eventsUntilFinished(server, "task-1:followup-1", lastId);
	assert.equal(followupEvents[0]!.id, lastId + 1);
	assert.equal(followupEvents.at(-1)!.data.status, "FINISHED");
	assert.equal(gateway.requests.length, 3);
	assert.equal(gateway.requests[2]!.authorization, "Bearer rg_grant-key-2");
	const followupMessages = gateway.requests[2]!.body.messages as Record<string, unknown>[];
	assert.ok(followupMessages.length >= 5, "the follow-up sends the session's earlier turns");
	assert.deepEqual(followupMessages.at(-1), { role: "user", content: "Now say goodbye." });

	await server.stop();
	await gateway.close();
});

test("cancel stops pi during a model call and ends the run CANCELED", async () => {
	const gateway = await startGateway(() => ({ delayMs: 30_000, body: DONE_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	while (gateway.requests.length === 0) await new Promise((resolve) => setTimeout(resolve, 50));

	const startedAt = Date.now();
	const canceled = await api(server, "POST", "/cancel");
	assert.equal(canceled.status, 200);
	assert.equal(canceled.json.status, "CANCELED");
	assert.ok(Date.now() - startedAt < 5_000, "cancel returns within seconds, not when the model call ends");
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.equal(events.find((e) => e.type === "model_call")!.data.aborted, true);
	await server.stop();
	await gateway.close();
});

test("parallel tool calls sharing one id, as Gemini's do, each report their file and their result", async () => {
	const twoWrites = turn({
		finish_reason: "tool_use",
		tool_calls: [
			{ id: "write", name: "write", input: { path: "a.txt", content: "alpha" } },
			{ id: "write", name: "write", input: { path: "b.txt", content: "beta" } },
		],
		token: "tok-1",
	});
	const gateway = await startGateway((n) => ({ body: n === 1 ? twoWrites : DONE_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	const events = await eventsUntilFinished(server, "task-1:0");

	const changed = events.filter((e) => e.type === "file_changed").map((e) => e.data.path);
	assert.deepEqual([...changed].sort(), ["a.txt", "b.txt"]);
	const results = (gateway.requests[1]!.body.messages as Record<string, unknown>[]).filter((m) => m.type === "tool_result");
	assert.deepEqual(
		results.map((m) => m.tool_call_id),
		["write", "write"],
		"both results go back, each in the neutral shape",
	);
	await server.stop();
	await gateway.close();
});

test("the turn limit ends the run with ERROR max_turns", async () => {
	const gateway = await startGateway(() => ({ body: LS_TURN }));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["ls"], max_turns: 2, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "ERROR");
	assert.equal(finished.data.end_reason, "max_turns");
	assert.equal(gateway.requests.length, 2);
	// Every turn called a tool, so the run left no final words.
	const record = await api(server, "GET", "/record?run_id=task-1:0");
	assert.equal(record.status, 200);
	assert.equal(record.json.final_text, null);
	await server.stop();
	await gateway.close();
});

test("a run still going at its turn checkpoint stops after that turn with ERROR step_up", async () => {
	const gateway = await startGateway(() => ({ body: LS_TURN }));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["ls"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile, step_up_turns: 3 }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "ERROR");
	assert.equal(finished.data.end_reason, "step_up");
	assert.equal(finished.data.turns, 3);
	assert.match(String(finished.data.error), /3-turn checkpoint/);
	assert.equal(gateway.requests.length, 3, "no turn after the checkpoint");
	await server.stop();
	await gateway.close();
});

test("a run whose turn at the checkpoint calls no tool is finishing, and ends as it would anyway", async () => {
	const gateway = await startGateway((n) => ({ body: n === 1 ? LS_TURN : DONE_TURN }));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["ls"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile, step_up_turns: 2 }));
	const finished = (await eventsUntilFinished(server, "task-1:0")).at(-1)!;
	assert.equal(finished.data.status, "FINISHED");
	assert.equal(finished.data.end_reason, "completed");
	await server.stop();
	await gateway.close();
});

test("a run that called blocked at its checkpoint ends blocked, not step_up", async () => {
	const input = { kind: "refused", what: "the egress proxy refused pypi.org", needs: "pypi.org on the egress allowlist" };
	const gateway = await startGateway((n) => ({
		body: turn({ finish_reason: "tool_use", tool_calls: [{ id: `toolu_blocked_${n}`, name: "blocked", input }], token: `tok-blocked-${n}` }),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["read", "write"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile, step_up_turns: 1 }));
	const finished = (await eventsUntilFinished(server, "task-1:0")).at(-1)!;
	assert.equal(finished.data.status, "FINISHED");
	assert.equal(finished.data.end_reason, "blocked");
	await server.stop();
	await gateway.close();
});

test("a turn checkpoint that is not a whole number of at least 1 is refused", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	for (const bad of [0, 2.5, "50"]) {
		const run = await api(server, "POST", "/run", runBody({ step_up_turns: bad }));
		assert.equal(run.status, 400, `step_up_turns ${JSON.stringify(bad)}`);
	}
	await server.stop();
	await gateway.close();
});

test("a failed gateway call ends the run with ERROR model_error", async () => {
	const gateway = await startGateway(() => ({ status: 500, headers: { "x-request-id": requestId(1) }, body: { detail: "provider down" } }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "ERROR");
	assert.equal(finished.data.end_reason, "model_error");
	assert.match(String(finished.data.error), /provider down/);
	const failed = events.find((e) => e.type === "model_call")!;
	assert.deepEqual(callOf(failed.data), { ...UNANSWERED, request_id: requestId(1) }, "the header names a failed call whose body does not");
	assert.equal(gateway.requests.length, 1, "pi does not retry; the gateway's fallback chain is the only retry");
	const usage = await api(server, "GET", "/usage");
	assert.equal(usage.json.failed_calls, 1);
	await server.stop();
	await gateway.close();
});

test("a grant at its spend limit ends the run with ERROR spend_limit", async () => {
	const limit = {
		error: "run_grant_spend_limit",
		detail: "Run 'task-1:0' has spent $0.002 of its $0.001 limit, so no further turns are allowed on this grant.",
		request_id: requestId(2),
		engine: "claude",
	};
	const gateway = await startGateway((n) => (n === 1 ? { body: named(1, LS_TURN) } : { status: 402, headers: { "x-request-id": requestId(9) }, body: limit }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody({ profile: { name: "pi-lean", tools: ["ls"], max_turns: 10, max_minutes: 5 } }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "ERROR");
	assert.equal(finished.data.end_reason, "spend_limit");
	const [answered, refused] = events.filter((e) => e.type === "model_call") as [SseEvent, SseEvent];
	assert.equal(refused.data.error_code, "run_grant_spend_limit");
	assert.deepEqual(callOf(answered.data), answeredBy(1));
	assert.deepEqual(callOf(refused.data), { ...UNANSWERED, request_id: requestId(2) }, "a failed call names no model, though the body names an engine");
	assert.equal(gateway.requests.length, 2);
	await server.stop();
	await gateway.close();
});

test("submit_review records the verdict and ends the review run", async () => {
	const review = {
		verdict: "changes",
		summary: "The greeting file is missing its trailing newline.",
		findings: [{ path: "hello.txt", line: 1, body: "End the file with a newline." }],
		// The reviewer's judgment of the round before's findings, by the ids the prompt gave them.
		previous: [{ id: "1.1", fixed: true }, { id: " 1.2 ", fixed: false }],
	};
	// A finding marked as a follow-up does not block, so changes with only follow-ups is refused like changes with none.
	const empty = {
		verdict: "changes",
		summary: "Needs work.",
		findings: [{ path: "hello.txt", line: 1, body: "A comment would help.", blocking: false }],
	};
	const gateway = await startGateway((n) => ({
		body: named(n, turn({
			finish_reason: "tool_use",
			// The first call breaks the rule that changes needs a blocking finding, so the tool refuses it and pi tries again.
			tool_calls: [{ id: `toolu_review_${n}`, name: "submit_review", input: n === 1 ? empty : review }],
			token: `tok-review-${n}`,
		})),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-review", tools: ["read", "ls", "submit_review"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "FINISHED");
	// A finding with no mark blocks.
	const recorded = {
		...review,
		findings: review.findings.map((f) => ({ ...f, blocking: true })),
		previous: [{ id: "1.1", fixed: true }, { id: "1.2", fixed: false }],
	};
	assert.deepEqual(finished.data.review, recorded);
	const submitted = events.filter((e) => e.type === "review_submitted");
	assert.equal(submitted.length, 1);
	assert.equal(submitted[0]!.data.verdict, "changes");
	assert.deepEqual(callOf(submitted[0]!.data.call as Record<string, unknown>), answeredBy(2), "the call whose answer was the review");
	const refused = events.find((e) => e.type === "tool_result" && e.data.tool === "submit_review");
	assert.equal(refused?.data.is_error, true);
	// The accepted call ends the run: pi asks the gateway for no turn after it.
	assert.equal(gateway.requests.length, 2);
	checkNoteOffer(gateway.requests[0]!);
	const status = await api(server, "GET", "/status");
	assert.deepEqual(status.json.review, recorded);
	await server.stop();
	await gateway.close();
});

test("a review's findings carry their plain lines and options, and one that is not usable is left out", async () => {
	const lines = { purpose: "Checking a budget by voice.", problem: "Saying 'end the task' would end it.", fix: "Decide which part asks first." };
	const option = (n: number) => ({ answer: `Answer ${n}`, changes: `What ${n} changes.`, keeps: n === 1 });
	const two = [option(1), option(2)];
	const padded = { answer: "  Answer 1 ", changes: " What 1 changes.\n", keeps: true };
	const why = "Raising a budget stays one step.";
	const long = "Raising a budget stays one step. ".repeat(12);
	// What the reviewer gives beside a finding's body, and what the review records of it.
	const rows: [given: Record<string, unknown>, recorded: Record<string, unknown>][] = [
		[{ ...lines, options: two, recommended: 1 }, { ...lines, options: two, recommended: 1 }],
		[{ purpose: ` ${lines.purpose}\n`, options: [padded, option(2)] }, { purpose: lines.purpose, options: two }],
		[lines, lines],
		[{ ...lines, problem: "  " }, { purpose: lines.purpose, fix: lines.fix }],
		// A recommended that names no option goes, and the options stay.
		[{ options: two, recommended: 3 }, { options: two }],
		[{ options: two, recommended: 0 }, { options: two }],
		[{ recommended: 1 }, {}],
		// Why it is recommended is trimmed, kept to its limit at a whole word, and goes with the option it is about.
		[{ options: two, recommended: 1, recommended_why: `  ${why}\n` }, { options: two, recommended: 1, recommended_why: why }],
		[{ options: two, recommended: 1, recommended_why: " " }, { options: two, recommended: 1 }],
		[{ options: two, recommended: 1, recommended_why: long }, { options: two, recommended: 1, recommended_why: `${why} `.repeat(9) + "…" }],
		[{ options: two, recommended: 3, recommended_why: why }, { options: two }],
		[{ options: two, recommended_why: why }, { options: two }],
		[{ options: [option(1)], recommended: 1, recommended_why: why }, {}],
		// One answer is no choice, and a fifth has no button.
		[{ options: [option(1)], recommended: 1 }, {}],
		[{ options: [1, 2, 3, 4, 5].map(option), recommended: 5 }, { options: [1, 2, 3, 4].map(option) }],
	];
	const finding = (n: number) => ({ path: "docs/spec.md", line: n + 1, body: `[risk] Evidence ${n}.\nQuestion: Which?`, blocking: true });
	const review = { verdict: "changes", summary: "One choice is open.", previous: [] };
	const gateway = await startGateway(() => ({
		body: turn({
			finish_reason: "tool_use", token: "tok",
			tool_calls: [{ id: "review", name: "submit_review", input: { ...review, findings: rows.map(([given], n) => ({ ...finding(n), ...given })) } }],
		}),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "review", tools: ["submit_review"], max_turns: 2, max_minutes: 1 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.equal(gateway.requests.length, 1, "none of them costs the review another turn");
	const recorded = { ...review, findings: rows.map(([, kept], n) => ({ ...finding(n), ...kept })) };
	const { call: _call, ...submitted } = events.find((e) => e.type === "review_submitted")!.data;
	assert.deepEqual(submitted, recorded);
	assert.deepEqual(events.at(-1)!.data.review, recorded);
	await server.stop();
	await gateway.close();
});

test("only a successful review can send a note, separately from its verdict and findings", async () => {
	const review = {
		verdict: "changes", summary: "Check the retry.",
		findings: [{ path: "send.ts", line: 5, body: "Retry after a receipt.", blocking: true }],
		previous: [{ id: "1.2", fixed: true }],
	};
	const gateway = await startGateway((n) => ({
		body: turn({
			finish_reason: "tool_use",
			tool_calls: [{
				id: "review", name: "submit_review",
				input: n === 1 ? { ...review, findings: [], chat_note: "private-refused" } : { ...review, chat_note: "private-review" },
			}],
			token: `private-replay-${n}`,
		}),
	}));
	const server = await startServer(gateway.url);
	// The tools a worker's note goes on take none in a review.
	const profile = { name: "review", tools: ["update_plan", "edit", "write", "submit_review"], max_turns: 4, max_minutes: 1 };
	await api(server, "POST", "/run", runBody({ profile, allow_chat_note: true }));
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.equal(gateway.requests.length, 2);
	for (const request of gateway.requests) checkNoteOffer(request, "submit_review");
	assert.deepEqual(events.filter((e) => e.type === "chat_note").map((e) => e.data), [{ text: "private-review" }]);
	const { call, ...recorded } = events.find((e) => e.type === "review_submitted")!.data;
	assert.deepEqual(recorded, review);
	assert.equal((call as Record<string, unknown>).served_by, "claude:claude-haiku-4-5");
	assert.deepEqual(events.at(-1)!.data.review, review);
	assert.doesNotMatch(JSON.stringify([events.filter((e) => e.type !== "chat_note"), gateway.requests, server.output()]), /private-/);
	await server.stop();
	await gateway.close();
});

test("a malformed note never invalidates a clean review or buys another turn", async () => {
	const review = { verdict: "clean", summary: "All checks pass.", findings: [], previous: [] };
	const gateway = await startGateway(() => ({
		body: turn({
			finish_reason: "tool_use", token: "tok",
			tool_calls: [{ id: "review", name: "submit_review", input: { ...review, chat_note: { text: "private-review" } } }],
		}),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "review", tools: ["submit_review"], max_turns: 2, max_minutes: 1 };
	await api(server, "POST", "/run", runBody({ profile, allow_chat_note: true }));
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.equal(gateway.requests.length, 1);
	assert.deepEqual(events.at(-1)!.data.review, review);
	assert.doesNotMatch(JSON.stringify([events, server.output()]), /chat_note|private-review/);
	await server.stop();
	await gateway.close();
});

test("blocked ends the run with the outcome blocked, its kind, its what and its needs", async () => {
	const input = { kind: "refused", what: "docker pull failed: the egress proxy refused registry-1.docker.io", needs: "registry-1.docker.io on the egress allowlist" };
	const gateway = await startGateway((n) => ({
		body: turn({ finish_reason: "tool_use", tool_calls: [{ id: `toolu_blocked_${n}`, name: "blocked", input }], token: `tok-blocked-${n}` }),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["read", "write"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "FINISHED");
	assert.equal(finished.data.end_reason, "blocked");
	assert.deepEqual(finished.data.blocked, input);
	assert.equal(finished.data.needs_work, null);
	assert.deepEqual(events.find((e) => e.type === "run_blocked")?.data, input);
	// The call ends the run: pi asks the gateway for no turn after it.
	assert.equal(gateway.requests.length, 1);
	const status = await api(server, "GET", "/status");
	assert.deepEqual(status.json.blocked, input);
	await server.stop();
	await gateway.close();
});

test("blocked carries a sandbox that broke, so the control plane can retry it", async () => {
	const input = { kind: "broken", what: "every bash, read and ls call returns only \"...\"", needs: "a sandbox whose tools answer" };
	const gateway = await startGateway((n) => ({
		body: turn({ finish_reason: "tool_use", tool_calls: [{ id: `toolu_broken_${n}`, name: "blocked", input }], token: `tok-broken-${n}` }),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["read", "write"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const finished = (await eventsUntilFinished(server, "task-1:0")).at(-1)!;
	assert.equal(finished.data.end_reason, "blocked");
	assert.deepEqual(finished.data.blocked, input);
	await server.stop();
	await gateway.close();
});

test("blocked without a kind is refused, and the run goes on until the agent says which wall it met", async () => {
	const missing = { what: "the sandbox refused a host", needs: "egress to it" };
	const named = { kind: "refused", ...missing };
	const gateway = await startGateway((n) => ({
		body: turn({
			finish_reason: "tool_use",
			tool_calls: [{ id: `toolu_kindless_${n}`, name: "blocked", input: n === 1 ? missing : named }],
			token: `tok-kindless-${n}`,
		}),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["read", "write"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const refused = events.find((e) => e.type === "tool_result" && e.data.tool === "blocked");
	assert.equal(refused?.data.is_error, true);
	const finished = events.at(-1)!;
	assert.equal(finished.data.end_reason, "blocked");
	assert.deepEqual(finished.data.blocked, named);
	assert.equal(gateway.requests.length, 2);
	await server.stop();
	await gateway.close();
});

test("needs_work ends the run with the outcome needs_work and what is missing", async () => {
	const input = { what: "the useAction hook from the goals folder task, which has not merged" };
	const gateway = await startGateway((n) => ({
		body: turn({ finish_reason: "tool_use", tool_calls: [{ id: `toolu_needs_${n}`, name: "needs_work", input }], token: `tok-needs-${n}` }),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["read", "write"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile, needs_work: true }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "FINISHED");
	assert.equal(finished.data.end_reason, "needs_work");
	assert.deepEqual(finished.data.needs_work, input);
	assert.equal(finished.data.blocked, null);
	assert.deepEqual(events.find((e) => e.type === "run_needs_work")?.data, input);
	const offered = (gateway.requests[0]!.body.tools as { name: string }[]).map((tool) => tool.name);
	assert.ok(offered.includes("needs_work") && offered.includes("blocked"), `needs_work and blocked are offered: ${offered.join(", ")}`);
	// The call ends the run: pi asks the gateway for no turn after it.
	assert.equal(gateway.requests.length, 1);
	const status = await api(server, "GET", "/status");
	assert.deepEqual(status.json.needs_work, input);
	await server.stop();
	await gateway.close();
});

test("needs_work is offered only when the run request says the control plane reads it", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	// The profile names it, but the request does not say the control plane reads its outcome.
	const profile = { name: "pi-lean", tools: ["read", "write", "needs_work"], max_turns: 5, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const finished = (await eventsUntilFinished(server, "task-1:0")).at(-1)!;
	assert.equal(finished.data.end_reason, "completed");
	const offered = (gateway.requests[0]!.body.tools as { name: string }[]).map((tool) => tool.name);
	assert.equal(offered.includes("needs_work"), false, `needs_work is not offered: ${offered.join(", ")}`);
	assert.ok(offered.includes("blocked"), `blocked is offered: ${offered.join(", ")}`);
	await server.stop();
	await gateway.close();
});

test("the profile's bash allowlist refuses a program it does not name, and pi goes on", async () => {
	const gateway = await startGateway((n) =>
		n === 1
			? {
					body: turn({
						finish_reason: "tool_use",
						tool_calls: [{ id: "toolu_bash", name: "bash", input: { command: "ls && curl -s https://example.com" } }],
						token: "tok-bash",
					}),
				}
			: { body: DONE_TURN },
	);
	const server = await startServer(gateway.url, { HARNESS_ALLOW_BASH: "1" });
	const profile = { name: "pi-lean", tools: ["bash"], max_turns: 5, max_minutes: 5, bash_allow: ["ls", "git"] };
	await api(server, "POST", "/run", runBody({ profile, thinking: "high" }));
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.equal(events.at(-1)!.data.status, "FINISHED");
	const result = events.find((e) => e.type === "tool_result" && e.data.tool === "bash");
	assert.equal(result?.data.is_error, true);
	assert.match(JSON.stringify(result?.data), /does not allow curl/);
	// The refusal went back to the model as the tool's result, and every turn carried the tier's thinking level.
	assert.equal(gateway.requests.length, 2);
	assert.match(JSON.stringify(gateway.requests[1]!.body.messages), /does not allow curl/);
	assert.deepEqual(
		gateway.requests.map((r) => r.body.thinking),
		["high", "high"],
	);
	await server.stop();
	await gateway.close();
});

test("a planning profile drafts issues with create_issue, which records them and writes nothing", async () => {
	const draft = (id: string, depends_on: string[]) => ({
		draft_id: id,
		repo: "owner/repo",
		title: `Build ${id}`,
		body: `Do ${id}.\n\n## Acceptance checks\n\n- make test`,
		depends_on,
	});
	const call = (id: string, input: Record<string, unknown>) =>
		turn({ finish_reason: "tool_use", tool_calls: [{ id: `toolu_${id}`, name: "create_issue", input }], token: `tok-${id}` });
	const gateway = await startGateway((n) =>
		n === 1
			? { body: call("a", draft("store", [])) }
			: n === 2
				? { body: call("b", { ...draft("api", ["store", "owner/repo#12"]), labels: ["backend", "backend"] }) }
				: n === 3
					? { body: call("c", draft("loop", ["loop"])) }
					: { body: DONE_TURN },
	);
	const server = await startServer(gateway.url);
	const profile = { name: "pi-plan", tools: ["read", "create_issue"], max_turns: 8, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");

	assert.equal(events.at(-1)!.data.status, "FINISHED");
	const drafted = events.filter((e) => e.type === "issue_drafted").map((e) => e.data);
	assert.deepEqual(drafted, [
		{ ...draft("store", []), labels: [] },
		{ ...draft("api", ["store", "owner/repo#12"]), labels: ["backend"] },
	]);
	// A draft that depends on itself is refused, and the model is told.
	const results = events.filter((e) => e.type === "tool_result" && e.data.tool === "create_issue");
	assert.deepEqual(results.map((r) => r.data.is_error), [false, false, true]);
	assert.match(JSON.stringify(results[2]!.data), /cannot depend on itself/);
	// Nothing is written: the workspace is as empty as it started.
	assert.deepEqual(readdirSync(server.workspace), []);
	assert.equal(events.some((e) => e.type === "file_changed"), false);
	await server.stop();
	await gateway.close();
});

test("plan_issue keep records the checks and paths it is given, and nothing extra when it has none", async () => {
	const call = (id: string, input: Record<string, unknown>) =>
		turn({ finish_reason: "tool_use", tool_calls: [{ id: `toolu_${id}`, name: "plan_issue", input }], token: `tok-${id}` });
	const steps = [
		call("a", {
			ref: "jira:VL-1",
			decision: "keep",
			reason: "Ready after checks.",
			checks: [" npm test ", "npm test", "npm run typecheck"],
			paths: ["src/api"],
		}),
		call("b", { ref: "jira:VL-2", decision: "keep", reason: "Ready as it is." }),
	];
	const gateway = await startGateway((n) => ({ body: steps[n - 1] ?? DONE_TURN }));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-plan", tools: ["read", "create_issue"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.deepEqual(
		events.filter((e) => e.type === "issue_planned").map((e) => e.data),
		[
			{
				ref: "jira:VL-1",
				decision: "keep",
				reason: "Ready after checks.",
				depends_on: [],
				replaced_by: [],
				checks: ["npm test", "npm run typecheck"],
				paths: ["src/api"],
			},
			{ ref: "jira:VL-2", decision: "keep", reason: "Ready as it is.", depends_on: [], replaced_by: [] },
		],
	);
	await server.stop();
	await gateway.close();
});

test("a planning profile decides on existing issues and summarizes its plan, with the tools create_issue brings", async () => {
	const call = (id: string, name: string, input: Record<string, unknown>) =>
		turn({ finish_reason: "tool_use", tool_calls: [{ id: `toolu_${id}`, name, input }], token: `tok-${id}` });
	const steps = [
		call("a", "plan_issue", { ref: "jira:VL-1", decision: "keep", reason: "Ready as it is.", depends_on: ["store", "store"] }),
		call("b", "plan_issue", { ref: "jira:VL-2", decision: "split", reason: "Two changes." }),
		call("c", "plan_issue", { ref: "jira:VL-2", decision: "split", reason: "Two changes.", replaced_by: ["store", "api"] }),
		call("d", "plan_issue", { ref: "jira:VL-3", decision: "leave_out", reason: "Done already." }),
		call("e", "plan_issue", { ref: "jira:VL-4", decision: "keep", reason: "x", depends_on: ["jira:VL-4"] }),
		call("f", "plan_summary", {
			summary: " Store first, then the API. ",
			gaps: ["No task covers export.", " ", "No task covers export.", "Scoring is capped at $1 a day."],
			choices: [
				// Trimmed, deduplicated and cut to four: these become buttons.
				{ gap: " Scoring is capped at $1 a day. ", options: ["$1 a day", " $5 a day ", "$5 a day", "No cap", "$10 a day", "$20 a day"] },
				// One answer is no choice, and an answer to a gap the summary lacks is dropped.
				{ gap: "No task covers export.", options: ["Leave it out"] },
				{ gap: "Not one of the gaps.", options: ["Yes", "No"] },
			],
			notes: [" Once it ships, open the Reports page. ", "Once it ships, open the Reports page.", " "],
		}),
	];
	const gateway = await startGateway((n) => ({ body: named(n, steps[n - 1] ?? DONE_TURN) }));
	const server = await startServer(gateway.url);
	// The profile names create_issue alone: a deploy never rewrites a deployment's stored profiles.
	const profile = { name: "pi-plan", tools: ["read", "create_issue"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");

	assert.equal(events.at(-1)!.data.status, "FINISHED");
	const offered = (gateway.requests[0]!.body.tools as { name: string }[]).map((tool) => tool.name);
	assert.equal(["create_issue", "plan_issue", "plan_summary"].every((name) => offered.includes(name)), true);
	checkNoteOffer(gateway.requests[0]!);
	assert.deepEqual(
		events.filter((e) => e.type === "issue_planned").map((e) => e.data),
		[
			{ ref: "jira:VL-1", decision: "keep", reason: "Ready as it is.", depends_on: ["store"], replaced_by: [] },
			{ ref: "jira:VL-2", decision: "split", reason: "Two changes.", depends_on: [], replaced_by: ["store", "api"] },
			{ ref: "jira:VL-3", decision: "leave_out", reason: "Done already.", depends_on: [], replaced_by: [] },
		],
	);
	// A split with no replacement, and an issue that waits on itself, are refused, and the model is told how to go on.
	const results = events.filter((e) => e.type === "tool_result" && e.data.tool === "plan_issue");
	assert.deepEqual(results.map((r) => r.data.is_error), [false, true, false, false, true]);
	assert.match(JSON.stringify(results[1]!.data), /names the drafts that replace jira:VL-2 in replaced_by/);
	assert.match(JSON.stringify(results[4]!.data), /cannot depend on itself/);
	const summarized = events.filter((e) => e.type === "plan_summarized").map((e) => e.data);
	const by = summarized.map(({ call }) => callOf(call as Record<string, unknown>));
	assert.deepEqual(by, [answeredBy(6)], "the call whose answer was the summary, not an earlier one");
	assert.deepEqual(summarized.map(({ call, ...plan }) => plan), [
		{
			summary: "Store first, then the API.",
			gaps: ["No task covers export.", "Scoring is capped at $1 a day."],
			choices: [{ gap: "Scoring is capped at $1 a day.", options: ["$1 a day", "$5 a day", "No cap", "$10 a day"] }],
			notes: ["Once it ships, open the Reports page."],
		},
	]);
	assert.deepEqual(readdirSync(server.workspace), []);
	await server.stop();
	await gateway.close();
});

test("a planner can send one private note with its summary without changing the plan", async () => {
	const plan = { summary: "Keep one receipt per order.", gaps: ["How long should receipts last?"] };
	const gateway = await startGateway((n) => ({
		body: n === 1 ? turn({
			finish_reason: "tool_use",
			tool_calls: [{ id: "summary", name: "plan_summary", input: { ...plan, chat_note: "private-retention" } }],
			token: "private-token",
		}) : DONE_TURN,
	}));
	const server = await startServer(gateway.url);
	// The tools a worker's note goes on take none in planning.
	const profile = { name: "pi-plan", tools: ["read", "update_plan", "edit", "write", "create_issue"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile, allow_chat_note: true }));
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.equal(gateway.requests.length, 2);
	checkNoteOffer(gateway.requests[0]!, "plan_summary");
	const summarized = events.filter((e) => e.type === "plan_summarized").map(({ data: { call, ...rest } }) => rest);
	assert.deepEqual(summarized, [{ ...plan, choices: [], notes: [] }]);
	assert.deepEqual(events.filter((e) => e.type === "chat_note").map((e) => e.data), [{ text: "private-retention" }]);
	const visible = events.filter((e) => e.type !== "chat_note");
	const record = await api(server, "GET", "/record");
	assert.doesNotMatch(JSON.stringify([visible, record, gateway.requests, server.output()]), /private-/);
	await server.stop();
	await gateway.close();
});

test("create_issue is offered only to a profile that names it", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody({ profile: { name: "pi-lean", tools: ["read"], max_turns: 5, max_minutes: 5 } }));
	await eventsUntilFinished(server, "task-1:0");
	const offered = (gateway.requests[0]!.body.tools as { name: string }[]).map((tool) => tool.name);
	assert.equal(["create_issue", "plan_issue", "plan_summary"].some((name) => offered.includes(name)), false);
	await server.stop();
	await gateway.close();
});

test("pi's bash tool runs with no NODE_ENV, so a repo's npm ci installs its devDependencies", async () => {
	const gateway = await startGateway((n) =>
		n === 1
			? {
					body: turn({
						finish_reason: "tool_use",
						tool_calls: [{ id: "toolu_env", name: "bash", input: { command: 'echo "NODE_ENV=[${NODE_ENV:-}]"' } }],
						token: "tok-env",
					}),
				}
			: { body: DONE_TURN },
	);
	const server = await startServer(gateway.url, { HARNESS_ALLOW_BASH: "1", NODE_ENV: "production" });
	const profile = { name: "pi-lean", tools: ["bash"], max_turns: 5, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const result = events.find((e) => e.type === "tool_result" && e.data.tool === "bash");
	assert.equal(result?.data.is_error, false);
	assert.match(JSON.stringify(result?.data), /NODE_ENV=\[\]/);
	await server.stop();
	await gateway.close();
});

test("a run with no thinking level sends none, so the gateway's default applies", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	await eventsUntilFinished(server, "task-1:0");
	assert.equal("thinking" in gateway.requests[0]!.body, false);
	await server.stop();
	await gateway.close();
});

test("rejects bad run requests", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	const bash = { name: "pi-lean", tools: ["read", "bash"], max_turns: 10, max_minutes: 5 };
	assert.equal((await api(server, "POST", "/run", runBody({ profile: bash }))).status, 400);
	assert.equal((await api(server, "POST", "/run", runBody({ prompt: "" }))).status, 400);
	assert.equal((await api(server, "POST", "/run", runBody({ harness_session_id: "../escape" }))).status, 400);
	assert.equal((await api(server, "POST", "/run", runBody({ grant_key: undefined }))).status, 400);
	assert.equal((await api(server, "POST", "/run", runBody({ thinking: "extreme" }))).status, 400);
	assert.equal((await api(server, "POST", "/run", runBody({ needs_work: "yes" }))).status, 400);
	const noLimit = await api(server, "POST", "/run", runBody({ max_output_tokens: undefined }));
	assert.equal(noLimit.status, 400);
	assert.match(JSON.stringify(noLimit.json), /max_output_tokens/);
	const emptyAllow = { name: "pi-lean", tools: ["read"], max_turns: 10, max_minutes: 5, bash_allow: [] };
	assert.equal((await api(server, "POST", "/run", runBody({ profile: emptyAllow }))).status, 400);
	assert.equal((await api(server, "GET", "/status")).status, 404);
	assert.equal(gateway.requests.length, 0);
	await server.stop();
	await gateway.close();
});

test("SIGTERM during a run stops pi and exits within seconds", async () => {
	const gateway = await startGateway(() => ({ delayMs: 30_000, body: DONE_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	while (gateway.requests.length === 0) await new Promise((resolve) => setTimeout(resolve, 50));
	const startedAt = Date.now();
	server.process.kill("SIGTERM");
	const code = await new Promise((resolve) => server.process.once("exit", resolve));
	assert.equal(code, 0);
	assert.ok(Date.now() - startedAt < 5_000, `exit took ${Date.now() - startedAt} ms`);
	assert.match(server.output(), /ERROR \(server_shutdown\)/);
	assert.ok(existsSync(server.workspace));
	await gateway.close();
});

test("update_plan comes with write and records the plan as a plan_updated event", async () => {
	const steps = [
		{ step: "Read the code", status: "done" },
		{ step: "Fix the bug", status: "in_progress" },
	];
	const gateway = await startGateway((n) => ({
		body:
			n === 1
				? turn({ finish_reason: "tool_use", tool_calls: [{ id: "toolu_plan", name: "update_plan", input: { steps } }], token: "tok-plan" })
				: turn({ text: "Done.", finish_reason: "complete", token: "tok-done" }),
	}));
	const server = await startServer(gateway.url);
	const profile = { name: "pi-lean", tools: ["read", "write", "edit"], max_turns: 10, max_minutes: 5 };
	await api(server, "POST", "/run", runBody({ profile }));
	const events = await eventsUntilFinished(server, "task-1:0");
	const plans = events.filter((e) => e.type === "plan_updated");
	assert.equal(plans.length, 1);
	assert.deepEqual(plans[0]!.data.steps, steps);
	const offered = (gateway.requests[0]!.body.tools as { name: string }[]).map((t) => t.name);
	assert.ok(offered.includes("update_plan"), `update_plan is offered: ${offered.join(", ")}`);
	checkNoteOffer(gateway.requests[0]!);
	await server.stop();
	await gateway.close();
});

test("the first valid plan note travels only in a private frame, even with shared call IDs and a failed plan", async () => {
	const steps = [{ step: "Check the retry", status: "done" }];
	const note = "private-\u0085\u2028\u2029" + "🦦".repeat(289);
	const plan = (chat_note?: unknown, planSteps = steps) => ({ id: "plan", name: "update_plan", input: { steps: planSteps, chat_note } });
	const calls = [
		plan(), plan(null), plan(13), plan("  "), plan("\u0085"), plan({ text: "private-object" }), plan(note + "x"),
		plan("private-null\0"), plan("private-unpaired\uD800"),
		plan("private-invalid-plan", []), plan(note), plan("private-second"),
	];
	// The first two tokens would replay private arguments. The next call needs normal native replay.
	const turns = [
		turn({ finish_reason: "tool_use", token: "private-replay-1", tool_calls: calls }),
		turn({ finish_reason: "tool_use", token: "private-replay-2", text: "One more check.", tool_calls: [plan("private-later")] }),
		LS_TURN,
	];
	const gateway = await startGateway((n) => ({ body: turns[n - 1] ?? DONE_TURN }));
	const sessions = mkdtempSync(join(tmpdir(), "harness-test-sessions-"));
	const server = await startServer(gateway.url, { SESSION_DIR: sessions });
	await api(server, "POST", "/run", runBody({ allow_chat_note: true }));
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.equal(gateway.requests.length, 4);
	for (const request of gateway.requests) checkNoteOffer(request, "update_plan", "edit", "write");
	assert.equal(events.at(-1)!.data.status, "FINISHED");
	assert.deepEqual(events.filter((e) => e.type === "chat_note").map((e) => e.data), [{ text: note }]);
	assert.equal(events.filter((e) => e.type === "tool_result" && e.data.is_error).length, 1, "only the empty plan fails");
	assert.equal(events.filter((e) => e.type === "plan_updated").length, calls.length);
	const record = await api(server, "GET", "/record");
	assert.deepEqual(record.json.plan, steps);
	const visible = events.filter((e) => e.type !== "chat_note");
	assert.doesNotMatch(JSON.stringify([visible, record, await api(server, "GET", "/status"), server.output()]), /chat_note|private-/);
	assert.doesNotMatch(JSON.stringify(gateway.requests), /private-/);
	const history = gateway.requests[1]!.body.messages as { role: string; content: string }[];
	assert.deepEqual(history.map((m) => m.role), ["user", "assistant", "user"]);
	assert.equal(history[1]!.content, "[Tools called]");
	assert.match(history[2]!.content, /Check the retry/);
	assert.match(history[2]!.content, /Plan recorded/);
	const resumed = gateway.requests[3]!.body.messages as Record<string, unknown>[];
	assert.deepEqual(resumed[3], { role: "assistant", content: "One more check." });
	assert.deepEqual(resumed[5], { role: "assistant", content: "tok-ls" });
	assert.equal(resumed[6]!.type, "tool_result");
	assert.equal(resumed[6]!.tool_call_id, "toolu_ls");
	const saved = readdirSync(sessions, { recursive: true, encoding: "utf8" }).filter((f) => f.endsWith(".jsonl"));
	assert.ok(saved.length > 0);
	for (const file of saved) assert.doesNotMatch(readFileSync(join(sessions, file), "utf8"), /private-/);
	await api(server, "POST", "/followup", { run_id: "next", prompt: "Go on.", grant_key: "another" });
	await eventsUntilFinished(server, "next", events.at(-1)!.id);
	checkNoteOffer(gateway.requests.at(-1)!);
	assert.doesNotMatch(JSON.stringify(gateway.requests.at(-1)), /private-/);
	await server.stop();
	await gateway.close();
});

for (const { tool, refused, accepted } of [
	{
		tool: "edit",
		refused: { path: "hello.txt", edits: [{ oldText: "absent", newText: "hi" }] },
		accepted: { path: "hello.txt", edits: [{ oldText: "hello", newText: "hi" }] },
	},
	{ tool: "write", refused: { path: "hello.txt/inside", content: "hi there\n" }, accepted: { path: "hello.txt", content: "hi there\n" } },
]) {
	test(`a worker's note goes with its first ${tool} that succeeds, and pi never sees it`, async () => {
		const steps = [{ step: "Greet", status: "done" }];
		const call = (name: string, input: Record<string, unknown>, chat_note: string) =>
			turn({ finish_reason: "tool_use", token: "private-replay", tool_calls: [{ id: name, name, input: { ...input, chat_note } }] });
		const turns = [
			call(tool, refused, "private-refused"),
			call(tool, accepted, "private-accepted"),
			call("update_plan", { steps }, "private-second"),
		];
		const gateway = await startGateway((n) => ({ body: turns[n - 1] ?? DONE_TURN }));
		const sessions = mkdtempSync(join(tmpdir(), "harness-test-sessions-"));
		const server = await startServer(gateway.url, { SESSION_DIR: sessions });
		writeFileSync(join(server.workspace, "hello.txt"), "hello there\n");
		await api(server, "POST", "/run", runBody({ allow_chat_note: true }));
		const events = await eventsUntilFinished(server, "task-1:0");

		assert.equal(gateway.requests.length, 4);
		for (const request of gateway.requests) checkNoteOffer(request, "update_plan", "edit", "write");
		const declared = (gateway.requests[0]!.body.tools as { name: string; input_schema: Record<string, unknown> }[]).find((t) => t.name === tool)!;
		assert.deepEqual(Object.keys(declared.input_schema.properties as object), [...Object.keys(accepted), "chat_note"], "pi's own fields stay");
		assert.deepEqual(declared.input_schema.required, Object.keys(accepted));

		assert.deepEqual(events.filter((e) => e.type === "chat_note").map((e) => e.data), [{ text: "private-accepted" }]);
		assert.deepEqual(events.filter((e) => e.type === "tool_call").map((e) => e.data.args), [refused, accepted, { steps }]);
		assert.deepEqual(events.filter((e) => e.type === "tool_result").map((e) => e.data.is_error), [true, false, false]);
		assert.deepEqual(events.filter((e) => e.type === "file_changed").map((e) => e.data), [{ path: "hello.txt", tool }]);
		assert.equal(readFileSync(join(server.workspace, "hello.txt"), "utf8"), "hi there\n");

		const visible = events.filter((e) => e.type !== "chat_note");
		const saved = readdirSync(sessions, { recursive: true, encoding: "utf8" }).filter((f) => f.endsWith(".jsonl"));
		assert.ok(saved.length > 0);
		const kept = [
			visible, await api(server, "GET", "/record"), await api(server, "GET", "/status"), gateway.requests, server.output(),
			...saved.map((f) => readFileSync(join(sessions, f), "utf8")),
		];
		assert.doesNotMatch(JSON.stringify(kept), /private-/);
		await server.stop();
		await gateway.close();
	});
}

test("an unsolicited note stays private and reattaching cannot opt a session in", async () => {
	const input = { steps: [{ step: "Read the code", status: "done" }], chat_note: "private-off" };
	const gateway = await startGateway((n) => ({
		body: n % 2 === 0 ? DONE_TURN : turn({ finish_reason: "tool_use", token: `private-off-${n}`, tool_calls: [{ id: "plan", name: "update_plan", input }] }),
	}));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	assert.equal((await api(server, "POST", "/run", runBody({ allow_chat_note: true }))).status, 200);
	const events = await eventsUntilFinished(server, "task-1:0");
	await api(server, "POST", "/followup", { run_id: "next", prompt: "Go on.", grant_key: "another", allow_chat_note: true });
	const next = await eventsUntilFinished(server, "next", events.at(-1)!.id);
	assert.equal(gateway.requests.length, 4);
	for (const request of gateway.requests) checkNoteOffer(request);
	for (const stream of [events, next]) assert.deepEqual(stream.find((e) => e.type === "plan_updated")?.data.steps, input.steps);
	assert.doesNotMatch(JSON.stringify([events, next, server.output(), gateway.requests]), /chat_note|private-off/);
	await server.stop();
	await gateway.close();
});

test("GET /record returns the run's final words, plan, files and how each acceptance check ended", async () => {
	const steps = [{ step: "Write the file", status: "done" }];
	const call = (id: string, name: string, input: Record<string, unknown>) =>
		turn({ finish_reason: "tool_use", tool_calls: [{ id: `toolu_${id}`, name, input }], token: `tok-${id}` });
	const replies = [
		call("plan", "update_plan", { steps }),
		WRITE_TURN,
		call("check1", "bash", { command: "test -f missing.txt" }),
		call("check2", "bash", { command: "cd  WORKSPACE &&  test -f hello.txt" }),
		call("other", "bash", { command: "false" }),
		turn({ text: "  Wrote hello.txt, and test -f hello.txt passes.  ", finish_reason: "complete", token: "tok-done" }),
	];
	let workspace = "";
	const gateway = await startGateway((n) => ({
		body: JSON.parse(JSON.stringify(replies[n - 1] ?? DONE_TURN).replace("WORKSPACE", workspace)),
	}));
	const server = await startServer(gateway.url, { HARNESS_ALLOW_BASH: "1" });
	workspace = server.workspace;
	const profile = { name: "pi-lean", tools: ["read", "write", "bash"], max_turns: 10, max_minutes: 5 };
	const checks = ["test -f hello.txt", "test -f missing.txt", "make lint"];
	assert.equal((await api(server, "GET", "/record")).status, 404, "no run, no record");
	await api(server, "POST", "/run", runBody({ profile, acceptance_checks: checks }));
	await eventsUntilFinished(server, "task-1:0");

	const record = await api(server, "GET", "/record?run_id=task-1:0");
	assert.equal(record.status, 200);
	assert.deepEqual(record.json, {
		run_id: "task-1:0",
		status: "FINISHED",
		final_text: "Wrote hello.txt, and test -f hello.txt passes.",
		plan: steps,
		files_changed: ["hello.txt"],
		checks: [
			{ check: "test -f hello.txt", ran: true, passed: true },
			{ check: "test -f missing.txt", ran: true, passed: false },
			{ check: "make lint", ran: false, passed: null },
		],
		commands: { run: 3, failed: 2 },
	});
	assert.equal((await api(server, "GET", "/record?run_id=nope")).status, 404);
	await server.stop();
	await gateway.close();
});

test("a message or a stop with no run in progress is refused", async () => {
	const gateway = await startGateway(() => ({ body: turn({ text: "Done.", finish_reason: "complete", token: "tok" }) }));
	const server = await startServer(gateway.url);
	const message = await api(server, "POST", "/messages", { text: "Use the helper.", when: "next_turn" });
	assert.equal(message.status, 409);
	const stop = await api(server, "POST", "/stop", {});
	assert.equal(stop.status, 409);
	await server.stop();
	await gateway.close();
});

const TIDY_SKILL = {
	name: "tidy-notes",
	files: {
		"SKILL.md": "---\nname: tidy-notes\ndescription: Tidy a file of notes, one idea per line.\n---\n\nRead the notes, then tidy them.\n",
		"scripts/tidy.py": "print('tidy')\n",
	},
};

test("a run loads the skills it is sent, and tells the model of them", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);

	const run = await api(server, "POST", "/run", runBody({ skills: [TIDY_SKILL] }));
	assert.equal(run.status, 202);
	await eventsUntilFinished(server, "task-1:0");

	const sent = JSON.stringify(gateway.requests[0]!.body);
	assert.ok(sent.includes("tidy-notes"), "the model is told the skill's name");
	assert.ok(sent.includes("Tidy a file of notes, one idea per line."), "and what it is for");
	assert.ok(sent.includes("run-skills"), "and where to read it: the server's own directory, not the repo");
	assert.ok(!sent.includes("Read the notes, then tidy them."), "its instructions are read when it is used, not sent up front");
	await server.stop();
	await gateway.close();
});

test("a run sent no skills loads none", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	await eventsUntilFinished(server, "task-1:0");
	assert.ok(!JSON.stringify(gateway.requests[0]!.body).includes("run-skills"));
	await server.stop();
	await gateway.close();
});

test("a run sent the repository's guidance has it in its system prompt, after the server's own instructions", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	const guidance = "--- the repository's guidance: AGENTS.md ---\nRun `make check` before finishing.\n--- end of the repository's guidance ---";
	await api(server, "POST", "/run", runBody({ guidance }));
	await eventsUntilFinished(server, "task-1:0");
	const sent = JSON.stringify(gateway.requests[0]!.body);
	assert.ok(sent.includes("Run `make check` before finishing."), "the guidance goes to the model");
	assert.ok(sent.indexOf("Before each tool call") < sent.indexOf("make check"), "after the server's own instructions");
	await server.stop();
	await gateway.close();
});

test("a run sent no guidance has none, and guidance that is not text is refused", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	const refused = await api(server, "POST", "/run", runBody({ guidance: 7 }));
	assert.equal(refused.status, 400);
	await api(server, "POST", "/run", runBody());
	await eventsUntilFinished(server, "task-1:0");
	assert.ok(!JSON.stringify(gateway.requests[0]!.body).includes("the repository's guidance"));
	await server.stop();
	await gateway.close();
});

test("a skill whose file would leave its directory, or that has no SKILL.md, is refused", async () => {
	const gateway = await startGateway(() => ({ body: DONE_TURN }));
	const server = await startServer(gateway.url);
	const escaping = { name: "tidy-notes", files: { "SKILL.md": "x", "../../etc/passwd": "x" } };
	const refused = await api(server, "POST", "/run", runBody({ skills: [escaping] }));
	assert.equal(refused.status, 400);
	assert.match(String(refused.json.error), /leaves the skill's directory/);
	const empty = await api(server, "POST", "/run", runBody({ skills: [{ name: "tidy-notes", files: { "notes.md": "x" } }] }));
	assert.equal(empty.status, 400);
	const misnamed = await api(server, "POST", "/run", runBody({ skills: [{ name: "../up", files: { "SKILL.md": "x" } }] }));
	assert.equal(misnamed.status, 400);
	assert.equal(gateway.requests.length, 0, "no run started");
	await server.stop();
	await gateway.close();
});

const CUT_OFF_TURN = turn({
	text: "I will write the whole file",
	finish_reason: "length",
	tool_calls: [{ id: "toolu_cut", name: "write", input: { path: "partial.txt", content: "half" } }],
	token: "tok-cut",
});

test("a reply cut off at the output limit is not the end: the model is told, and the run goes on", async () => {
	const gateway = await startGateway((n) => ({ body: n === 1 ? CUT_OFF_TURN : n === 2 ? WRITE_TURN : DONE_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "FINISHED");
	assert.equal(finished.data.end_reason, "completed");
	assert.equal(gateway.requests.length, 3);
	const next = JSON.stringify(gateway.requests[1]!.body.messages);
	assert.match(next, /cut off at the output limit/);
	assert.match(next, /one edit or one file per tool call/);
	assert.equal(existsSync(join(server.workspace, "partial.txt")), false, "a cut-off tool call is never applied");
	assert.equal(existsSync(join(server.workspace, "hello.txt")), true);
	const cut = events.filter((e) => e.type === "reply_cut_off");
	assert.equal(cut.length, 1);
	assert.equal(cut[0]!.data.in_a_row, 1);
	await server.stop();
	await gateway.close();
});

test("three cut-off replies in a row end the run with ERROR cut_off", async () => {
	const gateway = await startGateway(() => ({ body: CUT_OFF_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	const events = await eventsUntilFinished(server, "task-1:0");
	const finished = events.at(-1)!;
	assert.equal(finished.data.status, "ERROR");
	assert.equal(finished.data.end_reason, "cut_off");
	assert.match(String(finished.data.error), /output limit/);
	assert.equal(gateway.requests.length, 3);
	assert.equal(events.filter((e) => e.type === "reply_cut_off").length, 3);
	await server.stop();
	await gateway.close();
});

test("a reply that is not cut off resets the count", async () => {
	const replies = [CUT_OFF_TURN, CUT_OFF_TURN, LS_TURN, CUT_OFF_TURN, CUT_OFF_TURN, DONE_TURN];
	const gateway = await startGateway((n) => ({ body: replies[n - 1]! }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody());
	const events = await eventsUntilFinished(server, "task-1:0");
	assert.equal(events.at(-1)!.data.end_reason, "completed");
	assert.equal(gateway.requests.length, 6);
	await server.stop();
	await gateway.close();
});

test("the output limit sent to the model is the run's max_output_tokens", async () => {
	const gateway = await startGateway((n) => ({ body: n === 1 ? WRITE_TURN : DONE_TURN }));
	const server = await startServer(gateway.url);
	await api(server, "POST", "/run", runBody({ max_output_tokens: 12345 }));
	await eventsUntilFinished(server, "task-1:0");
	assert.deepEqual(
		gateway.requests.map((r) => r.body.max_response_tokens),
		[12345, 12345],
	);
	await server.stop();
	await gateway.close();
});
