// Created by the meta-harness in run t-7b74e6fbc8b5:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { Markdown } from "./Markdown";

const show = (text: string) => render(<MantineProvider theme={theme}><Markdown>{text}</Markdown></MantineProvider>);

test("inline code, a fenced block and a list render as elements without Markdown marks", () => {
  const { container } = show("Fixed `save()` now.\n\n```\nconst a = 1;\n```\n\n- one\n- two\n\n1. first\n\nSee [docs](https://x.io) and **bold**.");
  expect(container.querySelectorAll("code").length).toBe(2);
  expect(container.querySelectorAll("li").length).toBe(3);
  expect(container.textContent).not.toContain("`");
  expect(container.textContent).not.toMatch(/(^|\s)- /);
  const a = screen.getByRole("link", { name: "docs" });
  expect(a.getAttribute("target")).toBe("_blank");
  expect(container.querySelector("strong")?.textContent).toBe("bold");
});

test("HTML in a description shows as text", () => {
  const { container } = show("<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>");
  expect(container.querySelector("script")).toBeNull();
  expect(container.querySelector("img")).toBeNull();
  expect(container.textContent).toContain("<script>alert(1)</script>");
  expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
});

test("a javascript: link is not made a link", () => {
  const { container } = show("[x](javascript:alert(1))");
  expect(container.querySelector("a")).toBeNull();
});
