import { afterEach, expect, test, vi } from "vitest";
import { ApiError, ERROR_CODES, call, refusedAs, retries } from "./client";

afterEach(() => vi.unstubAllGlobals());

const reply = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status });

function service(...steps: (number | Error)[]) {
  return serviceWith({}, ...steps);
}

function serviceWith(headers: Record<string, string>, ...steps: (number | Error)[]) {
  const seen: string[] = [];
  vi.stubGlobal("fetch", async (path: string) => {
    const step = steps[Math.min(seen.length, steps.length - 1)];
    seen.push(path);
    if (step instanceof Error) throw step;
    return new Response(JSON.stringify({ detail: `status ${step}`, ok: step === 200 }), { status: step, headers });
  });
  vi.spyOn(console, "warn").mockImplementation(() => undefined);
  return seen;
}

test.each([502, 503, 504, 429, 500])("a read that gets %i is tried again before the page hears of it", async (status) => {
  const seen = service(status, 200);
  expect(await call("/v1/labels")).toMatchObject({ ok: true });
  expect(seen).toHaveLength(2);
});

test("a read skips the browser's cache, so identical reads go out together, and a change is sent as it was", async () => {
  const sent: (RequestInit | undefined)[] = [];
  vi.stubGlobal("fetch", async (_path: string, init?: RequestInit) => {
    sent.push(init);
    return reply(200);
  });
  await call("/v1/goals");
  await call("/v1/tasks/t-1/retry", { method: "POST", body: "{}" });
  expect(sent[0]?.cache).toBe("no-store");
  expect(sent[1]?.cache).toBeUndefined();
  expect(sent[1]?.method).toBe("POST");
});

test("a read is tried again after the network fails, and reports the last answer when it stays down", async () => {
  const recovered = service(new TypeError("Failed to fetch"), 200);
  await call("/v1/goals");
  expect(recovered).toHaveLength(2);

  const down = service(502);
  await expect(call("/v1/goals")).rejects.toMatchObject({ status: 502, detail: "status 502" });
  expect(down).toHaveLength(retries.attempts);
});

test("a change is repeated only when it was turned away unread", async () => {
  const unread = serviceWith({ "X-MH-Not-Sent": "1" }, 503, 200);
  await call("/v1/goals", { method: "POST", body: "{}" });
  expect(unread).toHaveLength(2);

  const unmarked = service(503, 200);
  await expect(call("/v1/goals", { method: "POST", body: "{}" })).rejects.toMatchObject({ status: 503 });
  expect(unmarked).toHaveLength(1);

  const limited = service(429, 200);
  await expect(call("/v1/goals", { method: "POST", body: "{}" })).rejects.toMatchObject({ status: 429 });
  expect(limited).toHaveLength(1);

  const maybeMade = service(502, 200);
  await expect(call("/v1/goals", { method: "POST", body: "{}" })).rejects.toBeInstanceOf(ApiError);
  expect(maybeMade).toHaveLength(1);

  const dropped = service(new TypeError("Failed to fetch"), 200);
  await expect(call("/v1/goals", { method: "POST", body: "{}" })).rejects.toThrow("Failed to fetch");
  expect(dropped).toHaveLength(1);
});

test("a refusal is reported at once, and a host's error page still gives its status", async () => {
  const refused = service(422);
  await expect(call("/v1/goals")).rejects.toMatchObject({ status: 422 });
  expect(refused).toHaveLength(1);

  vi.stubGlobal("fetch", async () => new Response("<html>Bad gateway</html>", { status: 404 }));
  await expect(call("/v1/goals")).rejects.toMatchObject({ status: 404 });
});

test("a refusal that lists what was wrong with each field is said in words, never as JSON", async () => {
  vi.stubGlobal("fetch", async () => reply(422, { detail: [{ loc: ["body", "max_usd"], msg: "Input should be greater than 0", type: "greater_than" }] }));
  const said = await call("/v1/goals", { method: "POST", body: "{}" }).then(() => "", (err: ApiError) => err.message);
  expect(said).toBe("max usd: Input should be greater than 0");
  expect(said).not.toMatch(/[{}[\]]/);
});

test("an error's code lands on ApiError.code, and an answer that names none leaves it empty", async () => {
  vi.stubGlobal("fetch", async () => reply(409, { detail: "The task is running.", kind: "yours", error: "IssueInRun" }));
  await expect(call("/v1/goals/g-1/issues/fix-draft", { method: "POST", body: "{}" })).rejects.toMatchObject({ status: 409, detail: "The task is running.", code: "IssueInRun" });

  vi.stubGlobal("fetch", async () => reply(422, { detail: { reasons: ["No such model."] }, kind: "yours", error: "Refused" }));
  await expect(call("/v1/config/models", { method: "PUT", body: "{}" })).rejects.toMatchObject({ status: 422, reasons: ["No such model."], code: "Refused" });

  vi.stubGlobal("fetch", async () => new Response("<html>Bad gateway</html>", { status: 404 }));
  await expect(call("/v1/goals")).rejects.toMatchObject({ status: 404, code: "" });
});

test("a page tells one refusal from another by its code alone, never by its words", () => {
  expect(ERROR_CODES).toContain("IssueInRun");
  expect(refusedAs(new ApiError(409, "Anything at all.", [], "IssueInRun"), "IssueInRun")).toBe(true);
  expect(refusedAs(new ApiError(409, "its run has the issue's text already", [], "NotNow"), "IssueInRun")).toBe(false);
  expect(refusedAs(new ApiError(409, "its run has the issue's text already"), "IssueInRun")).toBe(false);
  expect(refusedAs(new Error("IssueInRun"), "IssueInRun")).toBe(false);
});
