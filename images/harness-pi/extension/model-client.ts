/**
 * The model client: the only provider pi can see.
 *
 * pi calls `streamSimple` once per model turn. The model client sends the turn
 * to the HTTP Gateway's `POST /v1/conversations/turn`, where ai-api-unified
 * picks and calls the real model, and maps the answer back into pi's events.
 *
 * Contract followed here (pi docs/custom-provider.md, "Implement custom
 * streaming"): one `start`, balanced content events, exactly one `done` or
 * `error`, accurate usage and cost, the onPayload / onResponse /
 * onProviderStreamEvent hooks, and an aborted result on cancel.
 *
 * The run's grant key comes from `currentRun()` on every turn, never from pi's
 * provider config, so a follow-up run in the same session uses its own key.
 * The request names no engine or model: the run grant behind the key decides
 * both, and caps the run's spend.
 */

import {
	type Api,
	type AssistantMessage,
	type AssistantMessageEventStream,
	collapseSystemMessages,
	createAssistantMessageEventStream,
	getCurrentSystemPrompt,
	getCurrentTools,
	type Model,
	type SimpleStreamOptions,
	type StopReason,
	type ToolCall,
	type TranscriptContext,
} from "@earendil-works/pi-ai";
import { toGatewayMessages, type GatewayMessage } from "./gateway-messages.ts";

export const MODEL_CLIENT_PROVIDER = "ai-api-unified";
export const MODEL_CLIENT_MODEL = "run-model";
export const MODEL_CLIENT_API = "ai-api-unified-conversation-turn";

/** The HTTP Gateway's error code when a run has spent its grant's limit (HTTP 402). */
export const SPEND_LIMIT_ERROR = "run_grant_spend_limit";

/** What the HTTP Gateway returns from `/v1/conversations/turn` (ai-api-unified-http 1.19.0). */
export interface GatewayTurnResponse {
	text: string | null;
	tool_calls: { id: string; name: string; input: Record<string, unknown> }[];
	finish_reason: "complete" | "length" | "tool_use" | "refusal";
	usage: {
		input_tokens: number;
		output_tokens: number;
		cached_input_tokens: number | null;
		cache_write_5m_tokens: number | null;
		cache_write_1h_tokens: number | null;
		total_tokens: number;
	};
	usd_cost: string | null;
	cache_hit: boolean;
	conversation_token: string | null;
	engine: string;
	model: string | null;
	served_by_fallback: boolean;
	/** The run's spend against its grant, this turn included. */
	run_grant: { run_id: string; spent_usd: string; spend_limit_usd: string; expires_at: string } | null;
}

/** What the model client needs from the run in progress. */
export interface RunContext {
	/** The run grant's key, the bearer for every HTTP Gateway call. */
	grantKey: string;
	/** `prompt_cache.key`: the harness session id, so every turn of a session shares one cache. */
	cacheKey: string;
	/** The routing tier's thinking level. Absent: the HTTP Gateway's default. */
	thinking?: string;
	/** The run's output limit, sent as `max_response_tokens` on every turn. */
	maxOutputTokens: number;
}

/** One model call, as the model client saw it. */
export interface ModelCallRecord {
	messageCount: number;
	latencyMs: number;
	response?: GatewayTurnResponse;
	error?: string;
	/** The HTTP Gateway's error code on a failed call, e.g. `run_grant_spend_limit`. */
	errorCode?: string;
	aborted?: boolean;
}

export interface ModelClientOptions {
	gatewayUrl: string;
	currentRun: () => RunContext;
	onModelCall?: (call: ModelCallRecord) => void;
	/** Total time to keep retrying a turn the gateway never answered. Default 12 minutes. */
	retryBudgetMs?: number;
	/** First backoff delay. Doubles each attempt. Default 1 second. */
	retryBaseDelayMs?: number;
	/** Longest single backoff delay. Default 30 seconds. */
	retryMaxDelayMs?: number;
	/** Receives one line per retry. Default: console.warn. */
	onRetry?: (message: string) => void;
}

// Longer than a gateway that stops: it waits up to 600 seconds for running calls and refuses new ones meanwhile
// (deploy/vm/units/mh-gateway@.service). An update starts a new one beside it first, so only a gateway that
// stops on its own makes a turn wait. A shorter budget fails a run whose turn began during the wait.
export const RETRY_BUDGET_MS = 12 * 60 * 1000;

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
	return new Promise((resolve) => {
		if (signal?.aborted) return resolve();
		const timer = setTimeout(done, ms);
		function done() {
			clearTimeout(timer);
			signal?.removeEventListener("abort", done);
			resolve();
		}
		signal?.addEventListener("abort", done, { once: true });
	});
}

function describeFetchError(error: unknown): string {
	if (!(error instanceof Error)) return String(error);
	const cause = (error as { cause?: { code?: string; message?: string } }).cause;
	return cause?.code ?? cause?.message ?? error.message;
}

/**
 * Sends the turn, retrying when the gateway never answered it: a refused or
 * reset connection, or a 502 or 503. Every attempt sends the same body. Any
 * other answer, provider errors included, returns at once.
 */
async function fetchTurn(
	clientOptions: ModelClientOptions,
	url: string,
	init: RequestInit,
	signal: AbortSignal | undefined,
): Promise<Response> {
	const budget = clientOptions.retryBudgetMs ?? RETRY_BUDGET_MS;
	const base = clientOptions.retryBaseDelayMs ?? 1000;
	const cap = clientOptions.retryMaxDelayMs ?? 30000;
	const log = clientOptions.onRetry ?? ((message: string) => console.warn(message));
	const started = Date.now();
	for (let attempt = 1; ; attempt++) {
		let reason: string;
		try {
			const response = await fetch(url, init);
			if (response.status !== 502 && response.status !== 503) return response;
			await response.body?.cancel().catch(() => {});
			reason = `HTTP ${response.status}`;
		} catch (error) {
			if (signal?.aborted) throw error;
			reason = describeFetchError(error);
			if (Date.now() - started >= budget) throw error;
		}
		const remaining = budget - (Date.now() - started);
		if (remaining <= 0) throw new Error(`HTTP Gateway unavailable after ${attempt} attempts (${reason})`);
		const ceiling = Math.min(cap, base * 2 ** (attempt - 1));
		const delay = Math.min(remaining, Math.round(ceiling / 2 + Math.random() * (ceiling / 2)));
		log(`model client: retrying turn after ${reason} (attempt ${attempt} failed, waiting ${delay}ms)`);
		await sleep(delay, signal);
		if (signal?.aborted) throw new Error("aborted");
	}
}

/**
 * Stores which engine answered a turn next to its replay token. pi keeps
 * `responseId` on the assistant message, in memory and in the session file,
 * and hands it back on the next turn, where the token replays the turn. The
 * engine is no longer needed, since the HTTP Gateway shapes tool results
 * itself, but stays in the format so session files written before still read.
 */
export function encodeResponseId(engine: string, token: string): string {
	return `${engine}:${token}`;
}

export function decodeResponseId(responseId: string | undefined): { engine: string; token: string } | undefined {
	if (!responseId) return undefined;
	const colon = responseId.indexOf(":");
	if (colon <= 0) return undefined;
	return { engine: responseId.slice(0, colon), token: responseId.slice(colon + 1) };
}

function mapStopReason(finish: GatewayTurnResponse["finish_reason"]): StopReason {
	switch (finish) {
		case "tool_use":
			return "toolUse";
		case "length":
			return "length";
		default:
			return "stop";
	}
}

export function createModelClientStream(clientOptions: ModelClientOptions) {
	return function streamSimple(
		model: Model<Api>,
		context: TranscriptContext,
		options?: SimpleStreamOptions,
	): AssistantMessageEventStream {
		const stream = createAssistantMessageEventStream();
		const transcript = collapseSystemMessages(context);
		const systemPrompt = getCurrentSystemPrompt(transcript.messages);
		const tools = getCurrentTools(transcript.messages);
		const run = clientOptions.currentRun();
		const startedAt = Date.now();

		const output: AssistantMessage = {
			role: "assistant",
			content: [],
			api: model.api,
			provider: model.provider,
			model: model.id,
			usage: {
				input: 0,
				output: 0,
				cacheRead: 0,
				cacheWrite: 0,
				totalTokens: 0,
				cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
			},
			stopReason: "pending",
			timestamp: startedAt,
		};

		const call: ModelCallRecord = {
			messageCount: 0,
			latencyMs: 0,
		};

		(async () => {
			try {
				const messages: GatewayMessage[] = toGatewayMessages(transcript.messages);
				call.messageCount = messages.length;
				let body: unknown = {
					system_prompt: systemPrompt,
					messages,
					tools: tools.map((tool) => ({
						name: tool.name,
						description: tool.description,
						// pi tool parameters are JSON Schema; JSON encoding drops TypeBox's symbol keys.
						input_schema: JSON.parse(JSON.stringify(tool.parameters)),
					})),
					max_response_tokens: run.maxOutputTokens,
					prompt_cache: { retention: "extended", key: run.cacheKey },
					...(run.thinking ? { thinking: run.thinking } : {}),
					// pi's own retry is off; the gateway's fallback chain handles provider failures.
					fallback: true,
				};
				const replaced = await options?.onPayload?.(body, model);
				if (replaced !== undefined) body = replaced;

				const response = await fetchTurn(
					clientOptions,
					`${clientOptions.gatewayUrl}/v1/conversations/turn`,
					{
						method: "POST",
						headers: { "content-type": "application/json", authorization: `Bearer ${run.grantKey}` },
						body: JSON.stringify(body),
						signal: options?.signal,
					},
					options?.signal,
				);
				await options?.onResponse?.(
					{ status: response.status, headers: Object.fromEntries(response.headers.entries()) },
					model,
				);
				const json = (await response.json()) as unknown;
				call.latencyMs = Date.now() - startedAt;
				if (!response.ok) {
					const failure = json as { detail?: unknown; error?: unknown };
					if (typeof failure.error === "string") call.errorCode = failure.error;
					const detail = failure.detail ?? failure.error;
					throw new Error(`HTTP Gateway answered ${response.status}: ${JSON.stringify(detail ?? json)}`);
				}
				// The gateway answers each turn with one JSON body, so this is the turn's only provider event.
				await options?.onProviderStreamEvent?.(json, model);
				const result = json as GatewayTurnResponse;
				call.response = result;

				stream.push({ type: "start", partial: output });

				if (result.text) {
					output.content.push({ type: "text", text: "" });
					const index = output.content.length - 1;
					stream.push({ type: "text_start", contentIndex: index, partial: output });
					(output.content[index] as { text: string }).text = result.text;
					stream.push({ type: "text_delta", contentIndex: index, delta: result.text, partial: output });
					stream.push({ type: "text_end", contentIndex: index, content: result.text, partial: output });
				}

				// A reply cut off at the output limit may end mid tool call: none of its calls is applied.
				const appliedCalls = result.finish_reason === "length" ? [] : result.tool_calls;
				for (const toolCallResult of appliedCalls) {
					const toolCall: ToolCall = { type: "toolCall", id: toolCallResult.id, name: toolCallResult.name, arguments: {} };
					output.content.push(toolCall);
					const index = output.content.length - 1;
					stream.push({ type: "toolcall_start", contentIndex: index, partial: output });
					const argumentsText = JSON.stringify(toolCallResult.input ?? {});
					toolCall.arguments = (toolCallResult.input ?? {}) as ToolCall["arguments"];
					stream.push({ type: "toolcall_delta", contentIndex: index, delta: argumentsText, partial: output });
					stream.push({ type: "toolcall_end", contentIndex: index, toolCall, partial: output });
				}

				const usage = result.usage;
				const cacheRead = usage.cached_input_tokens ?? 0;
				const cacheWrite5m = usage.cache_write_5m_tokens ?? 0;
				const cacheWrite1h = usage.cache_write_1h_tokens ?? 0;
				output.usage.input = usage.input_tokens;
				output.usage.output = usage.output_tokens;
				output.usage.cacheRead = cacheRead;
				output.usage.cacheWrite = cacheWrite5m + cacheWrite1h;
				if (cacheWrite1h > 0) output.usage.cacheWrite1h = cacheWrite1h;
				output.usage.totalTokens = usage.total_tokens;
				// The model entry carries zero prices: the gateway prices the turn at the model that answered.
				const usd = result.usd_cost === null ? 0 : Number(result.usd_cost);
				output.usage.cost = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: usd, totalFromProvider: true };
				output.responseModel = result.model ?? undefined;
				if (result.conversation_token) {
					output.responseId = encodeResponseId(result.engine, result.conversation_token);
				}
				output.stopReason = mapStopReason(result.finish_reason);
				if (output.stopReason === "toolUse" && appliedCalls.length === 0) output.stopReason = "stop";

				clientOptions.onModelCall?.(call);
				stream.push({ type: "done", reason: output.stopReason as "stop" | "length" | "toolUse", message: output });
				stream.end();
			} catch (error) {
				call.latencyMs = Date.now() - startedAt;
				output.stopReason = options?.signal?.aborted ? "aborted" : "error";
				output.errorMessage = error instanceof Error ? error.message : String(error);
				call.error = output.errorMessage;
				call.aborted = output.stopReason === "aborted";
				clientOptions.onModelCall?.(call);
				stream.push({ type: "error", reason: output.stopReason, error: output });
				stream.end();
			}
		})();

		return stream;
	};
}
