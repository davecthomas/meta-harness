// Created by the meta-harness in run t-943fcbf9acea:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect, useState } from "react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test } from "vitest";
import { fakeTime, pass } from "../testClock";
import { H1_WAIT_MS, RouteFocus } from "./RouteFocus";
import { MAIN_ID } from "./SkipLink";

afterEach(cleanup);

// A page whose h1 shows only after its data loads, `after` ms after it opens.
function Late({ after }: { after: number }) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setReady(true), after);
    return () => clearTimeout(t);
  }, [after]);
  return ready ? <h1>Late page</h1> : <p>Loading</p>;
}

function Shell() {
  return (
    <MemoryRouter initialEntries={["/a"]}>
      <RouteFocus />
      <Link to="/b">To b</Link>
      <Link to="/late">To late</Link>
      <Link to="/later">To later</Link>
      <input aria-label="Search" />
      <main id={MAIN_ID} tabIndex={-1}>
        <Routes>
          <Route path="/a" element={<h1>Page A</h1>} />
          <Route path="/b" element={<h1>Page B</h1>} />
          <Route path="/late" element={<Late after={20} />} />
          <Route path="/later" element={<Late after={H1_WAIT_MS + 500} />} />
        </Routes>
      </main>
    </MemoryRouter>
  );
}

test("first render leaves focus alone", () => {
  render(<Shell />);
  expect(document.activeElement).toBe(document.body);
});

test("a router link moves focus to the new h1", () => {
  render(<Shell />);
  fireEvent.click(screen.getByText("To b"));
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Page B" }));
});

test("an h1 that appears after loading gets focus once it appears", async () => {
  render(<Shell />);
  fireEvent.click(screen.getByText("To late"));
  expect(document.activeElement).not.toBe(document.querySelector("h1"));
  const late = await screen.findByRole("heading", { level: 1, name: "Late page" });
  await waitFor(() => expect(document.activeElement).toBe(late));
});

// A keyboard user presses Enter on a link in the menu, so the link keeps focus while the page loads. That is not
// moving on: the late h1 still takes focus.
test("a late h1 takes focus from the link that opened the page", async () => {
  render(<Shell />);
  const link = screen.getByText("To late");
  link.focus();
  fireEvent.click(link);
  const late = await screen.findByRole("heading", { level: 1, name: "Late page" });
  await waitFor(() => expect(document.activeElement).toBe(late));
});

test("a late h1 leaves focus on a field the person moved to", async () => {
  fakeTime();
  render(<Shell />);
  fireEvent.click(screen.getByText("To late"));
  const search = screen.getByLabelText("Search");
  act(() => search.focus());
  await pass(100);
  expect(screen.getByRole("heading", { level: 1, name: "Late page" })).toBeTruthy();
  expect(document.activeElement).toBe(search);
});

test("focus moved to the main element still lets a late h1 take it", async () => {
  fakeTime();
  render(<Shell />);
  fireEvent.click(screen.getByText("To late"));
  const main = document.getElementById(MAIN_ID) as HTMLElement;
  act(() => main.focus());
  await pass(100);
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Late page" }));
});

test("an h1 that appears after the wait leaves focus where it is", async () => {
  fakeTime();
  render(<Shell />);
  fireEvent.click(screen.getByText("To later"));
  await pass(H1_WAIT_MS + 1000);
  expect(screen.getByRole("heading", { level: 1, name: "Late page" })).toBeTruthy();
  expect(document.activeElement).toBe(document.body);
});

test("an h1 that appears within the wait, with focus on the page, takes focus", async () => {
  fakeTime();
  render(<Shell />);
  fireEvent.click(screen.getByText("To late"));
  await pass(100);
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Late page" }));
});
