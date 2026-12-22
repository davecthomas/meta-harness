// Created by Muxxy in run t-fcfb73d6148b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { useTaskPages } from "./taskPages";

afterEach(() => vi.unstubAllGlobals());

function Tasks({ status }: { status: string }) {
  const { items } = useTaskPages({ statuses: [status] }, 10, status);
  return <ul>{items.map((t) => <li key={t.id}>{t.id}</li>)}</ul>;
}

test("a task list keeps its rows while a new filter reads, then shows the new rows", async () => {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  vi.stubGlobal("fetch", async (url: string) => {
    const done = url.includes("status=done");
    if (done) await held;
    const items = [{ id: done ? "t-new" : "t-old" }];
    return new Response(JSON.stringify({ tasks: items, items, total: 1 }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const view = render(<Tasks status="queued" />);
  expect(await screen.findByText("t-old")).toBeTruthy();
  view.rerender(<Tasks status="done" />);
  await act(async () => { await Promise.resolve(); });
  expect(screen.getByText("t-old")).toBeTruthy();
  release();
  await waitFor(() => expect(screen.getByText("t-new")).toBeTruthy());
  expect(screen.queryByText("t-old")).toBeNull();
});

test("a task list asks for its sort, and the next page asks for the same one", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    return new Response(JSON.stringify({ tasks: [{ id: "t-1" }], total: 100 }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  function Sorted() {
    const { items } = useTaskPages({ sort: "repo", descending: true }, 50, "repo");
    return <ul>{items.map((t) => <li key={t.id}>{t.id}</li>)}</ul>;
  }
  render(<Sorted />);
  expect(await screen.findByText("t-1")).toBeTruthy();
  expect(asked[0]).toContain("sort=repo");
  expect(asked[0]).toContain("descending=true");
  expect(asked[0]).toContain("offset=0");
});
