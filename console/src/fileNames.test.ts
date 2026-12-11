// No two paths in src differ only by letter case, once the extension an import leaves out is dropped. A Mac's file
// system ignores case, so "./StartAfter" there can load startAfter.ts: the build and tests fail on a Mac and pass in
// CI, which runs on Linux.
import { expect, test } from "vitest";

type Fs = { readdirSync: (path: string, options: { recursive: boolean }) => string[] };
const node = (globalThis as unknown as { process: { getBuiltinModule: (id: string) => Fs } }).process;
const fs = node.getBuiltinModule("node:fs");

// The extensions an import may leave out (Vite's resolve.extensions). An import of any other file names its
// extension, so Splash.tsx and splash.css never load in each other's place.
const LEFT_OUT = /\.(mjs|js|mts|ts|jsx|tsx|json)$/;

// The paths in src that an import of the same words, in any case, could load.
function clashes(paths: string[]): string[][] {
  const byImport = new Map<string, Set<string>>();
  for (const path of paths) {
    const stem = path.replace(/\\/g, "/").replace(LEFT_OUT, "");
    const key = stem.toLowerCase();
    byImport.set(key, (byImport.get(key) ?? new Set()).add(stem));
  }
  return [...byImport.values()].filter((stems) => stems.size > 1).map((stems) => [...stems].sort());
}

test("no two paths in src differ only by letter case", () => {
  expect(clashes(fs.readdirSync("src", { recursive: true }))).toEqual([]);
});

test("a case clash is found, with or without the extension", () => {
  expect(clashes(["features/goals/StartAfter.tsx", "features/goals/startAfter.ts", "features/goals/api.ts"])).toEqual([["features/goals/StartAfter", "features/goals/startAfter"]]);
  expect(clashes(["features/goals/api.ts", "features/goals/api.test.ts", "features/tasks/api.ts"])).toEqual([]);
  expect(clashes(["brand/Splash.tsx", "brand/splash.css"])).toEqual([]);
  expect(clashes(["brand/Splash.css", "brand/splash.css"])).toEqual([["brand/Splash.css", "brand/splash.css"]]);
});
