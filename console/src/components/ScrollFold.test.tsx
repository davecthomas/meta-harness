/// <reference types="vite/client" />
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test } from "vitest";
import { theme } from "../theme";
import { ScrollFold } from "./ui";

// vitest empties a stylesheet imported as text, so the file is read from disk.
const nodeProcess = (globalThis as unknown as { process: { getBuiltinModule: (id: string) => { readFileSync: (path: string, enc: string) => string } } }).process;
const css = nodeProcess.getBuiltinModule("node:fs").readFileSync("src/styles.css", "utf8");

afterEach(cleanup);

test("a long list sits in its own scrolling box, and folds away and back", () => {
  render(<MantineProvider theme={theme}><ScrollFold what="the 12 tasks" count={12}><p>Task one</p></ScrollFold></MantineProvider>);
  const box = screen.getByRole("region", { name: "the 12 tasks" });
  // The box scrolls by itself (styles.css, .mh-scroll), and the keyboard can reach it to scroll.
  expect(box.className).toBe("mh-scroll");
  expect(box.getAttribute("tabindex")).toBe("0");
  const fold = screen.getByRole("button", { name: "Hide the 12 tasks" });
  expect(fold.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(fold);
  expect(screen.getByRole("button", { name: "Show the 12 tasks" }).getAttribute("aria-expanded")).toBe("false");
});

test("a short list shows as it is, with no box and nothing to fold", () => {
  render(<MantineProvider theme={theme}><ScrollFold what="the 2 tasks" count={2}><p>Task one</p></ScrollFold></MantineProvider>);
  expect(screen.getByText("Task one")).toBeTruthy();
  expect(screen.queryByRole("region")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

test("the scroll box has no pixel cap on its height, so zooming out shows more", () => {
  const rule = /\.mh-scroll \{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(rule).toMatch(/max-height: 62vh/);
  expect(rule).not.toMatch(/max-height:[^;]*px/);
});

test("a second link shows beside Hide, and goes while the list is folded", () => {
  render(<MantineProvider theme={theme}><ScrollFold what="the 12 tasks" count={12} also={<button type="button">Extra</button>}><p>Task one</p></ScrollFold></MantineProvider>);
  expect(screen.getByRole("button", { name: "Extra" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Hide the 12 tasks" }));
  expect(screen.queryByRole("button", { name: "Extra" })).toBeNull();
  expect(screen.getByRole("button", { name: "Show the 12 tasks" })).toBeTruthy();
});

test("with no second link, the fold shows only its own", () => {
  render(<MantineProvider theme={theme}><ScrollFold what="the 12 tasks" count={12}><p>Task one</p></ScrollFold></MantineProvider>);
  expect(screen.getAllByRole("button")).toHaveLength(1);
});
