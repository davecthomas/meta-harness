// Created by Muxxy in run t-3006b02a0e15:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import type { PlanQuestion } from "../../api";
import { theme } from "../../theme";
import { Questions, type Answers } from "./questions";

const gap = (says: string): PlanQuestion => ({
  key: `gap:${says}`, kind: "gap", says, gap: says,
  buttons: [{ action: "settle_gap", label: "Fine as planned" }, { action: "write_answer", label: "Change it" }],
});
const answers: Answers = { goalId: "g-1", onSend: async () => undefined, onSettle: async () => undefined, onSettleAll: async () => undefined };

test("a gap that says the work is already done offers no button, and another gap keeps its buttons", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Questions questions={[gap("Already done: the CSV writer is in src/csv.py."), gap("Which format?")]} answers={answers} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByText(/the CSV writer is in src\/csv\.py/)).toBeTruthy();
  expect(screen.getAllByRole("button", { name: "Change it" })).toHaveLength(1);
  expect(screen.getAllByRole("button", { name: "Fine as planned" })).toHaveLength(1);
});
