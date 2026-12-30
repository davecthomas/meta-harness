import type { ReactNode } from "react";
// Created by the meta-harness in run t-4c0cc5dcd7dd:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, test, vi } from "vitest";
import { MadeOfStep } from "./MadeOfStep";
import { RunsStep } from "./RunsStep";
import { LOCKED_SENTENCE } from "./locked";
import { type GoalForm, useGoalForm } from "./useGoalForm";
import type { Stage } from "../../../api";
import type { Source } from "./sources";
import { AccessProvider, useServedAccess } from "../../../access";

// The access the console reads from GET /v1/me, as App provides every page (access.ts).
function FromMe({ children }: { children: ReactNode }) {
  return <AccessProvider value={useServedAccess()}>{children}</AccessProvider>;
}

const ALL: Stage[] = ["review", "improve", "plan", "build"];

vi.mock("../../trackers/GoalTrackerFields", () => ({ GoalTrackerFields: () => <input aria-label="tracker input" /> }));
vi.mock("../LabelField", () => ({ LabelField: () => <input aria-label="label input" /> }));
vi.mock("../SpecField", () => ({ SpecField: () => <input aria-label="spec input" /> }));
vi.mock("../StartAfter", () => ({ StartAfter: () => <input aria-label="start after input" /> }));
vi.mock("../autonomy", async (original) => ({ ...(await original<object>()), AutonomyPicker: () => <input aria-label="autonomy input" /> }));

const wrap = (ui: React.ReactElement) => render(<MantineProvider><MemoryRouter><FromMe>{ui}</FromMe></MemoryRouter></MantineProvider>);
function form(source: Source) {
  const { result } = renderHook(() => useGoalForm(undefined, { source, trackers: [] }));
  return result.current;
}
// over: what the form says besides its source, such as the stops its type offers once the list of types is read.
const made = (source: Source, locked: string[], over: Partial<GoalForm> = {}) => (
  <MadeOfStep form={{ ...form(source), ...over }} locked={new Set(locked)} open done onEdit={() => {}} onContinue={() => {}} ready readable issueSource={undefined} onPickIssues={() => {}} trackers={[]} onTracker={() => {}} onSettings={() => {}} parentAsked={false} parent="" asksEpic={false} specStarts="repo" describing={<input aria-label="description input" />} />
);
const runs = (source: Source, locked: string[]) => (
  <RunsStep form={form(source)} locked={new Set(locked)} open done onEdit={() => {}} describing={null} asksEpic={false} more onMore={() => {}} moreLine="" onReviewTouched={() => {}} readable issueSource={undefined} />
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

test("a locked document shows its value as the document, never the spec, with no input", () => {
  // Its type may stop after several stages, so Stop after shows beside it and the step stays open.
  wrap(made("spec", ["spec"], { stages: ALL, stopChoices: ALL, stopsAfter: "build", stopShown: "build" }));
  expect(screen.getByText(`Document. ${LOCKED_SENTENCE}`)).toBeTruthy();
  expect(screen.queryByLabelText("spec input")).toBeNull();
});

test("a locked stop shows the slider disabled with the lock sentence", () => {
  wrap(made("describe", ["stopAfter"], { stages: ["plan", "build"], stopChoices: ["plan", "build"], stopsAfter: "plan", stopShown: "plan" }));
  expect(screen.getByRole("slider").getAttribute("aria-disabled")).toBe("true");
  expect(screen.getByRole("slider").getAttribute("aria-valuetext")).toBe("Plan");
  expect(screen.getByText(`Stop after. ${LOCKED_SENTENCE}`)).toBeTruthy();
});

test("Self-healing's step shows the Stop after slider, and its step 3 does not", () => {
  const over = { stages: ["build"] as const, stopChoices: ["build"] as const, stopShown: "build" as const };
  const healing = form("self_healing");
  wrap(<RunsStep form={{ ...healing, ...over }} locked={new Set()} open done onEdit={() => {}} describing={null} asksEpic={false} more={false} onMore={() => {}} moreLine="" onReviewTouched={() => {}} readable issueSource={undefined} />);
  expect(screen.getByRole("slider").getAttribute("aria-disabled")).toBe("true");
  expect(screen.getByTestId("stop-after-fixed")).toBeTruthy();
});

test("a made-of step with every field locked folds to a locked panel with no pencil", () => {
  wrap(made("describe", ["description", "stopAfter"]));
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

test("Parallel tasks reads No limit when it is empty, and takes a number of any size", () => {
  const { result } = renderHook(() => useGoalForm(undefined, { source: "describe", trackers: [] }));
  wrap(<RunsStep form={result.current} locked={new Set()} open done onEdit={() => {}} describing={null} asksEpic={false} more onMore={() => {}} moreLine="" onReviewTouched={() => {}} readable issueSource={undefined} />);
  const field = screen.getByLabelText("Parallel tasks") as HTMLInputElement;
  expect(field.placeholder).toBe("No limit");
  expect(screen.getByText("The most of this goal's tasks that run at once. Leave empty for no limit.")).toBeTruthy();
  fireEvent.change(field, { target: { value: "50" } });
  fireEvent.blur(field);
  expect(result.current.parallel).toBe(50);
});

test("a runs step with every field locked folds to a locked panel with no pencil", () => {
  wrap(runs("describe", ["autonomy", "budget", "reviews", "priority", "parallel", "startAfter"]));
  expect(screen.getByTestId("lock-4")).toBeTruthy();
  expect(screen.queryByLabelText("autonomy input")).toBeNull();
  expect(screen.queryByLabelText(/^Change:/)).toBeNull();
});

function serve(roles: string[]) {
  vi.stubGlobal("fetch", (url: string) => {
    const body = String(url).includes("budget-ceiling") ? { ceiling_usd: "100.00" } : { identity: "dave", roles };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
}

test("a budget field shows the most one goal may spend and links a sysadmin to raise it at the ceiling", async () => {
  serve(["admin"]);
  const { result } = renderHook(() => useGoalForm(undefined, { source: "describe", trackers: [] }));
  act(() => result.current.setBudget(100));
  wrap(<RunsStep form={result.current} locked={new Set()} open done onEdit={() => {}} describing={null} asksEpic={false} more onMore={() => {}} moreLine="" onReviewTouched={() => {}} readable issueSource={undefined} />);
  const link = await screen.findAllByRole("link", { name: "Raise the most one goal may spend" });
  expect(link[0].getAttribute("href")).toBe("/config?kind=task_policy");
  expect(screen.getAllByText(/most one goal may spend/).length).toBeGreaterThan(0);
  vi.unstubAllGlobals();
});

test("anyone else is told a sysadmin can raise it", async () => {
  serve(["user"]);
  const { result } = renderHook(() => useGoalForm(undefined, { source: "describe", trackers: [] }));
  act(() => result.current.setBudget(100));
  wrap(<RunsStep form={result.current} locked={new Set()} open done onEdit={() => {}} describing={null} asksEpic={false} more onMore={() => {}} moreLine="" onReviewTouched={() => {}} readable issueSource={undefined} />);
  await screen.findAllByText("A sysadmin can raise it.");
  expect(screen.queryByRole("link", { name: "Raise the most one goal may spend" })).toBeNull();
  vi.unstubAllGlobals();
});

test("below the ceiling a field says only how much it takes", async () => {
  serve(["admin"]);
  const { result } = renderHook(() => useGoalForm(undefined, { source: "describe", trackers: [] }));
  act(() => result.current.setBudget(20));
  wrap(<RunsStep form={result.current} locked={new Set()} open done onEdit={() => {}} describing={null} asksEpic={false} more onMore={() => {}} moreLine="" onReviewTouched={() => {}} readable issueSource={undefined} />);
  await screen.findAllByText(/Up to \$100/);
  expect(screen.queryByRole("link", { name: "Raise the most one goal may spend" })).toBeNull();
  vi.unstubAllGlobals();
});
