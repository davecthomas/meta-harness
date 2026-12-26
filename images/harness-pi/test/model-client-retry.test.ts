// Created by the meta-harness in run t-cef99eb56810:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

/** Model client retry: a local stub stands in for the HTTP Gateway, and another for the egress proxy. */
import assert from "node:assert/strict";
import { createServer, type Server } from "node:http";
import { connect, type AddressInfo } from "node:net";
import { test } from "node:test";
import { fetch as undiciFetch, getGlobalDispatcher, ProxyAgent, setGlobalDispatcher } from "undici";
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

/**
 * A string body is sent as plain text, as a proxy in front of the gateway answers, and anything else as JSON.
 * "close" drops the connection with no answer.
 */
type Handler = (attempt: number) => { status: number; body: unknown; requestId?: string } | "close";

async function stub(handler: Handler): Promise<{ server: Server; url: string; bodies: string[] }> {
	const bodies: string[] = [];
	const server = createServer((req, res) => {
		let data = "";
		req.on("data", (c) => (data += c));
		req.on("end", () => {
			bodies.push(data);
			const answer = handler(bodies.length);
			if (answer === "close") {
				req.socket.destroy();
				return;
			}
			const text = typeof answer.body === "string";
			const named = answer.requestId ? { "x-request-id": answer.requestId } : {};
			res.writeHead(answer.status, { "content-type": text ? "text/plain" : "application/json", ...named });
			res.end(text ? (answer.body as string) : JSON.stringify(answer.body));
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

/**
 * Stands in for the egress proxy, the sandbox's only way out: each CONNECT gets the status `refuse` returns for its
 * attempt, as the real one answers 502 when it cannot reach the gateway, or else a tunnel to the target.
 */
async function egressProxy(refuse: (attempt: number) => number | undefined): Promise<{ server: Server; url: string; connects: () => number }> {
	let connects = 0;
	const server = createServer();
	server.on("connect", (req, socket, head) => {
		connects += 1;
		const status = refuse(connects);
		if (status !== undefined) {
			socket.end(`HTTP/1.1 ${status} Refused\r\nContent-Length: 0\r\n\r\n`);
			return;
		}
		const [host, port] = String(req.url).split(":");
		const upstream = connect(Number(port), host, () => {
			socket.write("HTTP/1.1 200 Connection established\r\n\r\n");
			upstream.write(head);
			upstream.pipe(socket);
			socket.pipe(upstream);
		});
		upstream.on("error", () => socket.destroy());
		socket.on("error", () => upstream.destroy());
	});
	await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
	return { server, url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, connects: () => connects };
}

/** Runs `body` with fetch going through the proxy at `proxyUrl` the way the harness server sends it (server/proxy.ts). */
async function throughProxy<T>(proxyUrl: string, body: () => Promise<T>): Promise<T> {
	const before = { dispatcher: getGlobalDispatcher(), fetch: globalThis.fetch };
	const agent = new ProxyAgent({ uri: proxyUrl, allowH2: false, proxyTunnel: true });
	setGlobalDispatcher(agent);
	globalThis.fetch = undiciFetch as unknown as typeof fetch;
	try {
		return await body();
	} finally {
		setGlobalDispatcher(before.dispatcher);
		globalThis.fetch = before.fetch;
		await agent.close();
	}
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
	assert.match(logs[0], /ECONNREFUSED/);
	// Named so the run counts toward the gateway's outage (src/meta_harness/outside.py).
	assert.match(String(result.errorMessage), /^HTTP Gateway unavailable after \d+ attempts \(ECONNREFUSED\)$/);
	assert.ok(elapsed >= 250 && elapsed < 2000, `elapsed ${elapsed}`);
});

for (const [status, error] of [
	[503, "provider_not_configured"],
	[503, "secret_store_not_configured"],
	[502, "provider_unavailable"],
	[502, "provider_auth_failed"],
	[502, "provider_error"],
] as const) {
	test(`a ${status} the gateway answered with ${error} returns at once and names the code`, async () => {
		const s = await stub(() => ({ status, body: { error, detail: "the gateway said why" } }));
		const { result, logs, calls } = await runTurn(s.url, { retryBudgetMs: 300 });
		s.server.close();
		assert.equal(result.stopReason, "error");
		assert.equal(s.bodies.length, 1, "the turn is sent once");
		assert.equal(logs.length, 0);
		assert.equal(calls[0].errorCode, error);
		// The code tells a provider's failure from the gateway's own (src/meta_harness/outside.py).
		assert.equal(String(result.errorMessage), `HTTP Gateway answered ${status} (${error}): "the gateway said why"`);
	});
}

for (const error of ["run_grant_store_unavailable", "secret_store_unavailable"]) {
	test(`a 503 ${error}, then a success, finishes the turn with the same body`, async () => {
		// The gateway turned the turn away before it called a provider, so sending it again is harmless.
		const s = await stub((n) => (n === 1 ? { status: 503, body: { error, detail: "store down" } } : { status: 200, body: OK }));
		const { result, logs, calls } = await runTurn(s.url);
		s.server.close();
		assert.equal(result.stopReason, "stop");
		assert.equal(s.bodies.length, 2);
		assert.equal(s.bodies[0], s.bodies[1]);
		assert.equal(logs.length, 1);
		assert.match(logs[0], new RegExp(`HTTP 503 ${error}`));
		assert.equal(calls.length, 1, "one call recorded, the one that answered");
		assert.equal(calls[0].errorCode, undefined);
	});
}

for (const place of ["header", "body"]) {
	test(`a store that stays down fails the turn within the bound and names the gateway, its id in the ${place}`, async () => {
		const s = await stub((n) => {
			const body = { error: "run_grant_store_unavailable", detail: "store down" };
			const id = `try-${n}`;
			return place === "header" ? { status: 503, requestId: id, body } : { status: 503, body: { ...body, request_id: id } };
		});
		const { result, logs, calls } = await runTurn(s.url, { retryBudgetMs: 300 });
		s.server.close();
		assert.equal(result.stopReason, "error");
		assert.ok(logs.length >= 2);
		assert.ok(s.bodies.length >= 2);
		assert.match(String(result.errorMessage), /^HTTP Gateway unavailable after \d+ attempts \(HTTP 503 run_grant_store_unavailable\)$/);
		assert.equal(calls[0].requestId, `try-${s.bodies.length}`, "the id of the last attempt");
	});
}

test("a 502 with a code is the gateway's answer, not a store outage, and is not retried", async () => {
	const s = await stub(() => ({ status: 502, body: { error: "run_grant_store_unavailable", detail: "odd" } }));
	const { result, logs } = await runTurn(s.url, { retryBudgetMs: 300 });
	s.server.close();
	assert.equal(result.stopReason, "error");
	assert.equal(s.bodies.length, 1);
	assert.equal(logs.length, 0);
});

test("a 503 with no body is retried", async () => {
	const s = await stub((n) => (n === 1 ? { status: 503, body: "" } : { status: 200, body: OK }));
	const { result, logs } = await runTurn(s.url);
	s.server.close();
	assert.equal(result.stopReason, "stop");
	assert.equal(s.bodies.length, 2);
	assert.match(logs[0], /HTTP 503/);
});

test("a 502 a proxy wrote, not the gateway, is retried", async () => {
	const s = await stub((n) => (n === 1 ? { status: 502, body: "could not reach gateway:8080\n" } : { status: 200, body: OK }));
	const { result, logs } = await runTurn(s.url);
	s.server.close();
	assert.equal(result.stopReason, "stop");
	assert.equal(s.bodies.length, 2);
	assert.equal(s.bodies[0], s.bodies[1]);
	assert.match(logs[0], /HTTP 502/);
});

test("a failed answer that is not JSON keeps the request id of its header", async () => {
	const s = await stub(() => ({ status: 500, requestId: "from-header", body: "Internal Server Error" }));
	const { result, calls } = await runTurn(s.url);
	s.server.close();
	assert.equal(result.stopReason, "error");
	assert.equal(calls[0].requestId, "from-header");
});

test("a turn whose last attempt got no answer names no request", async () => {
	// The first attempt's id is of a request the gateway turned away, not of the one that failed.
	const s = await stub((n) => (n === 1 ? { status: 503, requestId: "try-1", body: "" } : "close"));
	const { result, calls } = await runTurn(s.url, { retryBudgetMs: 100 });
	s.server.close();
	assert.equal(result.stopReason, "error");
	assert.equal(calls[0].requestId, undefined);
});

test("a connection closed with no answer is retried", async () => {
	const s = await stub((n) => (n === 1 ? "close" : { status: 200, body: OK }));
	const { result, logs } = await runTurn(s.url);
	s.server.close();
	assert.equal(result.stopReason, "stop");
	assert.equal(s.bodies.length, 2);
	assert.match(logs[0], /UND_ERR_SOCKET|ECONNRESET/);
});

test("a host that does not resolve fails at once", async () => {
	// `.invalid` never resolves (RFC 6761). A sandbox with no DNS answers EAI_AGAIN in place of ENOTFOUND.
	const { result, logs } = await runTurn("http://gateway.invalid", { retryBudgetMs: 300 });
	assert.equal(result.stopReason, "error");
	assert.equal(logs.length, 0, "not retried");
	assert.match(String(result.errorMessage), /^HTTP Gateway call failed \((ENOTFOUND|EAI_\w+)\)$/);
});

test("a gateway the egress proxy cannot reach is retried", async () => {
	const s = await stub(() => ({ status: 200, body: OK }));
	const proxy = await egressProxy((n) => (n === 1 ? 502 : undefined));
	const { result, logs } = await throughProxy(proxy.url, () => runTurn(s.url));
	proxy.server.close();
	s.server.close();
	assert.equal(result.stopReason, "stop");
	assert.equal(proxy.connects(), 2);
	assert.equal(s.bodies.length, 1);
	assert.match(logs[0], /egress proxy answered 502/);
});

test("a turn the egress proxy refuses fails at once", async () => {
	const port = await freePort();
	const proxy = await egressProxy(() => 403);
	const { result, logs } = await throughProxy(proxy.url, () => runTurn(`http://127.0.0.1:${port}`, { retryBudgetMs: 300 }));
	proxy.server.close();
	assert.equal(result.stopReason, "error");
	assert.equal(proxy.connects(), 1);
	assert.equal(logs.length, 0);
	assert.match(String(result.errorMessage), /^HTTP Gateway call failed \(egress proxy answered 403\)$/);
});
