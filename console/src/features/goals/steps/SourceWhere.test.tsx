// Created by the meta-harness in run t-bec293ff84ae:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { MantineProvider } from "@mantine/core";
import { render, screen } from "@testing-library/react";
import { renderHook } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { SourceStep } from "./SourceStep";
import { WhereStep } from "./WhereStep";
import { LOCKED_SENTENCE } from "./locked";
import { useGoalForm } from "./useGoalForm";

vi.mock("../../trackers/GoalTrackerFields", () => ({ GoalTrackerFields: () => <input aria-label="tracker input" /> }));
vi.mock("../../repos/RepoMarker", () => ({ FailingBases: () => null }));
vi.mock("../RepoPick", () => ({ RepoPick: () => <input aria-label="repo input" /> }));

const wrap = (ui: React.ReactElement) => render(<MantineProvider>{ui}</MantineProvider>);
function form() {
  const { result } = renderHook(() => useGoalForm(undefined, { source: "describe", trackers: [] }));
  return result.current;
}
const where = (locked: string[], open = true) => (
  <WhereStep form={form()} locked={new Set(locked)} open={open} done onEdit={() => {}} onContinue={() => {}} ready offered={[]} picksRepos trackers={[]} onTracker={() => {}} onSettings={() => {}} />
);

test("a source step with no lock shows its choices", () => {
  wrap(<SourceStep form={form()} locked={new Set()} open onEdit={() => {}} onChoose={() => {}} trackersRead hasTracker />);
  expect(screen.getByTestId("source-describe")).toBeTruthy();
});

test("a locked source folds to a locked panel with no choices and no pencil", () => {
  wrap(<SourceStep form={form()} locked={new Set(["source"])} open onEdit={() => {}} onChoose={() => {}} trackersRead hasTracker />);
  expect(screen.getByTestId("lock-1")).toBeTruthy();
  expect(screen.getByText(LOCKED_SENTENCE)).toBeTruthy();
  expect(screen.queryByTestId("source-describe")).toBeNull();
  expect(screen.queryByLabelText(/^Change:/)).toBeNull();
});

test("a locked repos field shows its value, the lock and the sentence, with no input", () => {
  wrap(where(["repos"]));
  expect(screen.getByTestId("locked-value")).toBeTruthy();
  expect(screen.getByText(`Repositories. ${LOCKED_SENTENCE}`)).toBeTruthy();
  expect(screen.queryByLabelText("repo input")).toBeNull();
  expect(screen.getByLabelText("tracker input")).toBeTruthy();
});

test("a where step with every field locked folds to a locked panel with no pencil", () => {
  wrap(where(["repos", "tracker"]));
  expect(screen.getByTestId("lock-2")).toBeTruthy();
  expect(screen.queryByLabelText("repo input")).toBeNull();
  expect(screen.queryByLabelText("tracker input")).toBeNull();
  expect(screen.queryByLabelText(/^Change:/)).toBeNull();
});
