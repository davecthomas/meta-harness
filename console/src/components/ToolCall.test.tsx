// Created by the meta-harness in run t-2b069d4cd0f3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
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
