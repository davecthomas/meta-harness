// Created by the meta-harness in run t-eca64466f9af:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { MantineProvider } from "@mantine/core";
import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { StepPanel } from "./StepPanel";
import { LOCKED_SENTENCE, LockedValue } from "./locked";

const wrap = (ui: React.ReactElement) => render(<MantineProvider>{ui}</MantineProvider>);

test("a locked panel shows the lock and the sentence, and has no pencil", () => {
  wrap(<StepPanel n={1} question="Where from?" answer="Issues" open={false} done locked onEdit={() => {}} />);
  expect(screen.getByTestId("lock-1")).toBeTruthy();
  expect(screen.getByText(LOCKED_SENTENCE)).toBeTruthy();
  expect(screen.queryByLabelText("Change: Where from?")).toBeNull();
});

test("an unlocked, answered panel keeps its pencil and no sentence", () => {
  wrap(<StepPanel n={1} question="Where from?" answer="Issues" open={false} done onEdit={() => {}} />);
  expect(screen.getByLabelText("Change: Where from?")).toBeTruthy();
  expect(screen.queryByText(LOCKED_SENTENCE)).toBeNull();
});

test("a locked value shows the sentence after its lead-in", () => {
  wrap(<LockedValue lead="Lead.">Value</LockedValue>);
  expect(screen.getByText(`Lead. ${LOCKED_SENTENCE}`)).toBeTruthy();
});
