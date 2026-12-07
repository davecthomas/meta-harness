// Created by the meta-harness in run t-d3c90257b8b2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { ESLint } from "eslint";
import { expect, test } from "vitest";

test("the console source has no unlabeled icon buttons, textless images or clickable non-controls", async () => {
  const eslint = new ESLint();
  const results = await eslint.lintFiles(["src"]);
  const findings = results.flatMap((r) =>
    r.messages.map((m) => `${r.filePath}:${m.line}:${m.column} ${m.ruleId ?? ""} ${m.message}`),
  );
  expect(findings).toEqual([]);
}, 120_000);
