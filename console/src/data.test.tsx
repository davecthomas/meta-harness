import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { changed, forget, useData, useReread } from "./data";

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

test("a change heard during a read is followed by one more read, however many are heard", async () => {
  // Each read answers when the test lets it, with the state the service had when the read left.
  let state = "old";
  const answers: (() => void)[] = [];
  const load = vi.fn(() => {
    const left = state;
    return new Promise<string>((done) => answers.push(() => done(left)));
  });
  render(<Shows name="a" load={load} />);
  await waitFor(() => expect(load).toHaveBeenCalledTimes(1));
  await act(async () => answers.shift()!());
  expect(screen.getByTestId("a").textContent).toBe("old");

  // A read leaves, then the state changes, and the page hears of the change three times before the answer.
  let landed = false;
  await act(async () => {
    void changed("thing");
    await Promise.resolve();
  });
  expect(load).toHaveBeenCalledTimes(2);
  state = "new";
  await act(async () => {
    void changed("thing");
    void changed("thing");
    void changed("thing").then(() => (landed = true));
    await Promise.resolve();
  });
  // The read in flight left before the change: its answer is the old state, and it is not the last word.
  await act(async () => answers.shift()!());
  expect(screen.getByTestId("a").textContent).toBe("old");
  expect(landed).toBe(false);
  await waitFor(() => expect(load).toHaveBeenCalledTimes(3));
  await act(async () => answers.shift()!());
  expect(screen.getByTestId("a").textContent).toBe("new");
  expect(landed).toBe(true);
  // One more read, not one for each time the change was heard.
  expect(load).toHaveBeenCalledTimes(3);
});

test("changes heard in the same turn as a read make no second read", async () => {
  let n = 0;
  const load = vi.fn(async () => `read ${++n}`);
  render(<Shows name="a" load={load} />);
  await waitFor(() => expect(screen.getByTestId("a").textContent).toBe("read 1"));
  // Several parts answer one change at once: the read that leaves now sees it.
  await act(() => Promise.all([changed("thing"), changed("thing"), changed("thing")]));
  expect(load).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("a").textContent).toBe("read 2");
});

test("a read on its pace during a read makes no second read", async () => {
  vi.useFakeTimers();
  const answers: (() => void)[] = [];
  const load = vi.fn(() => new Promise<string>((done) => answers.push(() => done("read"))));
  function Paced() {
    const { data } = useData("paced", load, 1000);
    return <p>{data ?? "nothing"}</p>;
  }
  render(<Paced />);
  expect(load).toHaveBeenCalledTimes(1);
  // The pace comes round three times while the first read is still out.
  await act(() => vi.advanceTimersByTimeAsync(3100));
  expect(load).toHaveBeenCalledTimes(1);
  await act(async () => answers.shift()!());
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(load).toHaveBeenCalledTimes(1);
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

test("a null key reads nothing, and a page may change its pace", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => "x");
  function Shows({ on, every }: { on: boolean; every: number }) {
    return <p>{useData(on ? "paced" : null, load, every).data}</p>;
  }
  const page = render(<Shows on={false} every={1000} />);
  await act(() => vi.advanceTimersByTimeAsync(3000));
  expect(load).not.toHaveBeenCalled();
  page.rerender(<Shows on every={1000} />);
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect(load).toHaveBeenCalledTimes(3);
  page.rerender(<Shows on every={10_000} />);
  await act(() => vi.advanceTimersByTimeAsync(9000));
  expect(load).toHaveBeenCalledTimes(3);
  page.unmount();
});

test("useReread runs a page's own read on a pace while it is going, and leaves a tab out of view alone", async () => {
  vi.useFakeTimers();
  const reread = vi.fn();
  function Keeps({ going, always = false }: { going: boolean; always?: boolean }) {
    useReread(reread, 1000, going, always);
    return null;
  }
  const page = render(<Keeps going />);
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect(reread).toHaveBeenCalledTimes(2);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(reread).toHaveBeenCalledTimes(2);
  page.rerender(<Keeps going always />);
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(reread).toHaveBeenCalledTimes(3);
  hidden.mockRestore();
  page.rerender(<Keeps going={false} />);
  await act(() => vi.advanceTimersByTimeAsync(3000));
  expect(reread).toHaveBeenCalledTimes(3);
  page.unmount();
});

// A timer that only draws a clock is no read: clock.ts is the hook for one, and these two keep a clock of
// their own. Every read is in data.ts.
const CLOCKS = new Set(["clock.ts", "features/goals/RunningTimer.tsx", "features/goals/planClock.ts"]);

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

test("only data.ts reads on a timer", () => {
  const found = new Set(
    Object.entries(sources)
      .filter(([path, text]) => !/\.test\./.test(path) && /\bsetInterval\(/.test(text))
      .map(([path]) => path.replace("/src/", ""))
      .filter((path) => path !== "data.ts" && !CLOCKS.has(path)),
  );
  expect([...found], "read it with useData, or reread it with useReread (data.ts)").toEqual([]);
});

test("only TaskList draws a table of tasks", () => {
  const found = Object.entries(sources)
    .filter(([path, text]) => !/\.test\./.test(path) && /head=\{\[[^\]]*"Task"[^\]]*"Pull request"/.test(text))
    .map(([path]) => path.replace("/src/", ""))
    .filter((path) => path !== "features/tasks/TaskList.tsx");
  expect(found, "draw the list with TaskList (features/tasks/TaskList.tsx), and add a column there").toEqual([]);
});
