import { MantineProvider } from "@mantine/core";
import { cleanup, render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { dateTimeWithZone } from "../display";
import { theme } from "../theme";
import { askedModel, callModel, callOf, type CallProvenance } from "../toolCalls";
import { ModelCall } from "./ModelCall";

const AT = "2026-12-26T15:04:05Z";
const ID = "0b3f8c1d2e4a4f6b8c9d0e1f2a3b4c5d";
const CALL: CallProvenance = { model_version: "claude-haiku-4-5-20251001", model: "claude-haiku-4-5", provider: "anthropic", at: AT, request_id: ID, fell_back: false };
const WHEN = dateTimeWithZone(AT);

// The texts the call is drawn with, in order.
function drawn(call: CallProvenance | null | undefined, more: { label?: string; pair?: string } = {}): string[] {
  cleanup();
  const { container } = render(<MantineProvider theme={theme}><div data-testid="place"><ModelCall call={call} {...more} /></div></MantineProvider>);
  return [...container.querySelectorAll("[data-testid=model-call] > *")].map((part) => part.textContent ?? "");
}

test("a call shows its exact version alone, when it answered and its request ID with a copy button", () => {
  // The build number is part of the version: nothing calls it another model, and the name asked for is not beside it.
  expect(drawn(CALL)).toEqual(["claude-haiku-4-5-20251001", WHEN, `Request ID ${ID}`]);
  expect(screen.getByRole("button", { name: "Copy the request ID" })).toBeTruthy();
  expect(drawn(CALL, { label: "Reviewer's model" })[0]).toBe("Reviewer's model");
  // The pair its run was sent to adds nothing beside the version: a person never reads the profile.
  expect(drawn(CALL, { pair: "harness:pi-review/claude:claude-haiku-4-5" })).toEqual(["claude-haiku-4-5-20251001", WHEN, `Request ID ${ID}`]);
  // A call that names no model reads the pair's model alone.
  expect(drawn({ ...CALL, model_version: "", model: "" }, { pair: "harness:pi-review/claude:claude-haiku-4-5" })[0]).toBe("claude-haiku-4-5");
});

test.each([
  ["a fallback model answered", { fell_back: true }, ["claude-haiku-4-5-20251001", "A fallback model answered", WHEN, `Request ID ${ID}`]],
  ["no version was reported", { model_version: "" }, ["claude-haiku-4-5", "Version not reported", WHEN, `Request ID ${ID}`]],
  ["the call failed, so no model answered", { model_version: "", model: "" }, [WHEN, `Request ID ${ID}`]],
  ["neither the time nor the request ID is known", { at: "", request_id: "" }, ["claude-haiku-4-5-20251001"]],
])("%s", (_, change, expected) => {
  expect(drawn({ ...CALL, ...change })).toEqual(expected);
});

test("no call draws nothing, its label included", () => {
  for (const none of [null, undefined]) {
    expect(drawn(none, { label: "Reviewer's model", pair: "harness:pi-review/claude:claude-haiku-4-5" })).toEqual([]);
    expect(screen.getByTestId("place").innerHTML).toBe("");
  }
});

test("a model_call event names the version that answered, and one from before versions were kept names what it asked for", () => {
  const event = { engine: "claude", model: "claude-haiku-4-5", served_by: "claude:claude-haiku-4-5", model_version: CALL.model_version, provider: "anthropic", at: AT, request_id: ID, response_id: "msg_1", fell_back: false };
  expect(callOf(event)).toEqual(CALL);
  expect(callModel(event)).toBe("claude-haiku-4-5-20251001");
  expect(callOf({ ...event, served_by: "" })?.model).toBe("claude-haiku-4-5");
  // A call whose connection dropped before the gateway replied has a time and no request ID.
  const dropped = callOf({ latency_ms: 5000, error: "fetch failed", served_by: "", model_version: "", request_id: "", at: AT });
  expect(drawn(dropped)).toEqual([WHEN]);
  const old = { engine: "claude", model: "claude-haiku-4-5" };
  expect(callOf(old)).toBeNull();
  // Its name alone, without the engine that called it, whether the event holds the engine apart or in the name.
  expect(callModel({ ...event, model_version: "" })).toBe("claude-haiku-4-5");
  expect(callModel(old)).toBe("claude-haiku-4-5");
  expect(askedModel({ model: "claude:claude-haiku-4-5" })).toBe("claude-haiku-4-5");
  expect(askedModel({ engine: "ollama", model: "qwen3:30b" })).toBe("qwen3:30b");
});
