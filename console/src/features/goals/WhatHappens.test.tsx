// Created by the meta-harness in run t-a25650f6ffbe:run-5 on harness:pi-careful/claude:claude-opus-5-5.

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { Refused, WhatHappens, useWhatHappens } from "./WhatHappens";
import { say } from "../../said";
import { theme } from "../../theme";
import type { Autonomy } from "./autonomy";
import type { ChangePreview, GoalChange } from "./api";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const MOVED: GoalChange = { repos: ["acme/web-app"], label: "export", refs: [], drop: [], described: false };
const NOTHING: ChangePreview = { removed: [], added: [], running: [], not_started: [], plan: "none", why: null, planning_usd: "5.00", refused: [] };
const MOVED_ANSWER: ChangePreview = {
  ...NOTHING,
  removed: ["acme/web-legacy"],
  added: ["acme/web-app"],
  plan: "now",
  running: [
    { task_id: "t-1", title: "Speed up the CSV export", repo: "acme/web-legacy", status: "running", pr_url: null },
    { task_id: "t-2", title: "Cache the report", repo: "acme/web-legacy", status: "ready", pr_url: "https://github.com/acme/web-legacy/pull/4" },
  ],
  not_started: [
    { ref: "github:acme/web-legacy#11", title: "Page the export", repo: "acme/web-legacy", created: true },
    { ref: "github:acme/web-legacy#12", title: "Zip the export", repo: "acme/web-legacy", created: true },
    { ref: "github:acme/web-legacy#3", title: "Export is slow", repo: "acme/web-legacy", created: false },
  ],
};

// Serves the preview and records each path asked for it.
function stub(answer: ChangePreview): string[] {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/goals/g-1/change")) {
      asked.push(url);
      return respond(answer);
    }
    return respond({ detail: "not stubbed" }, 404);
  });
  return asked;
}

function Box({ change, autonomy }: { change: GoalChange; autonomy: Autonomy }) {
  const state = useWhatHappens("g-1", change);
  return (
    <>
      <WhatHappens state={state} repos={change.repos} autonomy={autonomy} tracker="GitHub Issues" />
      <Refused reasons={state.preview.data?.refused} />
      <output data-testid="save-waits">{String(state.saveWaits)}</output>
      <output data-testid="choices">{`${state.running} ${state.closeIssues}`}</output>
    </>
  );
}

function shown(change: GoalChange, autonomy: Autonomy) {
  return (
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Box change={change} autonomy={autonomy} />
      </MemoryRouter>
    </MantineProvider>
  );
}

function show(change: GoalChange = MOVED, autonomy: Autonomy = "standard") {
  return render(shown(change, autonomy));
}

test("the box reads the change in its path and shows the running tasks, the issues not started and the plan", async () => {
  const asked = stub(MOVED_ANSWER);
  show({ ...MOVED, refs: ["github:acme/web-app#1"], described: true });
  expect(await screen.findByText("2 tasks are running in acme/web-legacy.")).toBeTruthy();
  const path = new URL(asked[0], "http://x");
  expect(path.searchParams.get("repos")).toBe("acme/web-app");
  expect(path.searchParams.get("label")).toBe("export");
  expect(path.searchParams.get("refs")).toBe("github:acme/web-app#1");
  expect(path.searchParams.get("described")).toBe("true");

  expect(screen.getByText("What happens when you save")).toBeTruthy();
  expect(screen.getByLabelText("Cancel them and close their pull requests")).toBeTruthy();
  expect(screen.getByLabelText("Let them finish in acme/web-legacy")).toBeTruthy();
  // A ready task waits on its pull request, and the save plans again.
  expect(screen.getByText("Muxxy looks at their pull requests again after you approve the new plan.")).toBeTruthy();
  expect(screen.getByText("3 issues in acme/web-legacy have not started. They leave the goal.")).toBeTruthy();
  expect((screen.getByLabelText("Close them in GitHub Issues as not planned") as HTMLInputElement).checked).toBe(true);
  expect(screen.getByText("1 of them existed before the goal, so it stays open.")).toBeTruthy();
  expect(screen.getByTestId("plan-sentence").textContent).toBe("Muxxy plans the goal again for acme/web-app. You approve the new plan before any task runs.");
});

test("neither running choice is picked at first, and Save waits until one is", async () => {
  stub(MOVED_ANSWER);
  show();
  const cancel = (await screen.findByLabelText("Cancel them and close their pull requests")) as HTMLInputElement;
  const finish = screen.getByLabelText("Let them finish in acme/web-legacy") as HTMLInputElement;
  expect(cancel.checked).toBe(false);
  expect(finish.checked).toBe(false);
  expect(screen.getByTestId("save-waits").textContent).toBe("true");
  fireEvent.click(finish);
  await waitFor(() => expect(screen.getByTestId("save-waits").textContent).toBe("false"));
  expect(screen.getByTestId("choices").textContent).toBe("finish true");
  fireEvent.click(screen.getByLabelText("Close them in GitHub Issues as not planned"));
  expect(screen.getByTestId("choices").textContent).toBe("finish false");
});

test("one task and one issue read in the singular, with no pull request line when none waits on one", async () => {
  stub({ ...MOVED_ANSWER, running: [MOVED_ANSWER.running[0]], not_started: [MOVED_ANSWER.not_started[0]] });
  show();
  expect(await screen.findByText("1 task is running in acme/web-legacy.")).toBeTruthy();
  expect(screen.queryByText("Muxxy looks at their pull requests again after you approve the new plan.")).toBeNull();
  expect(screen.getByText("1 issue in acme/web-legacy has not started. It leaves the goal.")).toBeTruthy();
  expect(screen.getByLabelText("Close it in GitHub Issues as not planned")).toBeTruthy();
  expect(screen.queryByText(/existed before the goal/)).toBeNull();
});

test("issues the goal did not create get no close box", async () => {
  stub({ ...MOVED_ANSWER, running: [], not_started: [MOVED_ANSWER.not_started[2]] });
  show();
  expect(await screen.findByText("1 issue in acme/web-legacy has not started. It leaves the goal.")).toBeTruthy();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.getByTestId("save-waits").textContent).toBe("false");
});

test("at YOLO the plan sentence says Muxxy approves the new plan itself", async () => {
  stub({ ...NOTHING, plan: "now" });
  show({ ...MOVED, repos: ["acme/web-legacy"], described: true }, "yolo");
  expect((await screen.findByTestId("plan-sentence")).textContent).toBe("Muxxy plans the goal again with your change. Muxxy approves the new plan itself.");
});

test.each<[string, Partial<ChangePreview>, string]>([
  ["none", { plan: "none" }, "Muxxy saves the change and doesn't plan the goal again."],
  ["waits", { plan: "waits", why: "A planning run is drafting. The change waits for its plan." }, "Muxxy is drafting a plan now. It plans your change after that."],
  ["kept", { plan: "kept", why: "The goal is paused, so the save keeps the change. The next planning run includes it." }, "The goal is paused, so the save keeps the change. The next planning run includes it."],
])("a plan of %s has its own sentence", async (_plan, answer, sentence) => {
  stub({ ...NOTHING, ...answer });
  show();
  expect((await screen.findByTestId("plan-sentence")).textContent).toBe(sentence);
  expect(screen.queryByTestId("running-tasks")).toBeNull();
  expect(screen.queryByTestId("not-started")).toBeNull();
});

test("each refused reason shows, and Save waits while there is one", async () => {
  const reasons = ["a goal needs at least one repo: pick one", "a goal with no picked issues needs a label: pick its issues first"];
  stub({ ...NOTHING, plan: "now", refused: reasons });
  show({ ...MOVED, repos: [] });
  const refused = await screen.findByTestId("save-refused");
  for (const reason of reasons) expect(refused.textContent).toContain(say(reason));
  expect(screen.getByTestId("save-waits").textContent).toBe("true");
});

test("a failed read says why and what to do", async () => {
  vi.stubGlobal("fetch", () => respond({ detail: "the planner is down" }, 503));
  show();
  expect(await screen.findByText(/Check your connection, then reload the page\./)).toBeTruthy();
  expect(screen.getByTestId("save-waits").textContent).toBe("true");
});

test("at YOLO the pull request line says Muxxy approves the new plan itself", async () => {
  stub(MOVED_ANSWER);
  show(MOVED, "yolo");
  expect(await screen.findByText("Muxxy looks at their pull requests again after it approves the new plan.")).toBeTruthy();
  expect(screen.queryByText("Muxxy looks at their pull requests again after you approve the new plan.")).toBeNull();
});

// Serves each path the answer `answers` gives it, holding back a path while `held` names it.
function stubEach(answers: (url: string) => ChangePreview, held: Set<string>): () => void {
  const waiting: (() => void)[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (!url.startsWith("/v1/goals/g-1/change")) return respond({ detail: "not stubbed" }, 404);
    const repos = new URL(url, "http://x").searchParams.get("repos") ?? "";
    if (!held.has(repos)) return respond(answers(url));
    return new Promise<Response>((resolve) => waiting.push(() => void respond(answers(url)).then(resolve)));
  });
  return () => waiting.splice(0).forEach((go) => go());
}

test("while a new form is read, the old answer is marked as waiting and Save waits for the new one", async () => {
  const OTHER: GoalChange = { ...MOVED, repos: ["acme/web-app", "acme/web-legacy"] };
  const release = stubEach((url) => (url.includes("web-legacy") ? NOTHING : { ...MOVED_ANSWER, running: [] }), new Set(["acme/web-app,acme/web-legacy"]));
  const { rerender } = show(MOVED);
  expect(await screen.findByText("3 issues in acme/web-legacy have not started. They leave the goal.")).toBeTruthy();
  expect(screen.getByTestId("save-waits").textContent).toBe("false");
  expect(screen.queryByTestId("what-happens-updating")).toBeNull();

  rerender(shown(OTHER, "standard"));
  expect(await screen.findByTestId("what-happens-updating")).toBeTruthy();
  expect(screen.getByText("Checking your latest change. The text below is from before it.")).toBeTruthy();
  expect(screen.getByTestId("save-waits").textContent).toBe("true");

  release();
  await waitFor(() => expect(screen.queryByTestId("what-happens-updating")).toBeNull());
  expect(screen.queryByTestId("not-started")).toBeNull();
  expect(screen.getByTestId("save-waits").textContent).toBe("false");
});

test("the running choice clears when the running tasks change", async () => {
  const MORE: GoalChange = { ...MOVED, repos: [] };
  const other = { task_id: "t-3", title: "Ship the export", repo: "acme/web-app", status: "running" as const, pr_url: null };
  stubEach((url) => (new URL(url, "http://x").searchParams.get("repos") ? MOVED_ANSWER : { ...MOVED_ANSWER, running: [...MOVED_ANSWER.running, other] }), new Set());
  const { rerender } = show(MOVED);
  fireEvent.click(await screen.findByLabelText("Let them finish in acme/web-legacy"));
  await waitFor(() => expect(screen.getByTestId("choices").textContent).toBe("finish true"));

  rerender(shown(MORE, "standard"));
  expect(await screen.findByText("3 tasks are running in acme/web-legacy and acme/web-app.")).toBeTruthy();
  expect(screen.getByTestId("choices").textContent).toBe("null true");
  expect((screen.getByLabelText("Let them finish in acme/web-legacy and acme/web-app") as HTMLInputElement).checked).toBe(false);
  expect(screen.getByTestId("save-waits").textContent).toBe("true");
});
