// Created by the meta-harness in run t-943fcbf9acea:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useEffect, useState } from "react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test } from "vitest";
import { RouteFocus } from "./RouteFocus";
import { MAIN_ID } from "./SkipLink";

afterEach(cleanup);

function Late() {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setReady(true), 20);
    return () => clearTimeout(t);
  }, []);
  return ready ? <h1>Late page</h1> : <p>Loading</p>;
}

function Shell() {
  return (
    <MemoryRouter initialEntries={["/a"]}>
      <RouteFocus />
      <Link to="/b">To b</Link>
      <Link to="/late">To late</Link>
      <main id={MAIN_ID} tabIndex={-1}>
        <Routes>
          <Route path="/a" element={<h1>Page A</h1>} />
          <Route path="/b" element={<h1>Page B</h1>} />
          <Route path="/late" element={<Late />} />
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
  await act(() => new Promise((r) => setTimeout(r, 60)));
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Late page" }));
});
