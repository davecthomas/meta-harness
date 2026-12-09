// Created by the meta-harness in run t-cef99eb56810:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

/** Model client retry: a local stub stands in for the HTTP Gateway. */
import assert from "node:assert/strict";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { test } from "node:test";
import { createModelClientStream, type ModelCallRecord } from "../extension/model-client.ts";

const OK = {
	text: "hello",
	tool_calls: [],
	finish_reason: "complete",
	usage: { input_tokens: 1, output_tokens: 1, cached_input_tokens: null, cache_write_5m_tokens: null, cache_write_1h_tokens: null, total_tokens: 2 },
	usd_cost: "0.01",
	cache_hit: false,
	conversation_token: null,
	engine: "stub",
	model: "m",
	served_by_fallback: false,
	run_grant: null,
};

type Handler = (attempt: number) => { status: number; body: unknown };

async function stub(handler: Handler): Promise<{ server: Server; url: string; bodies: string[] }> {
	const bodies: string[] = [];
	const server = createServer((req, res) => {
		let data = "";
		req.on("data", (c) => (data += c));
		req.on("end", () => {
			bodies.push(data);
			const { status, body } = handler(bodies.length);
			res.writeHead(status, { "content-type": "application/json" });
			res.end(JSON.stringify(body));
		});
	});
	await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
	return { server, url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, bodies };
}

async function freePort(): Promise<number> {
	const s = createServer();
	await new Promise<void>((r) => s.listen(0, "127.0.0.1", r));
	const port = (s.address() as AddressInfo).port;
	await new Promise((r) => s.close(r));
	return port;
}

async function runTurn(gatewayUrl: string, extra: Record<string, unknown> = {}) {
	const logs: string[] = [];
	const calls: ModelCallRecord[] = [];
	const streamSimple = createModelClientStream({
		gatewayUrl,
		currentRun: () => ({ grantKey: "k", cacheKey: "c", maxOutputTokens: 100 }),
		onModelCall: (c) => calls.push(c),
		onRetry: (m) => logs.push(m),
		retryBaseDelayMs: 5,
		retryMaxDelayMs: 20,
		...extra,
	});
	const model = { id: "run-model", api: "x", provider: "ai-api-unified", maxTokens: 100 } as never;
	const context = { messages: [{ role: "user", content: "hi", timestamp: 1 }] } as never;
	const result = await streamSimple(model, context).result();
	return { result, logs, calls };
}

test("a refused connection, then a success, finishes the turn", async () => {
	const port = await freePort();
	let server: Server | undefined;
	const starter = setTimeout(async () => {
		server = createServer((req, res) => {
			req.resume();
			req.on("end", () => {
				res.writeHead(200, { "content-type": "application/json" });
				res.end(JSON.stringify(OK));
			});
		});
		server.listen(port, "127.0.0.1");
	}, 60);
	const { result, logs } = await runTurn(`http://127.0.0.1:${port}`);
	clearTimeout(starter);
	server?.close();
	assert.equal(result.stopReason, "stop");
	assert.ok(logs.length >= 1);
	assert.match(logs[0], /attempt 1/);
});

test("a 503, then a success, finishes the turn with the same body", async () => {
	const s = await stub((n) => (n === 1 ? { status: 503, body: { detail: "restarting" } } : { status: 200, body: OK }));
	const { result, logs } = await runTurn(s.url);
	s.server.close();
	assert.equal(result.stopReason, "stop");
	assert.equal(s.bodies.length, 2);
	assert.equal(s.bodies[0], s.bodies[1]);
	assert.equal(logs.length, 1);
	assert.match(logs[0], /503/);
});

test("a provider error answered by the gateway is not retried", async () => {
	const s = await stub(() => ({ status: 500, body: { error: "provider_error", detail: "boom" } }));
	const { result, logs, calls } = await runTurn(s.url);
	s.server.close();
	assert.equal(result.stopReason, "error");
	assert.equal(s.bodies.length, 1);
	assert.equal(logs.length, 0);
	assert.equal(calls[0].errorCode, "provider_error");
});

test("calls that stay refused stop within the bound and fail the turn", async () => {
	const port = await freePort();
	const started = Date.now();
	const { result, logs } = await runTurn(`http://127.0.0.1:${port}`, { retryBudgetMs: 300 });
	const elapsed = Date.now() - started;
	assert.equal(result.stopReason, "error");
	assert.ok(logs.length >= 2);
	assert.ok(elapsed >= 250 && elapsed < 2000, `elapsed ${elapsed}`);
});
