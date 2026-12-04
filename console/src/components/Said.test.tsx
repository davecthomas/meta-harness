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
