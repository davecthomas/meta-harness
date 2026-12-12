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

test("an underscore inside a file name or an identifier stays as written", () => {
  for (const name of ["test_pull_summaries.py", "__init__.py", "self.__dict__", "src/_build_/out", "__init__()", "foo_bar_baz"]) {
    const { container, unmount } = show(`Changed ${name} today.`);
    expect(container.querySelector("em, strong")).toBeNull();
    expect(container.querySelector("[data-testid=markdown]")?.textContent).toBe(`Changed ${name} today.`);
    unmount();
  }
});

test("an underscore at a word's edge still marks italics and bold", () => {
  const { container } = show("An _italic_ and a __bold__ word. (_aside_), __end__.\n\n**see _this_**");
  expect([...container.querySelectorAll("em")].map((e) => e.textContent)).toEqual(["italic", "aside", "this"]);
  expect([...container.querySelectorAll("strong")].map((e) => e.textContent)).toEqual(["bold", "end", "see this"]);
});

test("an asterisk still marks italics inside a word", () => {
  const { container } = show("a *b* c and fan*tas*tic");
  expect([...container.querySelectorAll("em")].map((e) => e.textContent)).toEqual(["b", "tas"]);
});
