// Created by the meta-harness in run t-2b069d4cd0f3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { colorOf, colorsHere } from "../code/testColors";
import { theme } from "../theme";
import { ToolCall } from "./ToolCall";

test("a call reads as typed, switches to raw JSON, and an output folds", () => {
  const output = Array.from({ length: 8 }, (_, n) => `r${n + 1}`).join("\n");
  render(
    <MantineProvider theme={theme}>
      <ToolCall tool="bash" args={{ command: "a\nb" }} output={output} error />
    </MantineProvider>,
  );
  expect(screen.getByTestId("tool-call").textContent).toContain("a\nb");
  expect(screen.queryByText(/r8/)).toBeNull();
  fireEvent.click(screen.getByText("2 more lines"));
  expect(screen.getByText(/r8/)).toBeTruthy();
  fireEvent.click(screen.getByText("Raw JSON"));
  expect(screen.getByText(/"command": "a\\nb"/)).toBeTruthy();
});

test("a file a call writes, a file it reads and the raw JSON take their colors", async () => {
  const colors = colorsHere();
  const call = (tool: string, args: unknown, output: unknown) => <MantineProvider theme={theme}><ToolCall tool={tool} args={args} output={output} /></MantineProvider>;
  const { rerender } = render(call("write", { path: "a.py", content: "return 1" }, "Wrote 8 bytes"));
  expect(screen.getByTestId("tool-call").querySelector("pre")!.textContent).toBe("path: a.py\ncontent: return 1");
  await colors.colored();
  expect(screen.getByTestId("tool-call").querySelector("pre")!.textContent).toBe("path: a.py\ncontent: return 1");
  expect(colorOf("return")).not.toBe("");

  rerender(call("read", { path: "a.py" }, "class A: pass"));
  await colors.colored();
  expect(colorOf("class")).not.toBe("");
  fireEvent.click(screen.getByText("Raw JSON"));
  await colors.colored();
  expect(colorOf('"path"')).not.toBe("");
});

test("lines a call numbered take their file's colors, the first ones and the rest", async () => {
  const colors = colorsHere();
  const output = Array.from({ length: 8 }, (_, n) => `${n * 2 + 1}:return "r${n + 1}"`).join("\n");
  const call = (error: boolean) => <MantineProvider theme={theme}><ToolCall tool="bash" args={{ command: "cd x; grep -n return a.py | head" }} output={output} error={error} /></MantineProvider>;
  const { rerender } = render(call(false));
  const shown = () => screen.getByTestId("tool-call").querySelectorAll("pre")[1];
  await colors.colored();
  expect(shown().textContent).toBe(output.split("\n").slice(0, 6).join("\n"));
  expect(colorOf('"r1"', shown())).not.toBe("");
  fireEvent.click(screen.getByText("2 more lines"));
  await colors.colored();
  expect(shown().textContent).toBe(output);
  expect(colorOf('"r8"', shown())).toBe(colorOf('"r1"', shown()));
  // What a failed call gave back is its error.
  rerender(call(true));
  await colors.colored();
  expect(colorOf('"r1"', shown())).toBe("");
});
