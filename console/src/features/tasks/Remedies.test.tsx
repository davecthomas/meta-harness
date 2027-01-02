import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { AccessProvider, accessOf } from "../../access";
import type { Diagnosis } from "../../api";
import { Remedies, RetryAll, retryAllPlan, retryLimit, type Retryable } from "./Remedies";

afterEach(() => vi.unstubAllGlobals());

const SPEND_LIMIT: Diagnosis = {
  kind: "spend_limit",
  summary: "The task used up its $10.00 spend limit",
  cause: "Its runs together reached the task's spend limit before the work was finished.",
  fix: "Retry with a higher spend limit.",
  remedies: ["retry_more", "task"],
  detail: "spend_limit",
};

// Each task with its row, as a page that has read it holds it.
const TASKS: Retryable[] = [
  { id: "t-1", task: { max_usd: "10.00" } },
  { id: "t-2", task: { max_usd: "20.00" } },
];

function show(tasks: Retryable[], diagnosis: Diagnosis = SPEND_LIMIT, viewer = accessOf({ roles: ["admin"] })) {
  const asked: { url: string; body: any }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, body: JSON.parse(String(init?.body ?? "{}")) });
    return Promise.resolve(new Response(JSON.stringify({ id: "t-1", status: "queued" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={viewer}>
        <MemoryRouter>
          <Remedies diagnosis={diagnosis} tasks={tasks} />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
  return { asked };
}

test("several tasks that used up their spend limit ask first, and the total is the sum of their doubled limits", async () => {
  const { asked } = show(TASKS);

  fireEvent.click(screen.getByRole("button", { name: "Retry all 2" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("Retry 2 tasks with spend limits that add up to $60.00, double what they had.")).toBeTruthy();
  expect(asked).toHaveLength(0);

  fireEvent.click(dialog.getByRole("button", { name: "Retry all 2" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(asked).toHaveLength(2);
  expect(asked[0].body).toEqual({ max_usd: 20 });
  expect(asked[1].body).toEqual({ max_usd: 40 });
});

test("a single task, and a retry that does not raise limits, retry without asking", async () => {
  const { asked: single } = show([TASKS[0]]);
  fireEvent.click(screen.getByRole("button", { name: /Retry with \$20\.00/ }));
  await waitFor(() => expect(single).toHaveLength(1));
  expect(screen.queryByRole("dialog")).toBeNull();

  const NO_RAISE: Diagnosis = { ...SPEND_LIMIT, kind: "limit", remedies: ["retry", "task"] };
  const { asked: many } = show(TASKS, NO_RAISE);
  fireEvent.click(screen.getByRole("button", { name: "Retry all 2" }));
  await waitFor(() => expect(many).toHaveLength(2));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(many[0].body).toEqual({ max_usd: 10 });
  expect(many[1].body).toEqual({ max_usd: 20 });
});

test("Retry all retries every retryable task across the groups, each at its own Retry's limit, after one confirm", async () => {
  const LIMIT: Diagnosis = { kind: "limit", summary: "s", cause: "c", fix: "f", remedies: ["retry", "config"], detail: "" };
  const NOT_RETRYABLE: Diagnosis = { kind: "refused", summary: "s", cause: "c", fix: "f", remedies: ["issue"], detail: "" };
  const plan = retryAllPlan([
    { diagnosis: SPEND_LIMIT, items: [{ taskId: "t-1", retry: true, task: { max_usd: "10.00" } }] },
    { diagnosis: LIMIT, items: [{ taskId: "t-2", retry: true, task: { max_usd: "5.00" } }, { taskId: "t-3", retry: false, task: { max_usd: "5.00" } }] },
    { diagnosis: NOT_RETRYABLE, items: [{ taskId: null }] },
  ]);
  expect(plan).toEqual([{ id: "t-1", limit: 20 }, { id: "t-2", limit: 5 }]);

  const asked: any[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    asked.push(JSON.parse(String(init?.body ?? "{}")));
    return Promise.resolve(new Response(JSON.stringify({ status: "queued" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><RetryAll plan={plan} /></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Retry all 2 tasks" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("Each task runs again with its own spend limit. Together they can spend at most $25.00.")).toBeTruthy();
  expect(asked).toHaveLength(0);
  fireEvent.click(dialog.getByRole("button", { name: "Retry all 2 tasks" }));
  await waitFor(() => expect(asked).toEqual([{ max_usd: 20 }, { max_usd: 5 }]));
});

// The page has not read the task yet: the server holds its limit, and the console sends none rather than guess one.
test("a retry the page has no row for sends no spend limit, so the task keeps its own", async () => {
  expect(retryLimit(undefined, false)).toBeUndefined();
  // Read, with no limit of its own: the default.
  expect(retryLimit({ max_usd: null }, false)).toBe(10);

  const LIMIT: Diagnosis = { kind: "limit", summary: "s", cause: "c", fix: "f", remedies: ["retry"], detail: "" };
  const plan = retryAllPlan([
    { diagnosis: LIMIT, items: [{ taskId: "t-1", retry: true }, { taskId: "t-2", retry: true, task: { max_usd: "5.00" } }] },
    // A retry that doubles a limit it has not read is left out: its group's own Retry waits for the read.
    { diagnosis: SPEND_LIMIT, items: [{ taskId: "t-3", retry: true }, { taskId: "t-4", retry: true, task: { max_usd: "4.00" } }] },
  ]);
  expect(plan).toEqual([{ id: "t-1" }, { id: "t-2", limit: 5 }, { id: "t-4", limit: 8 }]);

  const asked: unknown[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    asked.push(JSON.parse(String(init?.body ?? "{}")));
    return Promise.resolve(new Response(JSON.stringify({ status: "queued" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><RetryAll plan={plan} /></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Retry all 3 tasks" }));
  const dialog = within(await screen.findByRole("dialog"));
  // One limit is the server's, so no total is said.
  expect(dialog.getByText("Each task runs again with its own spend limit.")).toBeTruthy();
  fireEvent.click(dialog.getByRole("button", { name: "Retry all 3 tasks" }));
  await waitFor(() => expect(asked).toEqual([{}, { max_usd: 5 }, { max_usd: 8 }]));
});

test("a plain Retry before the task is read sends no limit", async () => {
  const { asked } = show([{ id: "t-1" }], { ...SPEND_LIMIT, kind: "limit", remedies: ["retry"] });
  // The limit is not known yet, so no amount is said.
  expect(screen.queryByText(/can spend up to/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(asked).toHaveLength(1));
  expect(asked[0].body).toEqual({});
});

test("a retry that doubles the limit waits for the task's row", async () => {
  const asked: unknown[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    asked.push(JSON.parse(String(init?.body ?? "{}")));
    return Promise.resolve(new Response(JSON.stringify({ id: "t-1", status: "queued" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const page = (tasks: Retryable[]) => (
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Remedies diagnosis={SPEND_LIMIT} tasks={tasks} />
      </MemoryRouter>
    </MantineProvider>
  );
  const { rerender } = render(page([{ id: "t-1" }]));
  const waiting = screen.getByRole("button", { name: "Retry with double the limit" });
  expect(waiting.hasAttribute("disabled")).toBe(true);
  expect(screen.getByText("Retry waits for the task's spend limit to load.")).toBeTruthy();
  fireEvent.click(waiting);
  expect(asked).toHaveLength(0);

  // Several tasks wait for every row: one not read keeps the button off.
  rerender(page([{ id: "t-1", task: { max_usd: "10.00" } }, { id: "t-2" }]));
  expect(screen.getByRole("button", { name: "Retry all 2" }).hasAttribute("disabled")).toBe(true);
  expect(screen.getByText("Retry waits for the tasks' spend limits to load.")).toBeTruthy();

  // The read lands: the button names the doubled limit and sends it.
  rerender(page([{ id: "t-1", task: { max_usd: "10.00" } }]));
  const ready = screen.getByRole("button", { name: /Retry with \$20\.00/ });
  expect(ready.hasAttribute("disabled")).toBe(false);
  expect(screen.queryByText(/waits for the task/)).toBeNull();
  fireEvent.click(ready);
  await waitFor(() => expect(asked).toEqual([{ max_usd: 20 }]));
});

test("Retry all shows nothing for fewer than two tasks: each group's own Retry does that", () => {
  render(<MantineProvider theme={theme}><RetryAll plan={[{ id: "t-1", limit: 10 }]} /></MantineProvider>);
  expect(screen.queryByRole("button")).toBeNull();
});

// What a group's Retry says once it retried one task of two and the second was refused.
const RETRIED_ONE = "Muxxy retried 1 of 2 tasks, then stopped. Press Retry all again for the rest.";

// Answers each retry after the test says so: the first `through` retry, and the next is refused.
function held(through = 1) {
  const answers: (() => void)[] = [];
  vi.stubGlobal("fetch", (url: string) =>
    new Promise<Response>((done) => {
      const n = answers.length;
      answers.push(() =>
        done(n < through
          ? new Response(JSON.stringify({ id: "t-1", status: "queued" }), { status: 200 })
          : new Response(JSON.stringify({ detail: "The task is running." }), { status: 409 })),
      );
      void url;
    }),
  );
  return answers;
}

test("Retry is busy from the press, and a failure shows beside it", async () => {
  const answers = held();
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Remedies diagnosis={{ ...SPEND_LIMIT, remedies: ["retry"] }} tasks={TASKS} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const retry = screen.getByRole("button", { name: "Retry all 2" });
  fireEvent.click(retry);
  expect(retry.getAttribute("aria-busy")).toBe("true");
  expect(retry.textContent).toBe("Retrying…");
  answers[0]();
  await waitFor(() => expect(answers).toHaveLength(2));
  answers[1]();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toBe(`The task is running. ${RETRIED_ONE}`);
  expect(retry.parentElement?.contains(failed)).toBe(true);
  expect(retry.getAttribute("aria-busy")).toBeNull();
});

test("Retry all is busy from the press, and a failure shows in its dialog", async () => {
  const answers = held();
  render(
    <MantineProvider theme={theme}>
      <RetryAll plan={[{ id: "t-1", limit: 10 }, { id: "t-2", limit: 20 }]} />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Retry all 2 tasks" }));
  const dialog = within(await screen.findByRole("dialog"));
  const confirm = dialog.getByRole("button", { name: "Retry all 2 tasks" });
  fireEvent.click(confirm);
  expect(confirm.getAttribute("data-loading")).toBe("true");
  answers[0]();
  await waitFor(() => expect(answers).toHaveLength(2));
  answers[1]();
  const failed = await dialog.findByTestId("confirm-failed");
  expect(failed.textContent).toContain("The task is running.");
  expect(failed.textContent).toContain(RETRIED_ONE);
});

// Retries that went through changed things, so a refusal after them never says that nothing changed (PartlyDone,
// action.ts): it says how many went through, and what to press for the rest.
test("Retry all refused after two retries says two went through, and never that nothing changed", async () => {
  const answers = held(2);
  render(
    <MantineProvider theme={theme}>
      <RetryAll plan={[{ id: "t-1", limit: 10 }, { id: "t-2", limit: 20 }, { id: "t-3", limit: 30 }]} />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Retry all 3 tasks" }));
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.click(dialog.getByRole("button", { name: "Retry all 3 tasks" }));
  for (const n of [1, 2, 3]) {
    await waitFor(() => expect(answers).toHaveLength(n));
    answers[n - 1]();
  }
  const failed = await dialog.findByTestId("confirm-failed");
  expect(failed.textContent).toContain("Only part of it happened");
  expect(failed.textContent).toContain("The task is running.");
  expect(failed.textContent).toContain("Muxxy retried 2 of 3 tasks, then stopped. Press Retry all again for the rest.");
  expect(failed.textContent).not.toContain("Nothing changed");
  expect(failed.textContent).not.toContain("That did not happen");
});

test("the Configuration remedy says Change to a viewer who changes the kind and See to one who reads it", () => {
  const CONFIG: Diagnosis = { kind: "refused_no_checks", summary: "s", cause: "c", fix: "f", remedies: ["config"], detail: "" };
  show(TASKS, CONFIG, accessOf({ areas: { repos: "read" } }));
  const link = screen.getByTestId("config-link");
  expect(link.textContent).toBe("See Repositories in Configuration");
  expect(link.getAttribute("href")).toBe("/config?kind=repos");
});

test.each([
  ["limit", "Harness profiles", "profiles"],
  ["config", "Harness profiles", "profiles"],
  ["grant_refused", "AI models", "ai_models"],
])("a %s failure's link to %s shows to who can open that page, and a regular user gets none", (kind, page, area) => {
  const CONFIG: Diagnosis = { kind, summary: "s", cause: "c", fix: "f", remedies: ["config"], detail: "" };
  // A regular user reads neither page (access_levels.py).
  show(TASKS, CONFIG, accessOf({ areas: { own_goal: "change", task_policy: "read", repos: "read" } }));
  expect(screen.queryByTestId("config-link")).toBeNull();
  expect(screen.queryByText(new RegExp(page))).toBeNull();
  cleanup();
  show(TASKS, CONFIG, accessOf({ areas: { [area]: "read" } }));
  expect(screen.getByTestId("config-link").textContent).toBe(`See ${page} in Configuration`);
  expect(screen.getByTestId("config-link").getAttribute("href")).toBe(`/config?kind=${area}`);
});
