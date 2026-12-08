// Created by the meta-harness in run t-e4f514cdb9db:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { saysOnce } from "../saysOnce";
import { Said, SaidDetails } from "./Said";

const show = (node: React.ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{node}</MemoryRouter></MantineProvider>);

const served = (refs: object[]) => ({
  text: "Pull request #12 merged.",
  raw: "",
  kind: "merged",
  wordings: { "casual.low": "Pull request #12 merged. Its checks passed." },
  refs,
}) as never;

test("Said draws a pull request ref as a link", () => {
  const { container } = show(<Said served={served([{ type: "pull_request", label: "#12", address: "https://github.com/o/r/pull/12" }])} />);
  expect(screen.getByRole("link", { name: "#12" }).getAttribute("href")).toBe("https://github.com/o/r/pull/12");
  expect(container.textContent).toContain("Pull request #12 merged. Its checks passed.");
});

test("Said draws a goal ref as a link, and a ref the sentence lacks as nothing", () => {
  show(<Said served={{ wordings: { "casual.low": "The goal Dim text ended." }, refs: [
    { type: "goal", label: "Dim text", address: "/goals/g-1" },
    { type: "issue", label: "github:o/r#9", address: "github:o/r#9" },
  ] } as never} />);
  expect(screen.getByRole("link", { name: "Dim text" }).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.getAllByRole("link")).toHaveLength(1);
});

test("a short name is a link only where it stands as a word of its own", () => {
  show(<div data-testid="line"><Said served={{ wordings: { "casual.low": "Hinting is off, so the goal Hint waits." }, refs: [
    { type: "goal", label: "Hint", address: "/goals/g-2" },
  ] } as never} /></div>);
  const line = screen.getByTestId("line");
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(line.textContent).toBe("Hinting is off, so the goal Hint waits.");
  expect(line.innerHTML.indexOf("Hinting")).toBeLessThan(line.innerHTML.indexOf("<a"));
});

const full = (extra: object) => ({
  raw: "", wordings: { "casual.low": "Muxxy waits for its checks." },
  details: { text: "", wordings: { "casual.low": "Pull request #1213 is open. Muxxy waits for its checks." },
    refs: [{ type: "pull_request", label: "#1213", address: "https://github.com/o/r/pull/1213" }] },
  ...extra,
}) as never;

test("a fuller details sentence that holds the shown one is drawn once, with its refs as links", () => {
  show(<div data-testid="line"><Said served={full({ raw: "Pull request #1213 is open. Muxxy waits for its checks.", raw_by: "muxxy" })} /></div>);
  const container = screen.getByTestId("line");
  expect(container.textContent).toBe("Pull request #1213 is open. Muxxy waits for its checks.");
  expect(screen.getByRole("link", { name: "#1213" }).getAttribute("href")).toBe("https://github.com/o/r/pull/1213");
  expect(screen.queryByTestId("said-details")).toBeNull();
  saysOnce(container);
});

test("Said inline and SaidDetails agree on the sentence", () => {
  show(<div data-testid="line"><Said inline served={full({})} /><SaidDetails served={full({})} /></div>);
  const container = screen.getByTestId("line");
  expect(container.textContent).toBe("Pull request #1213 is open. Muxxy waits for its checks.");
});

test("a raw Muxxy wrote is not shown, and one an outside system wrote is", () => {
  const { unmount } = show(<div data-testid="line"><Said served={full({ raw: "checks pending: 3 of 5", raw_by: "muxxy" })} /></div>);
  expect(screen.getByTestId("line").textContent).not.toContain("checks pending");
  unmount();
  show(<Said served={full({ raw: "HTTP 502 from the host", raw_by: "outside" })} />);
  expect(screen.getByTestId("said-details").textContent).toContain("HTTP 502 from the host");
});

test("a value with no mark keeps the raw text under Details", () => {
  show(<Said served={full({ raw: "checks pending: 3 of 5" })} />);
  expect(screen.getByTestId("said-details").textContent).toContain("checks pending: 3 of 5");
});

test("a details sentence that adds other words stays under Details", () => {
  show(<Said served={{
    raw: "", wordings: { "casual.low": "Muxxy merges it once its checks pass." },
    details: { text: "", wordings: { "casual.low": "The review found nothing to fix." } },
  } as never} />);
  expect(screen.getByTestId("said-full").textContent).toBe("The review found nothing to fix.");
});
