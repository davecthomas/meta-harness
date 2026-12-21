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

test("a longer read in flight does not ask for more pages", async () => {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  const limits: number[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    const limit = Number(new URL(url, "http://x").searchParams.get("limit"));
    limits.push(limit);
    if (limit > 10) await held;
    const items = Array.from({ length: limit }, (_, i) => `row ${i}`);
    return new Response(JSON.stringify({ items, total: 500 }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  class Watcher {
    constructor(private cb: (entries: { isIntersecting: boolean }[]) => void) {}
    observe(): void { this.cb([{ isIntersecting: true }]); }
    disconnect(): void {}
  }
  vi.stubGlobal("IntersectionObserver", Watcher);
  function Scroller() {
    const { items, sentinel } = useReadPages<string>(described("a"), 10, "a", 1000);
    return <div><ul>{items.map((i) => <li key={i}>{i}</li>)}</ul><div ref={sentinel} /></div>;
  }
  render(<Scroller />);
  await waitFor(() => expect(limits).toContain(20));
  await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
  expect(Math.max(...limits)).toBe(20);
  release();
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
});
