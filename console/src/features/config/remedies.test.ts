// The task policy page has a row for every remedy the service lets the task policy set (REMEDY_TRIES in
// config/kinds.py), in its order, with its default and its most tries. A remedy the service gains with no row here
// could be changed only by editing the document by hand: this test fails until it has one.
import { expect, test } from "vitest";
import { DEFAULT_TRIES, MOST_TRIES, REMEDIES, remedySays, remedyTries } from "./remedies";

const node = (globalThis as unknown as { process: { getBuiltinModule: (id: string) => { readFileSync: (path: string, encoding: string) => string } } }).process;
const kinds = node.getBuiltinModule("node:fs").readFileSync("../src/meta_harness/config/kinds.py", "utf8");

// A dict constant's entries in kinds.py, as written there: each key with its value's text.
function entries(name: string): [string, string][] {
  const block = kinds.match(new RegExp(`^${name} = \\{([\\s\\S]*?)\\}$`, "m"));
  expect(block, `kinds.py has no ${name}`).toBeTruthy();
  return [...block![1].matchAll(/^\s*"(\w+)": ([^,\n]+)/gm)].map((m) => [m[1], m[2].trim()]);
}

test("every remedy the task policy sets has a row, in the service's order", () => {
  expect(REMEDIES.map((r) => r.name)).toEqual(entries("REMEDY_TRIES").map(([name]) => name));
});

test("a remedy's default and most tries are the service's", () => {
  for (const [name, tries] of entries("REMEDY_TRIES")) expect(Number(tries), name).toBe(DEFAULT_TRIES);
  expect(kinds).toMatch(new RegExp(`^MOST_TRIES = ${MOST_TRIES}$`, "m"));
});

test("a remedy the service runs once whatever the number is a switch", () => {
  const onOrOff = entries("ON_OR_OFF").map(([name]) => name);
  expect(onOrOff.length).toBeGreaterThan(0);
  for (const name of onOrOff) expect(REMEDIES.find((r) => r.name === name)?.onOrOff, name).toBe(true);
});

test("a remedy reads its own whole number, else the default, and says off at 0", () => {
  const retry = REMEDIES[0];
  expect(remedyTries({}, "retry")).toBe(DEFAULT_TRIES);
  expect(remedyTries({ remedies: { retry: 0 } }, "retry")).toBe(0);
  expect(remedyTries({ remedies: { retry: true } }, "retry")).toBe(DEFAULT_TRIES);
  expect(remedyTries({ remedies: { retry: "2" } }, "retry")).toBe(DEFAULT_TRIES);
  expect(remedySays(retry, 0)).toBe(retry.off);
  expect(remedySays(retry, 1)).toBe(retry.on(1));
});
