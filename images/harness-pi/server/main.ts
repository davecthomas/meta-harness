/**
 * The harness server: the Run API over pi's SDK (technical design section 8.2).
 *
 *   node server/main.ts
 *
 * Environment:
 *   HARNESS_SERVER_TOKEN  the token every request must send as `Authorization: Bearer <token>`. Left out, the
 *                         server takes its token from the first `POST /token`, which the worker sends before
 *                         anything else: the token is then in no process's environment, where anything the
 *                         agent runs could read it (/proc/1/environ).
 *   PORT, HOST            default 8090, 127.0.0.1. PORT=0 picks a free port.
 *   GATEWAY_URL           HTTP Gateway base URL (default http://localhost:8080)
 *   WORKSPACE_DIR         pi's working directory (default: a new temporary directory).
 *                         In the sandbox image it is /workspace, with the repo cloned in it.
 *   SESSION_DIR           where pi writes the session file (default: a new temporary directory)
 *   HARNESS_ALLOW_BASH    1 lets a profile name the bash tool. Leave it off outside a sandbox.
 *   HEARTBEAT_SECONDS     heartbeat event interval while a run is active (default 5)
 *   HTTPS_PROXY, HTTP_PROXY, NO_PROXY
 *                         when set, the server's own calls (the HTTP Gateway) go through the proxy.
 *                         In a per-run sandbox this is the egress proxy.
 *
 * Runs under plain `node`, which strips the TypeScript types. Node 22.19 or later.
 */

import { timingSafeEqual } from "node:crypto";
import { mkdtempSync } from "node:fs";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { RunEvent } from "./event-log.ts";
import {
	Harness,
	HttpError,
	type FollowupRequest,
	type Profile,
	type RunRequest,
	THINKING_LEVELS,
	type ThinkingLevel,
	type RunSkill,
	SKILL_NAME,
	safeSkillPath,
} from "./harness.ts";
import { useEnvProxy } from "./proxy.ts";

const log = (text: string) => console.log(`[harness-server] ${text}`);

// The token that commands this server. The worker sends it in POST /token once the server is up, so it is
// held only in this process's memory. Deleting a variable from process.env hides it from child processes, but
// /proc/1/environ keeps what the process started with, and pi's bash tool runs under this server's uid: a
// token passed in the environment was the agent's to read, and with it to steer, stop or cancel its own run.
// A worker from before this still passes it in the environment, and is served as before.
let serverToken: string | undefined = process.env.HARNESS_SERVER_TOKEN || undefined;
delete process.env.HARNESS_SERVER_TOKEN;
// The least a token may be: the worker's are 43 characters.
const MIN_TOKEN_CHARS = 32;

// The sandbox holds no provider keys. Drop any the environment passed in, so pi's
// built-in providers have nothing to authenticate with.
for (const name of Object.keys(process.env)) {
	if (/(_API_KEY|_AUTH_TOKEN|_OAUTH_TOKEN|^AWS_|^GOOGLE_APPLICATION_CREDENTIALS$)/.test(name)) delete process.env[name];
}
// pi's bash tool inherits this environment, and NODE_ENV=production there makes the task's own `npm ci` skip
// devDependencies, so a repo's typecheck and tests fail as written. The task's repo decides its own NODE_ENV.
delete process.env.NODE_ENV;

// harness.ts has loaded pi's SDK by now, so this replaces the dispatcher it installed.
useEnvProxy(log);

const harness = await Harness.create({
	gatewayUrl: process.env.GATEWAY_URL ?? "http://localhost:8080",
	workspaceDir: process.env.WORKSPACE_DIR || mkdtempSync(join(tmpdir(), "harness-workspace-")),
	sessionDir: process.env.SESSION_DIR || mkdtempSync(join(tmpdir(), "harness-sessions-")),
	agentDir: mkdtempSync(join(tmpdir(), "harness-agent-")),
	allowBash: process.env.HARNESS_ALLOW_BASH === "1",
	heartbeatSeconds: Number(process.env.HEARTBEAT_SECONDS ?? 5),
	log,
});

harness.events.subscribe((event) => {
	if (event.type !== "chat_note") log(`#${event.id} ${event.run_id} ${event.type} ${summarize(event)}`);
});

// A run's body carries its skills' files, each skill up to 2 MB (the control plane's limit), so it may be large.
const MAX_BODY_BYTES = 8_000_000;
const ID_PATTERN = /^[A-Za-z0-9._:-]{1,200}$/;
const SESSION_ID_PATTERN = /^[A-Za-z0-9._-]{1,128}$/;

function summarize(event: RunEvent): string {
	const d = event.data;
	switch (event.type) {
		case "model_call":
			return d.error
				? `error: ${d.error}`
				: `${d.engine}:${d.model} finish=${d.finish_reason} tokens in=${d.input_tokens} out=${d.output_tokens} usd=${d.usd}`;
		case "tool_call":
			return `${d.tool} ${JSON.stringify(d.args).slice(0, 120)}`;
		case "tool_result":
			return `${d.tool} ${d.is_error ? "failed" : "done"}`;
		case "file_changed":
			return `${d.path}`;
		case "issue_drafted":
			return `${d.draft_id} in ${d.repo}: ${d.title}`;
		case "issue_planned":
			return `${d.ref}: ${d.decision}`;
		case "plan_summarized":
			return `${(d.gaps as unknown[]).length} gaps`;
		case "review_submitted":
			return `verdict ${d.verdict}, ${(d.findings as unknown[]).length} findings`;
		case "run_finished":
			return `${d.status} ${d.end_reason}`;
		default:
			return JSON.stringify(d).slice(0, 120);
	}
}

function authorized(request: IncomingMessage): boolean {
	const header = request.headers.authorization ?? "";
	const presented = Buffer.from(header.startsWith("Bearer ") ? header.slice(7) : "");
	// Until the worker has set the token, nothing is authorized.
	if (!serverToken) return false;
	const expected = Buffer.from(serverToken);
	return presented.length === expected.length && timingSafeEqual(presented, expected);
}

function send(response: ServerResponse, status: number, body: unknown): void {
	response.writeHead(status, { "content-type": "application/json" });
	response.end(JSON.stringify(body));
}

async function readJson(request: IncomingMessage): Promise<Record<string, unknown>> {
	const chunks: Buffer[] = [];
	let size = 0;
	for await (const chunk of request) {
		size += (chunk as Buffer).length;
		if (size > MAX_BODY_BYTES) throw new HttpError(413, "The request body is over 8 MB.");
		chunks.push(chunk as Buffer);
	}
	try {
		const parsed: unknown = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
		if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
	} catch {
		// fall through
	}
	throw new HttpError(400, "The request body must be a JSON object.");
}

function text(body: Record<string, unknown>, field: string, pattern?: RegExp): string {
	const value = body[field];
	if (typeof value !== "string" || value.length === 0) throw new HttpError(400, `"${field}" must be a non-empty string.`);
	if (pattern && !pattern.test(value)) throw new HttpError(400, `"${field}" has characters or a length the server does not accept.`);
	return value;
}

function stringList(value: unknown, field: string): string[] {
	if (!Array.isArray(value) || !value.every((item) => typeof item === "string")) {
		throw new HttpError(400, `"${field}" must be a list of strings.`);
	}
	return value as string[];
}

function positive(value: unknown, field: string): number {
	if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) throw new HttpError(400, `"${field}" must be a positive number.`);
	return value;
}

function parseProfile(value: unknown): Profile {
	if (!value || typeof value !== "object") throw new HttpError(400, `"profile" must be an object.`);
	const p = value as Record<string, unknown>;
	const tools = stringList(p.tools, "profile.tools");
	if (tools.length === 0) throw new HttpError(400, `"profile.tools" must name at least one tool.`);
	const profile: Profile = {
		name: text(p, "name"),
		tools,
		max_turns: Math.floor(positive(p.max_turns, "profile.max_turns")),
		max_minutes: positive(p.max_minutes, "profile.max_minutes"),
	};
	if (p.bash_allow !== undefined && p.bash_allow !== null) {
		profile.bash_allow = stringList(p.bash_allow, "profile.bash_allow");
		if (profile.bash_allow.length === 0) throw new HttpError(400, `"profile.bash_allow" must name at least one program.`);
	}
	return profile;
}

function parseThinking(value: unknown): ThinkingLevel | undefined {
	if (value === undefined || value === null) return undefined;
	if (typeof value !== "string" || !(THINKING_LEVELS as readonly string[]).includes(value)) {
		throw new HttpError(400, `"thinking" must be one of ${THINKING_LEVELS.join(", ")}.`);
	}
	return value as ThinkingLevel;
}

/** The run's output limit: required, since the harness holds no limit of its own. */
function parseMaxOutputTokens(value: unknown): number {
	if (typeof value !== "number" || !Number.isInteger(value) || value < 1) {
		throw new HttpError(400, `"max_output_tokens" must be a whole number of at least 1.`);
	}
	return value;
}

/** The run's skills: each a name and its files, every path staying inside the skill's own directory. */
function parseSkills(value: unknown): RunSkill[] | undefined {
	if (value === undefined || value === null) return undefined;
	if (!Array.isArray(value)) throw new HttpError(400, `"skills" must be a list.`);
	return value.map((item, index) => {
		const skill = item as Record<string, unknown>;
		const name = skill && typeof skill === "object" ? skill.name : undefined;
		if (typeof name !== "string" || !SKILL_NAME.test(name)) throw new HttpError(400, `"skills[${index}].name" is not a skill's name.`);
		const files = skill.files;
		if (!files || typeof files !== "object" || Array.isArray(files)) throw new HttpError(400, `"skills[${index}].files" must map each path to its text.`);
		for (const [path, text] of Object.entries(files as Record<string, unknown>)) {
			if (typeof text !== "string") throw new HttpError(400, `"skills[${index}].files" must map each path to its text.`);
			if (!safeSkillPath(path)) throw new HttpError(400, `Skill ${name}: the path ${JSON.stringify(path)} leaves the skill's directory.`);
		}
		if (!("SKILL.md" in (files as object))) throw new HttpError(400, `Skill ${name} has no SKILL.md.`);
		return { name, files: files as Record<string, string> };
	});
}

function parseRun(body: Record<string, unknown>): RunRequest {
	return {
		run_id: text(body, "run_id", ID_PATTERN),
		harness_session_id: text(body, "harness_session_id", SESSION_ID_PATTERN),
		prompt: text(body, "prompt"),
		acceptance_checks: body.acceptance_checks === undefined ? [] : stringList(body.acceptance_checks, "acceptance_checks"),
		profile: parseProfile(body.profile),
		thinking: parseThinking(body.thinking),
		max_output_tokens: parseMaxOutputTokens(body.max_output_tokens),
		grant_key: text(body, "grant_key"),
		skills: parseSkills(body.skills),
		guidance: parseGuidance(body.guidance),
		needs_work: parseNeedsWork(body.needs_work),
		allow_chat_note: body.allow_chat_note === true,
		step_up_turns: parseStepUpTurns(body.step_up_turns),
	};
}

/** The run's turn checkpoint: a whole number of turns of at least 1, absent when the run has none. */
function parseStepUpTurns(value: unknown): number | undefined {
	if (value === undefined || value === null) return undefined;
	if (typeof value !== "number" || !Number.isInteger(value) || value < 1) {
		throw new HttpError(400, `"step_up_turns" must be a whole number of at least 1.`);
	}
	return value;
}

/** Whether the control plane reads the needs_work outcome: true or false, false when absent. */
function parseNeedsWork(value: unknown): boolean {
	if (value === undefined || value === null) return false;
	if (typeof value !== "boolean") throw new HttpError(400, `"needs_work" must be true or false.`);
	return value;
}

// The control plane caps the guidance at 32 KB of files, and its framing adds a few lines.
export const GUIDANCE_MAX_CHARS = 40_000;

/** The repository's guidance, when the run is sent one. */
function parseGuidance(value: unknown): string | undefined {
	if (value === undefined || value === null || value === "") return undefined;
	if (typeof value !== "string") throw new HttpError(400, `"guidance" must be text.`);
	if (value.length > GUIDANCE_MAX_CHARS) throw new HttpError(400, `"guidance" is longer than ${GUIDANCE_MAX_CHARS} characters.`);
	return value;
}

function parseFollowup(body: Record<string, unknown>): FollowupRequest {
	return {
		run_id: text(body, "run_id", ID_PATTERN),
		prompt: text(body, "prompt"),
		grant_key: text(body, "grant_key"),
	};
}

/** GET /events: every event after Last-Event-ID (or ?after=), then each new one as it happens. */
function streamEvents(request: IncomingMessage, response: ServerResponse, url: URL): void {
	const header = request.headers["last-event-id"];
	const after = Number((Array.isArray(header) ? header[0] : header) ?? url.searchParams.get("after") ?? 0) || 0;
	response.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache", connection: "keep-alive" });
	const write = (event: RunEvent) => {
		// The worker's HTTP reader splits on these line breaks, which JSON.stringify leaves literal.
		const data = JSON.stringify(event).replace(/[\u0085\u2028\u2029]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`);
		response.write(`id: ${event.id}\nevent: ${event.type}\ndata: ${data}\n\n`);
	};
	for (const event of harness.events.after(after)) write(event);
	const unsubscribe = harness.events.subscribe(write);
	const keepalive = setInterval(() => response.write(": keepalive\n\n"), 15_000);
	request.on("close", () => {
		unsubscribe();
		clearInterval(keepalive);
	});
}

async function route(request: IncomingMessage, response: ServerResponse): Promise<void> {
	const url = new URL(request.url ?? "/", "http://harness-server");
	const key = `${request.method} ${url.pathname}`;
	if (key === "POST /token") {
		// Taken once, before any run exists: nothing the agent runs is there yet to send one first. A second
		// one is refused, so whoever holds the first keeps the server.
		if (serverToken) return send(response, 409, { error: "This server has its token already." });
		const token = (await readJson(request)).token;
		if (typeof token !== "string" || token.length < MIN_TOKEN_CHARS) {
			return send(response, 400, { error: `Send {"token": "..."}, at least ${MIN_TOKEN_CHARS} characters.` });
		}
		serverToken = token;
		log("the worker set this server's token");
		return send(response, 200, { ok: true });
	}
	if (!authorized(request)) return send(response, 401, { error: "Send Authorization: Bearer <the server's token>." });
	switch (key) {
		case "GET /health": {
			const health = await harness.health();
			return send(response, health.ok ? 200 : 503, health);
		}
		case "POST /run": {
			const { created, run } = harness.start(parseRun(await readJson(request)));
			return send(response, created ? 202 : 200, run);
		}
		case "POST /followup": {
			const { created, run } = harness.followup(parseFollowup(await readJson(request)));
			return send(response, created ? 202 : 200, run);
		}
		case "GET /events":
			return streamEvents(request, response, url);
		case "GET /status": {
			const run = harness.getRun(url.searchParams.get("run_id"));
			if (!run) return send(response, 404, { error: "No run with that id." });
			return send(response, 200, { ...run, last_event_id: harness.events.lastId });
		}
		case "POST /messages": {
			const body = (await readJson(request)) as { text?: unknown; when?: unknown };
			if (typeof body.text !== "string" || !body.text.trim()) throw new HttpError(400, "Send {text, when}.");
			const when = body.when === "after_stop" ? "after_stop" : "next_turn";
			return send(response, 202, await harness.message(body.text, when));
		}
		case "POST /stop":
			return send(response, 202, harness.stopAfterTurn());
		case "POST /cancel": {
			const run = await harness.cancel();
			if (!run) return send(response, 404, { error: "No run to cancel." });
			return send(response, 200, run);
		}
		case "GET /usage": {
			const run = harness.getRun(url.searchParams.get("run_id"));
			if (!run) return send(response, 404, { error: "No run with that id." });
			return send(response, 200, { run_id: run.run_id, status: run.status, ...run.usage });
		}
		case "GET /record": {
			const run = harness.getRun(url.searchParams.get("run_id"));
			const record = harness.getRecord(url.searchParams.get("run_id"));
			if (!run || !record) return send(response, 404, { error: "No run with that id." });
			return send(response, 200, { run_id: run.run_id, status: run.status, ...record });
		}
		default:
			return send(response, 404, { error: `No route ${key}.` });
	}
}

const server = createServer((request, response) => {
	route(request, response).catch((error: unknown) => {
		const status = error instanceof HttpError ? error.status : 500;
		if (status === 500) log(`error: ${error instanceof Error ? (error.stack ?? error.message) : String(error)}`);
		if (!response.headersSent) send(response, status, { error: error instanceof Error ? error.message : String(error) });
		else response.end();
	});
});

server.listen(Number(process.env.PORT ?? 8090), process.env.HOST ?? "127.0.0.1", () => {
	const address = server.address();
	const port = typeof address === "object" && address ? address.port : process.env.PORT;
	log(`listening on http://${process.env.HOST ?? "127.0.0.1"}:${port}, workspace ${harness.workspaceDir}`);
});

let stopping = false;
async function shutdown(signal: string): Promise<void> {
	if (stopping) return;
	stopping = true;
	log(`${signal} received, stopping`);
	await harness.shutdown();
	server.closeAllConnections();
	server.close();
	process.exit(0);
}
process.on("SIGTERM", () => void shutdown("SIGTERM"));
process.on("SIGINT", () => void shutdown("SIGINT"));
