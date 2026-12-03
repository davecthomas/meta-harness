// Created by the meta-harness in run t-8c1bedbabe4f:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider, SegmentedControl, Tabs } from "@mantine/core";
import { useState } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { theme } from "../theme";
import { SideScroll } from "./SideScroll";

// jsdom lays nothing out, so the box is given a phone's 360 px and each item a place 100 px wide in a row.
// The box's sideways scroll moves the items' places, as a browser's does.
let wide = 360;
beforeEach(() => {
  wide = 360;
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("mh-side-scroll") ? wide : 0;
  });
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("mh-side-scroll") ? 600 : 0;
  });
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    const box = this.closest<HTMLElement>(".mh-side-scroll");
    if (this === box) return new DOMRect(0, 0, wide, 40);
    const items = Array.from(box?.querySelectorAll<HTMLElement>('[role="tab"], .mantine-SegmentedControl-control') ?? []);
    const at = items.indexOf(this) * 100 - (box?.scrollLeft ?? 0);
    return new DOMRect(at, 0, 100, 40);
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SIX = ["One", "Two", "Three", "Four", "Five", "Six"];

function TabBar({ start }: { start: string }) {
  const [tab, setTab] = useState(start);
  return (
    <Tabs value={tab} onChange={(v) => v && setTab(v)}>
      <SideScroll chosen={tab}>
        <Tabs.List>{SIX.map((t) => <Tabs.Tab key={t} value={t}>{t}</Tabs.Tab>)}</Tabs.List>
      </SideScroll>
    </Tabs>
  );
}

function box(): HTMLElement {
  return document.querySelector<HTMLElement>(".mh-side-scroll")!;
}

test("a bar wider than the screen fades at the end that has more, and at both once scrolled", () => {
  render(<MantineProvider theme={theme}><TabBar start="One" /></MantineProvider>);
  expect(box().scrollLeft).toBe(0);
  expect(box().hasAttribute("data-more-start")).toBe(false);
  expect(box().hasAttribute("data-more-end")).toBe(true);
  box().scrollLeft = 120;
  fireEvent.scroll(box());
  expect(box().hasAttribute("data-more-start")).toBe(true);
  expect(box().hasAttribute("data-more-end")).toBe(true);
  box().scrollLeft = 240;
  fireEvent.scroll(box());
  expect(box().hasAttribute("data-more-start")).toBe(true);
  expect(box().hasAttribute("data-more-end")).toBe(false);
});

test("the chosen tab is scrolled into view when the bar opens and when another is chosen", () => {
  render(<MantineProvider theme={theme}><TabBar start="Six" /></MantineProvider>);
  // Six sits at 500 to 600: the box scrolls as far as it goes, 240 px, which puts Six at its right edge.
  expect(box().scrollLeft).toBe(240);
  expect(box().hasAttribute("data-more-start")).toBe(true);
  fireEvent.click(screen.getByRole("tab", { name: "One" }));
  // One is the first: the box goes back to its start, and no further.
  expect(box().scrollLeft).toBe(0);
  expect(box().hasAttribute("data-more-start")).toBe(false);
});

test("the chosen segment of a button group is scrolled into view", () => {
  render(
    <MantineProvider theme={theme}>
      <SideScroll chosen="f">
        <SegmentedControl value="f" onChange={() => {}} data={["a", "b", "c", "d", "e", "f"]} />
      </SideScroll>
    </MantineProvider>,
  );
  expect(box().scrollLeft).toBe(240);
});

test("a bar that fits shows no fade and does not scroll", () => {
  wide = 800;
  render(<MantineProvider theme={theme}><TabBar start="Six" /></MantineProvider>);
  expect(box().scrollLeft).toBe(0);
  expect(box().hasAttribute("data-more-start")).toBe(false);
  expect(box().hasAttribute("data-more-end")).toBe(false);
});
