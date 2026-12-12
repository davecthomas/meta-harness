import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { changed } from "../../data";
import { useOpenIssues } from "./issueFinder";

// The issue picker's reads go through the store (data.ts): parts that show the same repos' open issues share one
// read, and a change heard from the stream reaches them.

const ISSUE = { ref: "github:o/a#1", number: 1, title: "Crash on save", labels: [], updated_at: "2026-11-09T10:00:00Z", held_by: null, status: "", repo: "o/a" };
let asked: string[] = [];
let held: string | null = null;

beforeEach(() => {
  asked = [];
  held = null;
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(String(url));
    const body = { issues: [{ ...ISSUE, held_by: held }], age_seconds: 0, error: "" };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
});
afterEach(() => vi.unstubAllGlobals());

function Shows({ name }: { name: string }) {
  const { list } = useOpenIssues(true, ["o/a"]);
  return <p data-testid={name}>{list ? list.issues.map((i) => `${i.ref} ${i.held_by ?? "free"}`).join(", ") : "none"}</p>;
}
const lists = () => asked.filter((url) => url.startsWith("/v1/trackers/issues/list"));

test("two parts that show the open issues for the same repos make one request", async () => {
  render(
    <>
      <Shows name="a" />
      <Shows name="b" />
    </>,
  );
  await waitFor(() => expect(screen.getByTestId("a").textContent).toBe("github:o/a#1 free"));
  expect(screen.getByTestId("b").textContent).toBe("github:o/a#1 free");
  expect(lists()).toEqual(["/v1/trackers/issues/list?repos=o%2Fa"]);
});

test("an issue that joins a goal reaches every part showing the open issues", async () => {
  render(
    <>
      <Shows name="a" />
      <Shows name="b" />
    </>,
  );
  await waitFor(() => expect(screen.getByTestId("a").textContent).toBe("github:o/a#1 free"));
  held = "g-1";
  await act(() => changed({ kinds: ["issue"], goal: "g-1" }));
  expect(screen.getByTestId("a").textContent).toBe("github:o/a#1 g-1");
  expect(screen.getByTestId("b").textContent).toBe("github:o/a#1 g-1");
  expect(lists()).toHaveLength(2);
});
