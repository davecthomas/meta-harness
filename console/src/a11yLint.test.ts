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

// What the lint says of one element, drawn in a file under src so the console's config applies.
async function rulesFor(element: string): Promise<string[]> {
  const [result] = await new ESLint().lintText(`export const A = () => (${element});`, { filePath: "src/probe.tsx" });
  return [...new Set(result.messages.map((m) => m.ruleId ?? ""))].sort();
}

test("the lint sees a Mantine row, card or box that takes a click as the element it draws", async () => {
  // A clickable row with no focus or keys: no keyboard can open it.
  expect(await rulesFor('<Table.Tr onClick={f} style={{ cursor: "pointer" }}><td>Run failed.</td></Table.Tr>')).toEqual(["no-restricted-syntax"]);
  expect(await rulesFor("<tr onClick={f}><td>Run failed.</td></tr>")).toEqual(["no-restricted-syntax"]);
  expect(await rulesFor("<Table.Tr tabIndex={0} onClick={f}><td>Run failed.</td></Table.Tr>")).toEqual(["no-restricted-syntax"]);
  expect(await rulesFor('<Table.Tr role="button" tabIndex={0} onClick={f} onKeyDown={g}><td>Run failed.</td></Table.Tr>')).toEqual([]);
  // A layout box that takes a click is a div with a click.
  for (const box of ["Box", "Card", "Paper", "Group", "Stack"]) {
    expect(await rulesFor(`<${box} onClick={f}>Open</${box}>`)).toEqual(["jsx-a11y/click-events-have-key-events", "jsx-a11y/no-static-element-interactions"]);
  }
  // A literal `component` names the element: a card drawn as a button is a button.
  expect(await rulesFor('<Card component="button" type="button" onClick={f}>Open</Card>')).toEqual([]);
  // A box that only stops a click from spreading says so.
  expect(await rulesFor('<Group role="presentation" onClick={stop}>Retry</Group>')).toEqual([]);
  // A box given a button's role takes focus, so Enter and Space can reach it (components/press.ts).
  expect(await rulesFor('<Box role="button" onClick={f} onKeyDown={g}>Open</Box>')).toEqual(["jsx-a11y/interactive-supports-focus"]);
  expect(await rulesFor('<Box role="button" tabIndex={0} onClick={f} onKeyDown={g}>Open</Box>')).toEqual([]);
});
