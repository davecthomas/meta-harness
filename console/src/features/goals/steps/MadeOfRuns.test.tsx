// Created by the meta-harness in run t-4c0cc5dcd7dd:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { MantineProvider } from "@mantine/core";
import { render, renderHook, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, test, vi } from "vitest";
import { MadeOfStep } from "./MadeOfStep";
import { RunsStep } from "./RunsStep";
import { LOCKED_SENTENCE } from "./locked";
import { useGoalForm } from "./useGoalForm";
import type { Source } from "./sources";

vi.mock("../../trackers/GoalTrackerFields", () => ({ GoalTrackerFields: () => <input aria-label="tracker input" /> }));
vi.mock("../LabelField", () => ({ LabelField: () => <input aria-label="label input" /> }));
vi.mock("../SpecField", () => ({ SpecField: () => <input aria-label="spec input" /> }));
vi.mock("../StartAfter", () => ({ StartAfter: () => <input aria-label="start after input" /> }));
vi.mock("../autonomy", async (original) => ({ ...(await original<object>()), AutonomyPicker: () => <input aria-label="autonomy input" /> }));

const wrap = (ui: React.ReactElement) => render(<MantineProvider><MemoryRouter>{ui}</MemoryRouter></MantineProvider>);
function form(source: Source) {
  const { result } = renderHook(() => useGoalForm(undefined, { source, trackers: [] }));
  return result.current;
}
const made = (source: Source, locked: string[]) => (
  <MadeOfStep form={form(source)} locked={new Set(locked)} open done onEdit={() => {}} onContinue={() => {}} ready readable issueSource={undefined} onPickIssues={() => {}} trackers={[]} onTracker={() => {}} onSettings={() => {}} parentAsked={false} parent="" asksEpic={false} specStarts="repo" describing={<input aria-label="description input" />} />
);
const runs = (source: Source, locked: string[]) => (
  <RunsStep form={form(source)} locked={new Set(locked)} open done onEdit={() => {}} describing={null} asksEpic={false} more onMore={() => {}} moreLine="" onReviewTouched={() => {}} systemParallel={null} readable issueSource={undefined} />
);

test("a made-of step with no lock shows its inputs", () => {
  wrap(made("issues", []));
  expect(screen.getByLabelText("label input")).toBeTruthy();
  expect(screen.queryByTestId("locked-value")).toBeNull();
});

test("a locked label shows its value, the lock and the sentence, with no input", () => {
  wrap(made("issues", ["label"]));
  expect(screen.getByText(`Label. ${LOCKED_SENTENCE}`)).toBeTruthy();
  expect(screen.queryByLabelText("label input")).toBeNull();
  expect(screen.getByText("Pick issues")).toBeTruthy();
});

test("a made-of step with every field locked folds to a locked panel with no pencil", () => {
  wrap(made("describe", ["description", "planOnly"]));
  expect(screen.getByTestId("lock-3")).toBeTruthy();
  expect(screen.queryByLabelText("description input")).toBeNull();
  expect(screen.queryByLabelText(/^Change:/)).toBeNull();
});

test("a locked autonomy shows its value and the sentence, with no input", () => {
  wrap(runs("describe", ["autonomy"]));
  expect(screen.getByText(`How much Muxxy does without asking. ${LOCKED_SENTENCE}`)).toBeTruthy();
  expect(screen.queryByLabelText("autonomy input")).toBeNull();
  expect(screen.getByLabelText("start after input")).toBeTruthy();
});

test("a locked priority shows its value among the More settings", () => {
  wrap(runs("describe", ["priority"]));
  expect(screen.getByText(`Priority. ${LOCKED_SENTENCE}`)).toBeTruthy();
  expect(screen.queryByLabelText("Priority")).toBeNull();
});

test("a runs step with every field locked folds to a locked panel with no pencil", () => {
  wrap(runs("describe", ["autonomy", "budget", "reviews", "priority", "parallel", "startAfter"]));
  expect(screen.getByTestId("lock-4")).toBeTruthy();
  expect(screen.queryByLabelText("autonomy input")).toBeNull();
  expect(screen.queryByLabelText(/^Change:/)).toBeNull();
});
