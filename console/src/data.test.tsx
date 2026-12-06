import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { changed, forget, useData } from "./data";

afterEach(() => {
  forget();
  vi.useRealTimers();
});

function Shows({ name, load }: { name: string; load: () => Promise<string> }) {
  const { data, error, loading } = useData("thing", load);
  return <p data-testid={name}>{loading ? "loading" : error ? `${data ?? "nothing"} (${error})` : data}</p>;
}

test("two pages showing one key share one read, and change together", async () => {
  let n = 0;
  const load = vi.fn(async () => `read ${++n}`);
  render(
    <>
      <Shows name="a" load={load} />
      <Shows name="b" load={load} />
    </>,
  );
  expect(screen.getByTestId("a").textContent).toBe("loading");
  await waitFor(() => expect(screen.getByTestId("a").textContent).toBe("read 1"));
  expect(screen.getByTestId("b").textContent).toBe("read 1");
  expect(load).toHaveBeenCalledTimes(1);

  await act(() => changed("thing"));
  expect(screen.getByTestId("a").textContent).toBe("read 2");
  expect(screen.getByTestId("b").textContent).toBe("read 2");
  expect(load).toHaveBeenCalledTimes(2);
});

test("a read that fails keeps what was shown and gives the reason", async () => {
  let fail = false;
  const load = async () => {
    if (fail) throw new Error("the planner is down");
    return "the list";
  };
  render(<Shows name="a" load={load} />);
  await waitFor(() => expect(screen.getByTestId("a").textContent).toBe("the list"));
  fail = true;
  await act(() => changed("thing"));
  expect(screen.getByTestId("a").textContent).toMatch(/^the list \(.+\)$/);
});

test("changed reads again the keys under a name, and only those a page shows", async () => {
  const one = vi.fn(async () => "one");
  const other = vi.fn(async () => "other");
  function Goal() {
    return <p>{useData("goal:g-1", one).data}</p>;
  }
  function Tasks() {
    return <p>{useData("tasks", other).data}</p>;
  }
  render(
    <>
      <Goal />
      <Tasks />
    </>,
  );
  await waitFor(() => expect(one).toHaveBeenCalledTimes(1));
  await act(() => changed("goal"));
  expect(one).toHaveBeenCalledTimes(2);
  expect(other).toHaveBeenCalledTimes(1);
});

test("a key read every so often is read again while a page shows it, and not after", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => "x");
  function Polls() {
    return <p>{useData("polled", load, 1000).data}</p>;
  }
  const shown = render(<Polls />);
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect(load).toHaveBeenCalledTimes(3);
  shown.unmount();
  await act(() => vi.advanceTimersByTimeAsync(3000));
  expect(load).toHaveBeenCalledTimes(3);
});

// Files that still read on a timer of their own. The list only shrinks: read with useData, then take the
// file out. A timer that only draws a clock stays, and is listed in CLOCKS.
const NOT_MOVED = new Set([
  "components/Inbox.tsx",
  "components/NavTree.tsx",
  "components/NewVersion.tsx",
  "components/Outside.tsx",
  "features/admin/LogsPage.tsx",
  "features/goals/GoalPage.tsx",
  "features/goals/GoalPlan.tsx",
  "features/goals/PlannerUpdates.tsx",
  "features/goals/tabs/WorkTab.tsx",
  "features/overview/WorkReport.tsx",
  "features/overview/needsYou.ts",
  "features/tasks/Checks.tsx",
  "features/tasks/TaskPath.tsx",
  "features/tasks/budgetAnswer.ts",
  "features/tasks/reviewing.tsx",
]);
const CLOCKS = new Set(["features/goals/RunningTimer.tsx"]);

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

test("only data.ts reads on a timer", () => {
  const found = new Set(
    Object.entries(sources)
      .filter(([path, text]) => !/\.test\./.test(path) && /\bsetInterval\(/.test(text))
      .map(([path]) => path.replace("/src/", ""))
      .filter((path) => path !== "data.ts" && !CLOCKS.has(path)),
  );
  expect([...found].filter((path) => !NOT_MOVED.has(path)), "read it with useData (data.ts)").toEqual([]);
  expect([...NOT_MOVED].filter((path) => !found.has(path)), "take what has moved out of NOT_MOVED").toEqual([]);
});
