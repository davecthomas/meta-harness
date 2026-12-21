// Created by Muxxy in run t-fcfb73d6148b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { useReadPages } from "./readPages";
import { read, type Read } from "./client";
import type { Page } from "./api";

afterEach(() => vi.unstubAllGlobals());

const described = (filter: string) => (offset: number, limit: number): Read<Page<string>> =>
  read(`/v1/things?filter=${filter}&offset=${offset}&limit=${limit}`, { on: ["goal"] });

function List({ filter }: { filter: string }) {
  const { items } = useReadPages<string>(described(filter), 10, filter, 100);
  return <ul>{items.map((i) => <li key={i}>{i}</li>)}</ul>;
}

test("a new filter keeps the last rows until its read answers", async () => {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  vi.stubGlobal("fetch", async (url: string) => {
    const b = url.includes("filter=b");
    if (b) await held;
    const items = [b ? "new row" : "old row"];
    return new Response(JSON.stringify({ items, total: 1 }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const view = render(<List filter="a" />);
  expect(await screen.findByText("old row")).toBeTruthy();
  view.rerender(<List filter="b" />);
  await act(async () => { await Promise.resolve(); });
  expect(screen.getByText("old row")).toBeTruthy();
  release();
  await waitFor(() => expect(screen.getByText("new row")).toBeTruthy());
  expect(screen.queryByText("old row")).toBeNull();
});
