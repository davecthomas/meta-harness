// No page adds a case of what Muxxy may not say (saidRules.ts, docs/technical-design.md, "What Muxxy says"). saidRulesCases.json
// lists the cases there were on the day this test landed, by file, kind and code. A case the list lacks fails, even
// in a change that removes another; a listed case that is gone fails until its line is deleted. Nothing is added:
// draw server text through Said, an error through ErrorAlert or errorText, a name through IssueLink, TaskName or
// PrLink, and say when as a time. Some entries stay for good, each with its reason (PERMANENT).
//
//   SAID_RULES_WRITE=1 npx vitest run src/saidRules.test.ts     rewrites the list, to delete cases that are gone
import { expect, test } from "vitest";
import { cases, key, refused, REFUSED, type Case } from "./saidRules";
import listed from "./saidRulesCases.json";

type Fs = {
  readFileSync: (path: string, encoding: string) => string;
  readdirSync: (path: string, options: { recursive: boolean }) => string[];
  writeFileSync: (path: string, text: string) => void;
};
const node = (globalThis as unknown as { process: { env: Record<string, string | undefined>; getBuiltinModule: (id: string) => Fs } }).process;
const fs = node.getBuiltinModule("node:fs");

// Files whose raw text is the point, kept for good: an admin's own text, and output shown as it ran.
const PERMANENT: Record<string, string> = {
  "features/config/SkillsView.tsx": "an admin's own skill text, shown as they wrote it",
  "features/config/ProfilesView.tsx": "an admin's own profile text, shown as they wrote it",
  "features/config/PlanningView.tsx": "an admin's own planning text, shown as they wrote it",
  "components/Terminal.tsx": "a run's terminal output, shown as it ran",
  "terminal.ts": "a run's output, shown as it ran",
  "features/tasks/Changes.tsx": "a pull request's changes, shown as they are",
  "features/admin/HealthCard.tsx": "a log line shown to a sysadmin as it was logged, with the ids it names",
};

function found(): Case[] {
  return fs
    .readdirSync("src", { recursive: true })
    .filter((path) => /\.tsx?$/.test(path) && !/\.test\.tsx?$/.test(path) && path !== "saidRules.ts" && path !== "test-setup.ts")
    .sort()
    .flatMap((path) => cases(fs.readFileSync(`src/${path}`, "utf8"), path))
    .filter((one) => !(one.file in PERMANENT));
}

function count(keys: string[]): Map<string, number> {
  const counted = new Map<string, number>();
  for (const one of keys) counted.set(one, (counted.get(one) ?? 0) + 1);
  return counted;
}

function less(a: Map<string, number>, b: Map<string, number>): string[] {
  return [...a].flatMap(([one, n]) => Array(Math.max(0, n - (b.get(one) ?? 0))).fill(one));
}

const now = () => count(found().map(key));
const before = () => count(listed as string[]);

test("no page adds a raw field, a name with no link, a promise of a time or an error's message", () => {
  if (node.env.SAID_RULES_WRITE) fs.writeFileSync("src/saidRulesCases.json", JSON.stringify([...found().map(key)].sort(), null, 1) + "\n");
  expect(less(now(), before()), "new cases: draw them through Said, ErrorAlert, a link, or a time").toEqual([]);
});

test("a case that is gone leaves the list", () => {
  expect(less(before(), now()), "fixed: rewrite the list with SAID_RULES_WRITE=1").toEqual([]);
});

test("the refused phrases are the server's", () => {
  const server = fs.readFileSync("../src/meta_harness/said.py", "utf8");
  const block = server.slice(server.indexOf("REFUSED = ("), server.indexOf(")", server.indexOf("REFUSED = (")));
  expect([...block.matchAll(/"([^"]+)"/g)].map((m) => m[1])).toEqual([...REFUSED]);
  expect(refused("Muxxy starts it as soon as there is room.")).toEqual([]);
  expect(refused("It reads it again shortly.")).toEqual(["shortly"]);
});

const kinds = (source: string, file = "features/x/Page.tsx") => cases(source, file).map((one) => one.kind);

test("each kind of case is found, and the same code drawn the right way is not", () => {
  expect(kinds("const a = <Text>{task.status_reason}</Text>;")).toEqual(["raw"]);
  expect(kinds("const a = <Text>{task.status_reason ?? 'none'}</Text>;")).toEqual(["raw"]);
  expect(kinds("const a = <Text>{say(task.status_reason)}</Text>;")).toEqual(["raw"]);
  expect(kinds("const a = <Said served={task.said} raw={task.status_reason} />;")).toEqual([]);
  expect(kinds("const a = <Details>{task.status_reason}</Details>;")).toEqual([]);
  expect(kinds("const a = <Text>{refLabel(issue.ref)}</Text>;")).toEqual(["name"]);
  expect(kinds("const a = <IssueLink issueRef={issue.ref}>{refLabel(issue.ref)}</IssueLink>;")).toEqual([]);
  expect(kinds("const a = <Text>{task.pr_url}</Text>;")).toEqual(["name"]);
  expect(kinds("const a = <PrLink url={task.pr_url} />;")).toEqual([]);
  expect(kinds("const a = 'I will check again within a minute.';")).toEqual(["promise"]);
  expect(kinds("const a = 'It starts as soon as there is room.';")).toEqual([]);
  expect(kinds("const a = <Text>{question.says}</Text>;")).toEqual(["ticket"]);
  expect(kinds("const a = <Text>{finding.change}</Text>;")).toEqual(["ticket"]);
  expect(kinds("const a = <Text><TicketText>{question.says}</TicketText></Text>;")).toEqual([]);
  expect(kinds("const a = <Markdown>{finding.change}</Markdown>;")).toEqual([]);
  expect(kinds("const a = `https://x.atlassian.net/browse/${key}`;")).toEqual(["address"]);
  expect(kinds("const a = `https://github.com/${repo}/issues/${n}`;")).toEqual(["address"]);
  expect(kinds("const a = tracker.issue_url_prefix + key;")).toEqual(["address"]);
  expect(kinds("const a = `https://x.atlassian.net/browse/${key}`;", "features/trackers/refs.ts")).toEqual([]);
  expect(kinds("setError(err instanceof Error ? err.message : String(err));")).toEqual(["message"]);
  expect(kinds("export const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));")).toEqual([]);
});

test("adding one case while removing another still fails", () => {
  const a = count(cases("const a = <Text>{task.reason}</Text>;", "x.tsx").map(key));
  const b = count(cases("const a = <Text>{task.detail}</Text>;", "x.tsx").map(key));
  expect(less(b, a)).toHaveLength(1);
  expect(less(a, b)).toHaveLength(1);
});
