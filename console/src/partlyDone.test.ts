// A handler throws the error of a failed send as it came. useAction (action.ts) words the failure from it: a refusal
// says that nothing changed. A handler that rewrote the error's words to say that an earlier send went through still
// got "Nothing changed." after them. Once some sends went through, it throws PartlyDone(err, next) in their place.
import { expect, test } from "vitest";

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

const escaped = (name: string) => name.replace(/\$/g, "\\$");

// What in a file rewrites an error's words to throw it on: the names it sets `detail` on and also throws, and each
// ApiError it builds from a caught error's status (a name the file catches, or one that says it holds an error).
function rewrites(text: string): string[] {
  const set = [
    ...[...text.matchAll(/\b([A-Za-z_$][\w$]*)\.detail\s*\+?=(?!=)/g)].map((m) => m[1]),
    ...[...text.matchAll(/\bObject\.assign\(\s*([A-Za-z_$][\w$]*)\s*,\s*\{[^}]*\bdetail\b/g)].map((m) => m[1]),
  ];
  const thrown = [...new Set(set)].filter((name) => new RegExp(`\\bthrow\\s+${escaped(name)}\\b`).test(text));
  const caught = new Set([...text.matchAll(/\bcatch\s*\(\s*([A-Za-z_$][\w$]*)/g)].map((m) => m[1]));
  const rebuilt = [...text.matchAll(/\bnew ApiError\(\s*([A-Za-z_$][\w$.]*)\.status\b/g)]
    .filter((m) => caught.has(m[1]) || /err/i.test(m[1]))
    .map((m) => `new ApiError(${m[1]}.status`);
  return [...thrown, ...rebuilt];
}

test("no console file rewrites a caught error's words to throw it on", () => {
  const found = Object.entries(sources)
    .filter(([path]) => !/\.test\./.test(path))
    .flatMap(([path, text]) => rewrites(text).map((what) => `${path.replace("/src/", "")}: ${what}`));
  expect(found, "throw the error as it came, or PartlyDone(err, next) once some sends went through (action.ts)").toEqual([]);
});

test("a rewrite is found by the name it is thrown under, and a step's detail is not", () => {
  expect(rewrites("} catch (err) {\n  if (err instanceof ApiError) err.detail = `Muxxy did part of it: ${err.detail}`;\n  throw err;\n}")).toEqual(["err"]);
  expect(rewrites("const carrier = failed[0].err;\ncarrier.detail += ' and more';\nthrow carrier;")).toEqual(["carrier"]);
  expect(rewrites("Object.assign(err, { detail: 'other words' });\nthrow err;")).toEqual(["err"]);
  expect(rewrites("throw new ApiError(err.status, `other words: ${err.detail}`);")).toEqual(["new ApiError(err.status"]);
  expect(rewrites("step.detail = plain;\nreturn steps;")).toEqual([]);
  expect(rewrites("if (err.detail === 'x') throw err;")).toEqual([]);
  expect(rewrites("throw done ? new PartlyDone(err, next) : err;")).toEqual([]);
  expect(rewrites("} catch (e) {\n  throw new ApiError(e.status, 'other words');\n}")).toEqual(["new ApiError(e.status"]);
  expect(rewrites("const error = new ApiError(response.status, detail);\nthrow error;")).toEqual([]);
});
