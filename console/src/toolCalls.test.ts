// Created by the meta-harness in run t-2b069d4cd0f3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { describe, expect, it } from "vitest";
import { textOf } from "./code/parts";
import { OUTPUT_LINES, bodyParts, callTitle, modelCallText, outputText } from "./toolCalls";

const callBody = (tool: string, args: unknown) => textOf(bodyParts(tool, args));

const heredoc = "python3 - <<'E'\nimport re\nprint(1)\nE";

describe("tool calls", () => {
  it("keeps a command's line breaks and titles it with its first line", () => {
    expect(callBody("bash", { command: heredoc })).toBe(heredoc);
    expect(callTitle("bash", { command: heredoc })).toBe("$ python3 - <<'E' (4 lines)");
    expect(callTitle("bash", { command: "ls" })).toBe("$ ls");
  });

  it("reads the command of a call the harness cut to a preview", () => {
    const cut = { truncated: true, chars: 5000, preview: '{"command":"cd /w && make\\nmore' };
    expect(callTitle("bash", cut)).toBe("$ cd /w && make (2 lines)");
    expect(callBody("bash", cut)).toBe("cd /w && make\nmore");
  });

  it("titles a file tool with its path", () => {
    expect(callTitle("read", { path: "src/a.ts" })).toBe("read src/a.ts");
    expect(callTitle("grep", { pattern: "x", path: "src" })).toBe("grep x in src");
  });

  it("lists each argument of another tool on its own line", () => {
    const body = callBody("edit", { path: "a.ts", oldText: "one\ntwo", edits: [{ a: 1 }], n: 2 });
    expect(body).toBe('path: a.ts\noldText: one\ntwo\nedits:\n  [\n    {\n      "a": 1\n    }\n  ]\nn: 2');
  });

  it("splits a long output and says how much the harness cut", () => {
    const text = Array.from({ length: 9 }, (_, n) => `l${n + 1}`).join("\n");
    const out = outputText({ truncated: true, chars: text.length + 40, preview: text });
    expect(out.first).toHaveLength(OUTPUT_LINES);
    expect(out.rest).toEqual(["l7", "l8", "l9"]);
    expect(out.cut).toBe(40);
    expect(outputText("ok\n")).toEqual({ first: ["ok"], rest: [], cut: 0 });
  });

  it("writes a model call short", () => {
    expect(modelCallText({ model: "m", input_tokens: 74498, output_tokens: 520, usd: 0.02, latency_ms: 3801 })).toBe("74K in · 520 out · $0.02 · 4 s");
    expect(modelCallText({ model: "m", input_tokens: 1, output_tokens: 1, usd: 0.02, latency_ms: 300 })).toContain("<1 s");
    expect(modelCallText({ latency_ms: 40, error: "boom" })).toBe("model call failed after <1 s: boom");
  });
});
