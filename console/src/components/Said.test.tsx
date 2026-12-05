// Created by the meta-harness in run t-e4f514cdb9db:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { Said } from "./Said";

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

test("at Assertive and YOLO the full sentences sit under Details, at the reader's voice", () => {
  show(<Said served={{
    raw: "", wordings: { "casual.low": "Muxxy merges it once its checks pass." },
    details: { text: "", wordings: { "casual.low": "The review found nothing to fix. Muxxy merges it once its checks pass." } },
  } as never} />);
  expect(screen.getByTestId("said-full").textContent).toBe("The review found nothing to fix. Muxxy merges it once its checks pass.");
});
