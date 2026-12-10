import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { KINDS, read, retries, type Read, type Rows } from "./client";
import { Refreshing, REFRESHING_AFTER_MS } from "./components/Refreshing";
import { MantineProvider } from "@mantine/core";
import { theme } from "./theme";
import { changed, DOWN_MS, forget, LATE_AFTER_MS, put, putRow, READ_AGAIN_MS, readNow, rowsAre, streamIs, useData, useLate, useReread } from "./data";

// What the service answers at each path, and every path asked for, in order.
const answers = new Map<string, () => unknown>();
let asked: string[] = [];
const times = (path: string) => asked.filter((p) => p === path).length;
const NOT_OK = Symbol("refused");
const refuse = (detail: string) => ({ [NOT_OK]: detail });

beforeEach(() => {
  asked = [];
  answers.clear();
  retries.baseMs = 0;
  vi.stubGlobal("fetch", async (path: string) => {
    asked.push(String(path));
    const answer = await answers.get(String(path))?.();
    const refused = (answer as { [NOT_OK]?: string } | undefined)?.[NOT_OK];
    if (answer === undefined || refused) return new Response(JSON.stringify({ detail: refused ?? "not here" }), { status: 400 });
    return new Response(JSON.stringify(answer), { status: 200 });
  });
});

afterEach(() => {
  forget();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function Shows({ name, of }: { name: string; of: Read<any> | null }) {
  const { data, error, loading, refreshing } = useData(of);
  return <p data-testid={name}>{loading ? "loading" : `${JSON.stringify(data)}${error ? ` (${error})` : ""}${refreshing ? " again" : ""}`}</p>;
}
const text = (name: string) => screen.getByTestId(name).textContent;

// A promise a test ends when it chooses, for an answer held back.
function held<T>(): { promise: Promise<T>; give: (value: T) => void } {
  let give!: (value: T) => void;
  return { promise: new Promise<T>((done) => (give = done)), give };
}

const SETTINGS = read<string>("/settings", { on: ["config"] });
const USERS = read<string>("/users", { on: ["users"] });

test("two parts showing one read share one read, and change together", async () => {
  let value = "one";
  answers.set("/settings", () => value);
  render(<><Shows name="a" of={SETTINGS} /><Shows name="b" of={read<string>("/settings", { on: ["config"] })} /></>);
  await waitFor(() => expect(text("a")).toBe('"one"'));
  expect(text("b")).toBe('"one"');
  expect(times("/settings")).toBe(1);
  value = "two";
  await act(() => changed({ kinds: ["config"] }));
  expect(text("a")).toBe('"two"');
  expect(text("b")).toBe('"two"');
  expect(times("/settings")).toBe(2);
});

test("eight parts showing one read make one request", async () => {
  answers.set("/settings", () => "s");
  render(<>{Array.from({ length: 8 }, (_, i) => <Shows key={i} name={`p${i}`} of={read<string>("/settings", { on: ["config"] })} />)}</>);
  await waitFor(() => expect(text("p7")).toBe('"s"'));
  expect(times("/settings")).toBe(1);
});

test("a page cannot run a described read itself", () => {
  // @ts-expect-error A description is no promise: only the store runs it (useData).
  expect(() => SETTINGS.then(() => undefined)).toThrow();
});

test("a part shows that it is being read again once that takes a moment", async () => {
  vi.useFakeTimers();
  const marker = (on: boolean) => <MantineProvider theme={theme} env="test"><Refreshing on={on} /></MantineProvider>;
  const { rerender } = render(marker(false));
  expect(screen.queryByTestId("refreshing")).toBeNull();
  rerender(marker(true));
  await act(() => vi.advanceTimersByTimeAsync(REFRESHING_AFTER_MS - 50));
  expect(screen.queryByTestId("refreshing")).toBeNull();
  await act(() => vi.advanceTimersByTimeAsync(100));
  expect(screen.getByTestId("refreshing")).toBeTruthy();
  rerender(marker(false));
  expect(screen.queryByTestId("refreshing")).toBeNull();
});

test("a change reads only what its kinds touch, and nothing no part shows", async () => {
  answers.set("/settings", () => "s");
  answers.set("/users", () => "u");
  const page = render(<><Shows name="s" of={SETTINGS} /><Shows name="u" of={USERS} /></>);
  await waitFor(() => expect(text("u")).toBe('"u"'));
  await act(() => changed({ kinds: ["users"] }));
  expect([times("/settings"), times("/users")]).toEqual([1, 2]);
  await act(() => changed([{ kinds: ["task", "needs"] }, { kinds: ["spend"], goal: "g-1" }]));
  expect([times("/settings"), times("/users")]).toEqual([1, 2]);
  // A read on no screen is not read. The part that shows it next reads it then.
  page.rerender(<Shows name="s" of={SETTINGS} />);
  await act(() => changed({ kinds: ["users"] }));
  expect(times("/users")).toBe(2);
  page.rerender(<><Shows name="s" of={SETTINGS} /><Shows name="u" of={USERS} /></>);
  await waitFor(() => expect(times("/users")).toBe(3));
});

test("a change that names a goal or a task leaves a read about another alone", async () => {
  const spend = (goal: string) => read<string>(`/goals/${goal}/spend`, { on: ["spend", "task"], goal });
  const checks = (task: string) => read<string>(`/pulls/${task}/checks`, { on: ["task"], task });
  for (const path of ["/goals/g-1/spend", "/goals/g-2/spend", "/pulls/t-1/checks", "/pulls/t-2/checks"]) answers.set(path, () => path);
  render(<><Shows name="g1" of={spend("g-1")} /><Shows name="g2" of={spend("g-2")} /><Shows name="t1" of={checks("t-1")} /><Shows name="t2" of={checks("t-2")} /></>);
  await waitFor(() => expect(asked).toHaveLength(4));
  await act(() => changed({ kinds: ["task"], task: "t-1", goal: "g-1" }));
  expect(asked.slice(4).sort()).toEqual(["/goals/g-1/spend", "/pulls/t-1/checks"]);
  // A change that names no goal touches every goal's read of that kind.
  await act(() => changed({ kinds: ["spend"] }));
  expect(asked.slice(6).sort()).toEqual(["/goals/g-1/spend", "/goals/g-2/spend"]);
});

test("a change heard during a read is followed by one more read, however many are heard", async () => {
  const first = held<string>();
  let answer: () => unknown = () => first.promise;
  answers.set("/settings", () => answer());
  render(<Shows name="a" of={SETTINGS} />);
  await waitFor(() => expect(times("/settings")).toBe(1));
  // The read has left: it may hold the state from before these changes.
  answer = () => "after";
  let done = false;
  await act(async () => {
    void changed({ kinds: ["config"] });
    void changed({ kinds: ["config"] });
    void changed({ kinds: ["config"] }).then(() => (done = true));
    await Promise.resolve();
  });
  expect(times("/settings")).toBe(1);
  expect(done).toBe(false);
  await act(async () => first.give("before"));
  await waitFor(() => expect(text("a")).toBe('"after"'));
  expect(times("/settings")).toBe(2);
  expect(done).toBe(true);
});

test("changes heard in the same turn as a read make no second read", async () => {
  answers.set("/settings", () => "s");
  render(<Shows name="a" of={SETTINGS} />);
  await waitFor(() => expect(text("a")).toBe('"s"'));
  await act(() => Promise.all([changed({ kinds: ["config"] }), changed({ kinds: ["config"] }), readNow(SETTINGS)]));
  expect(times("/settings")).toBe(2);
});

test("a read that fails keeps what was shown and gives the reason", async () => {
  let answer: unknown = "kept";
  answers.set("/settings", () => answer);
  render(<Shows name="a" of={SETTINGS} />);
  await waitFor(() => expect(text("a")).toBe('"kept"'));
  answer = refuse("The settings could not be read. Try again.");
  await act(() => changed({ kinds: ["config"] }));
  expect(text("a")).toBe('"kept" (The settings could not be read. Try again.)');
  answer = "new";
  await act(() => changed({ kinds: ["config"] }));
  expect(text("a")).toBe('"new"');
});

test("an answer the store cannot hold fails the read, and what was shown stays", async () => {
  const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
  let answer: unknown = { items: [{ id: "t-1" }], total: 1 };
  answers.set("/list", () => answer);
  const list = read<{ items: { id: string }[]; total: number }>("/list", { on: ["task"], rows: { kind: "task", holds: () => true, of: (page) => page.items, put: (page) => page } });
  render(<Shows name="a" of={list} />);
  await waitFor(() => expect(text("a")).toContain("t-1"));
  answer = { total: 1 };
  await act(() => changed({ kinds: ["task"] }));
  expect(text("a")).toContain("t-1");
  expect(text("a")).toContain("(");
  expect(quiet).toHaveBeenCalledTimes(1);
  quiet.mockRestore();
});

test("a read that failed is read again after a while, while a part shows it, and not after", async () => {
  vi.useFakeTimers();
  let answer: unknown = refuse("The settings could not be read. Try again.");
  answers.set("/settings", () => answer);
  const page = render(<Shows name="a" of={SETTINGS} />);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(text("a")).toBe("null (The settings could not be read. Try again.)");
  await act(() => vi.advanceTimersByTimeAsync(READ_AGAIN_MS));
  expect(times("/settings")).toBe(2);
  answer = "s";
  await act(() => vi.advanceTimersByTimeAsync(READ_AGAIN_MS));
  expect(text("a")).toBe('"s"');
  await act(() => vi.advanceTimersByTimeAsync(10 * READ_AGAIN_MS));
  expect(times("/settings")).toBe(3);
  answer = refuse("No.");
  await act(() => changed({ kinds: ["config"] }));
  page.unmount();
  await act(() => vi.advanceTimersByTimeAsync(10 * READ_AGAIN_MS));
  expect(times("/settings")).toBe(4);
});

test("what is shown says it is being read again until the read lands", async () => {
  answers.set("/settings", () => "s");
  render(<Shows name="a" of={SETTINGS} />);
  await waitFor(() => expect(text("a")).toBe('"s"'));
  const second = held<string>();
  answers.set("/settings", () => second.promise);
  await act(async () => {
    void changed({ kinds: ["config"] });
    await Promise.resolve();
  });
  expect(text("a")).toBe('"s" again');
  await act(async () => second.give("t"));
  await waitFor(() => expect(text("a")).toBe('"t"'));
});

test("with the stream up, an hour passes with no read", async () => {
  vi.useFakeTimers();
  answers.set("/settings", () => "s");
  answers.set("/users", () => "u");
  render(<><Shows name="s" of={SETTINGS} /><Shows name="u" of={USERS} /></>);
  await act(() => vi.advanceTimersByTimeAsync(10));
  act(() => streamIs(true));
  await act(() => vi.advanceTimersByTimeAsync(10));
  const before = asked.length;
  await act(() => vi.advanceTimersByTimeAsync(60 * 60 * 1000));
  expect(asked.length).toBe(before);
});

test("a read with a pace is read on it while a part shows it, at the fastest pace asked, and not after", async () => {
  vi.useFakeTimers();
  answers.set("/checks", () => "c");
  const checks = (ms: number) => read<string>("/checks", { on: ["task"], every: { ms, why: "the checks run on another system" } });
  const page = render(<Shows name="a" of={checks(1000)} />);
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect(times("/checks")).toBe(3);
  // The same part asks for a slower pace, as a task's checks do once all have ended.
  page.rerender(<Shows name="a" of={checks(5000)} />);
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(times("/checks")).toBe(4);
  // Two parts at two paces: the faster is kept.
  page.rerender(<><Shows name="a" of={checks(5000)} /><Shows name="b" of={checks(1000)} /></>);
  await act(() => vi.advanceTimersByTimeAsync(3000));
  expect(times("/checks")).toBe(7);
  page.rerender(<Shows name="a" of={null} />);
  expect(text("a")).toBe("null");
  await act(() => vi.advanceTimersByTimeAsync(20_000));
  expect(times("/checks")).toBe(7);
});

test("a tab out of view notes what changed and reads it when looked at, except what the person is notified of", async () => {
  answers.set("/settings", () => "s");
  answers.set("/users", () => "u");
  answers.set("/needs", () => "n");
  const needs = read<string>("/needs", { on: ["needs"], always: true });
  render(<><Shows name="s" of={SETTINGS} /><Shows name="u" of={USERS} /><Shows name="n" of={needs} /></>);
  await waitFor(() => expect(asked).toHaveLength(3));
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  await act(() => changed([{ kinds: ["config"] }, { kinds: ["needs"] }]));
  expect([times("/settings"), times("/users"), times("/needs")]).toEqual([1, 1, 2]);
  hidden.mockRestore();
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await Promise.resolve();
  });
  await waitFor(() => expect(times("/settings")).toBe(2));
  expect(times("/users")).toBe(1);
});

// A task's row and the lists of tasks, described as the API module describes them.
interface Task {
  id: string;
  status: string;
  title: string;
}
const task = (id: string) => read<Task>(`/tasks/${id}`, { on: ["task"], task: id, row: "task" });
function tasks(status: string): Read<{ items: Task[]; total: number }> {
  const rows: Rows<{ items: Task[]; total: number }> = {
    kind: "task",
    holds: (row: Task) => row.status === status,
    of: (page) => page.items,
    put: (page, items) => ({ items: items as Task[], total: page.total - (page.items.length - items.length) }),
  };
  return read(`/tasks?status=${status}`, { on: ["task"], rows });
}
const T1: Task = { id: "t-1", status: "queued", title: "One" };
const T2: Task = { id: "t-2", status: "queued", title: "Two" };
const page = (...items: Task[]) => ({ items, total: items.length });

function Rows() {
  return <><Shows name="queued" of={tasks("queued")} /><Shows name="running" of={tasks("running")} /><Shows name="one" of={task("t-1")} /></>;
}

test("a row that arrives shows in every list holding it, leaves a list it no longer belongs in, and a list that lacks it is read", async () => {
  rowsAre("task", task);
  answers.set("/tasks?status=queued", () => page(T1, T2));
  answers.set("/tasks?status=running", () => page());
  answers.set("/tasks/t-1", () => T1);
  render(<Rows />);
  await waitFor(() => expect(asked).toHaveLength(3));
  // A send's answer: the task now runs. The service's lists agree by the time anything reads them.
  const running = { ...T1, status: "running" };
  answers.set("/tasks?status=queued", () => page(T2));
  answers.set("/tasks?status=running", () => page(running));
  await act(async () => putRow("task", running));
  await waitFor(() => expect(text("running")).toBe(JSON.stringify(page(running))));
  expect(text("queued")).toBe(JSON.stringify(page(T2)));
  expect(text("one")).toBe(JSON.stringify(running));
  // Only the list that lacked the row was read: the order and the page are the service's.
  expect(asked.slice(3)).toEqual(["/tasks?status=running"]);
});

test("a change that names a task reads that task's row once, and no list", async () => {
  rowsAre("task", task);
  answers.set("/tasks?status=queued", () => page(T1, T2));
  answers.set("/tasks?status=running", () => page());
  answers.set("/tasks/t-1", () => T1);
  render(<Rows />);
  await waitFor(() => expect(asked).toHaveLength(3));
  const renamed = { ...T1, title: "One, renamed" };
  answers.set("/tasks/t-1", () => renamed);
  await act(() => changed([{ kinds: ["task", "needs"], task: "t-1", goal: "g-1" }, { kinds: ["task"], task: "t-1", goal: "g-1" }]));
  expect(asked.slice(3)).toEqual(["/tasks/t-1"]);
  expect(text("queued")).toBe(JSON.stringify(page(renamed, T2)));
  expect(text("one")).toBe(JSON.stringify(renamed));
  // A change of tasks that names none reads the lists.
  await act(() => changed({ kinds: ["task"], goal: "g-1" }));
  expect(asked.slice(4).sort()).toEqual(["/tasks/t-1", "/tasks?status=queued", "/tasks?status=running"]);
});

test("a row from a read that began earlier never replaces one from a read that began later", async () => {
  rowsAre("task", task);
  const slow = held<{ items: Task[]; total: number }>();
  answers.set("/tasks?status=queued", () => slow.promise);
  answers.set("/tasks/t-1", () => T1);
  render(<><Shows name="queued" of={tasks("queued")} /><Shows name="one" of={task("t-1")} /></>);
  await waitFor(() => expect(text("one")).toBe(JSON.stringify(T1)));
  // The list's read left before this answer came back from a send.
  const renamed = { ...T1, title: "One, renamed" };
  act(() => put(task("t-1"), renamed));
  await act(async () => slow.give(page(T1, T2)));
  await waitFor(() => expect(text("queued")).toBe(JSON.stringify(page(renamed, T2))));
  expect(text("one")).toBe(JSON.stringify(renamed));
});

test("a list on its first read is read again whole when a change names a row it may lack", async () => {
  rowsAre("task", task);
  const first = held<{ items: Task[]; total: number }>();
  answers.set("/tasks?status=queued", () => first.promise);
  answers.set("/tasks/t-1", () => T1);
  render(<Shows name="queued" of={tasks("queued")} />);
  await waitFor(() => expect(times("/tasks?status=queued")).toBe(1));
  // The list's answer left the service before t-1 was made; the change of t-1 comes while it is on its way.
  let told!: Promise<void>;
  act(() => {
    told = changed({ kinds: ["task"], task: "t-1" });
  });
  answers.set("/tasks?status=queued", () => page(T1, T2));
  first.give(page(T2));
  await act(() => told);
  expect(text("queued")).toBe(JSON.stringify(page(T1, T2)));
  expect(times("/tasks?status=queued")).toBe(2);
});

test("a row read alone that fails reads the lists that hold it whole", async () => {
  rowsAre("task", task);
  answers.set("/tasks?status=queued", () => page(T1, T2));
  answers.set("/tasks/t-1", () => refuse("The task service did not answer."));
  render(<Shows name="queued" of={tasks("queued")} />);
  await waitFor(() => expect(text("queued")).toBe(JSON.stringify(page(T1, T2))));
  const renamed = { ...T1, title: "One, renamed" };
  answers.set("/tasks?status=queued", () => page(renamed, T2));
  await act(() => changed({ kinds: ["task"], task: "t-1" }));
  await waitFor(() => expect(text("queued")).toBe(JSON.stringify(page(renamed, T2))));
  expect(asked.slice(1)).toEqual(["/tasks/t-1", "/tasks?status=queued"]);
});

test("a read that left before a send's answer was put in does not replace it", async () => {
  const slow = held<string>();
  answers.set("/settings", () => "before");
  render(<Shows name="s" of={SETTINGS} />);
  await waitFor(() => expect(text("s")).toBe('"before"'));
  answers.set("/settings", () => slow.promise);
  let told!: Promise<void>;
  act(() => {
    told = changed({ kinds: ["config"] });
  });
  await waitFor(() => expect(times("/settings")).toBe(2));
  act(() => put(SETTINGS, "sent"));
  slow.give("before");
  await act(() => told);
  expect(text("s")).toBe('"sent"');
});

test("a list whose rows only the service picks shows each row's news, and a change of its kind reads it", async () => {
  rowsAre("task", task);
  const mine = read<{ items: Task[]; total: number }>("/tasks?has_it=operator", { on: ["task"], rows: { kind: "task", of: (page) => page.items, put: (page, items) => ({ ...page, items: items as Task[] }) } });
  answers.set("/tasks?has_it=operator", () => page(T1));
  answers.set("/tasks/t-1", () => T1);
  render(<Shows name="mine" of={mine} />);
  await waitFor(() => expect(text("mine")).toBe(JSON.stringify(page(T1))));
  const renamed = { ...T1, title: "One, renamed" };
  act(() => void putRow("task", renamed));
  expect(text("mine")).toBe(JSON.stringify(page(renamed)));
  // A row it lacks is not its to place.
  act(() => void putRow("task", T2));
  expect(text("mine")).toBe(JSON.stringify(page(renamed)));
  expect(times("/tasks?has_it=operator")).toBe(1);
  // Whether a changed task now belongs in it is the service's to say.
  await act(() => changed({ kinds: ["task"], task: "t-2" }));
  expect(times("/tasks?has_it=operator")).toBe(2);
  expect(times("/tasks/t-2")).toBe(0);
});

test("two lists holding the same rows do not read each other again", async () => {
  rowsAre("task", task);
  const other = read<{ items: Task[]; total: number }>("/tasks?status=queued&limit=1", { on: ["task"], rows: tasks("queued").about.rows });
  answers.set("/tasks?status=queued", () => page(T1, T2));
  answers.set("/tasks?status=queued&limit=1", () => ({ items: [T1], total: 2 }));
  render(<><Shows name="all" of={tasks("queued")} /><Shows name="first" of={other} /></>);
  await waitFor(() => expect(asked).toHaveLength(2));
  await act(() => changed({ kinds: ["task"] }));
  await act(() => Promise.resolve());
  expect(asked).toHaveLength(4);
});

function LateLine() {
  return <p data-testid="late">{useLate() ? "late" : "on time"}</p>;
}

test("a stream that opens reads everything shown once, and while it is down everything is read on one pace", async () => {
  vi.useFakeTimers();
  answers.set("/settings", () => "s");
  answers.set("/users", () => "u");
  render(<><Shows name="s" of={SETTINGS} /><Shows name="u" of={USERS} /><LateLine /></>);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(asked).toHaveLength(2);
  act(() => streamIs(true));
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(asked).toHaveLength(4);
  // It drops, and opens again within a few seconds, as a deploy's restart makes it: nothing says late.
  act(() => streamIs(false));
  await act(() => vi.advanceTimersByTimeAsync(LATE_AFTER_MS - 1000));
  expect(text("late")).toBe("on time");
  act(() => streamIs(true));
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(asked).toHaveLength(6);
  // It stays down: the frame says so, and everything shown is read on the one pace.
  act(() => streamIs(false));
  act(() => streamIs(false));
  await act(() => vi.advanceTimersByTimeAsync(LATE_AFTER_MS));
  expect(text("late")).toBe("late");
  await act(() => vi.advanceTimersByTimeAsync(2 * DOWN_MS - LATE_AFTER_MS));
  expect(asked).toHaveLength(10);
  act(() => streamIs(true));
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(text("late")).toBe("on time");
  expect(asked).toHaveLength(12);
  await act(() => vi.advanceTimersByTimeAsync(10 * DOWN_MS));
  expect(asked).toHaveLength(12);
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

const files = Object.fromEntries(Object.entries(sources).filter(([path]) => !/\.test\./.test(path)).map(([path, text]) => [path.replace("/src/", ""), text]));
const having = (pattern: RegExp, skip: string[] = []) => Object.keys(files).filter((path) => !skip.includes(path) && pattern.test(files[path])).sort();

// The files that still run a read themselves, outside the store. The list only shrinks: a part that moves shows
// its read with `useData(api.member())` and leaves it.
const NOT_MOVED = [
  "App.tsx",
  "components/CommandPalette.tsx",
  "components/Footer.tsx",
  "components/Inbox.tsx",
  "components/NewVersion.tsx",
  "components/TaskName.tsx",
  "components/TileGrid.tsx",
  "features/admin/AdminPages.tsx",
  "features/admin/Decisions.tsx",
  "features/admin/HealthPage.tsx",
  "features/admin/LogsPage.tsx",
  "features/admin/ReviewersPage.tsx",
  "features/admin/UsersPage.tsx",
  "features/auth/SignIn.tsx",
  "features/config/AiModelsView.tsx",
  "features/config/ClassifierFields.tsx",
  "features/config/ConfigPage.tsx",
  "features/config/ProfilesView.tsx",
  "features/config/ReposView.tsx",
  "features/config/SkillsView.tsx",
  "features/config/SystemHealthView.tsx",
  "features/github/GitHubConnect.tsx",
  "features/goals/ActsAs.tsx",
  "features/goals/AlreadyDone.tsx",
  "features/goals/CancelGoal.tsx",
  "features/goals/ChangeGoal.tsx",
  "features/goals/GoalFields.tsx",
  "features/goals/GoalPage.tsx",
  "features/goals/GoalPlan.tsx",
  "features/goals/GoalsPage.tsx",
  "features/goals/IssuesPicker.tsx",
  "features/goals/LabelField.tsx",
  "features/goals/LeftOpenIssues.tsx",
  "features/goals/NewGoal.tsx",
  "features/goals/NotReady.tsx",
  "features/goals/PlannerUpdates.tsx",
  "features/goals/SetAside.tsx",
  "features/goals/SpecField.tsx",
  "features/goals/SpecView.tsx",
  "features/goals/StartAfter.tsx",
  "features/goals/Unstick.tsx",
  "features/goals/budget.tsx",
  "features/goals/needActions.tsx",
  "features/goals/tabs/PlanTab.tsx",
  "features/goals/tabs/SettingsTab.tsx",
  "features/overview/GettingStarted.tsx",
  "features/overview/Overview.tsx",
  "features/overview/WorkReport.tsx",
  "features/performance/GoalCosts.tsx",
  "features/performance/KeyNumbers.tsx",
  "features/performance/MetricChart.tsx",
  "features/performance/PerformancePage.tsx",
  "features/performance/RecordsStart.tsx",
  "features/plan/PlanPage.tsx",
  "features/repos/Activity.tsx",
  "features/repos/ReposPage.tsx",
  "features/repos/health.ts",
  "features/settings/RepoSettings.tsx",
  "features/settings/SettingsPage.tsx",
  "features/settings/TrackerDefaults.tsx",
  "features/setup/Setup.tsx",
  "features/setup/state.ts",
  "features/tasks/Attempts.tsx",
  "features/tasks/BudgetHold.tsx",
  "features/tasks/Changes.tsx",
  "features/tasks/OperatorReview.tsx",
  "features/tasks/SpendReport.tsx",
  "features/tasks/TaskPage.tsx",
  "features/tasks/TasksPage.tsx",
  "features/tasks/WaitingToStart.tsx",
  "features/tasks/WorkflowApproval.tsx",
  "features/trackers/GoalTrackerFields.tsx",
  "features/trackers/TrackersView.tsx",
  "features/trackers/refs.ts",
];

test("no new file runs a read outside the store", () => {
  const found = having(/\bnotMoved\(/, ["client.ts"]);
  expect(found.filter((path) => !NOT_MOVED.includes(path)), "show the read with useData(api.member()) (data.ts)").toEqual([]);
  expect(NOT_MOVED.filter((path) => !found.includes(path)), "moved to the store: take it off NOT_MOVED").toEqual([]);
});

// The files that still run a send themselves, with a busy flag of their own. The list only shrinks: a control
// that moves runs its send through useAction (action.ts), or is ActionButton, ConfirmButton or InlineField.
const SENDS_NOT_MOVED = [
  "App.tsx",
  "changes.ts",
  "components/KillSwitch.tsx",
  "components/ViewAs.tsx",
  "features/admin/ScalePage.tsx",
  "features/admin/UsersPage.tsx",
  "features/auth/SignIn.tsx",
  "features/config/ConfigPage.tsx",
  "features/config/SkillsView.tsx",
  "features/github/GitHubConnect.tsx",
  "features/goals/ActsAs.tsx",
  "features/goals/budget.tsx",
  "features/goals/ChangeGoal.tsx",
  "features/goals/DeleteCanceled.tsx",
  "features/goals/FixIssue.tsx",
  "features/goals/GoalPage.tsx",
  "features/goals/GoalPlan.tsx",
  "features/goals/ImproveGoal.tsx",
  "features/goals/LeftOpenIssues.tsx",
  "features/goals/NewGoal.tsx",
  "features/goals/NotReady.tsx",
  "features/goals/PlannerUpdates.tsx",
  "features/goals/RemoveIssue.tsx",
  "features/goals/SetAside.tsx",
  "features/goals/sizing.tsx",
  "features/goals/SpecDraft.tsx",
  "features/goals/UndoSplit.tsx",
  "features/goals/Unstick.tsx",
  "features/overview/WorkReport.tsx",
  "features/plan/PlanPage.tsx",
  "features/settings/SettingsPage.tsx",
  "features/setup/Setup.tsx",
  "features/tasks/Attempts.tsx",
  "features/tasks/BudgetHold.tsx",
  "features/tasks/Changes.tsx",
  "features/tasks/OperatorReview.tsx",
  "features/tasks/Remedies.tsx",
  "features/tasks/Reviews.tsx",
  "features/tasks/SteerBox.tsx",
  "features/tasks/TaskActions.tsx",
  "features/tasks/TaskManagerPanel.tsx",
  "features/tasks/TaskPage.tsx",
  "features/tasks/TasksPage.tsx",
  "features/tasks/WorkflowApproval.tsx",
  "hooks.ts",
];

test("no new file runs a send outside useAction", () => {
  const found = having(/\bnotMovedSend\(/, ["action.ts"]);
  expect(found.filter((path) => !SENDS_NOT_MOVED.includes(path)), "run the send through useAction (action.ts), or use ActionButton").toEqual([]);
  expect(SENDS_NOT_MOVED.filter((path) => !found.includes(path)), "moved to useAction: take it off SENDS_NOT_MOVED").toEqual([]);
});

test("only useAction runs a described send", () => {
  expect(having(/\btransmit\(/, ["client.ts", "action.ts"]), "run the send through useAction (action.ts)").toEqual([]);
});

test("a control that runs a send shows that it is busy", () => {
  const silent = having(/\buseAction\(\)/, ["action.ts"]).filter((path) => !/\bbusy\b/.test(files[path]));
  expect(silent, "show the action's busy on the control, from the press until the page shows the result").toEqual([]);
});

// The files that still send or hear a signal from before the store: "this goal changed", "the work changed",
// "the plan changed", "read the needs again". The store hears every change itself, so the list only shrinks.
const OLD_SIGNALS = [
  "components/Inbox.tsx",
  "features/admin/HealthPage.tsx",
  "features/goals/ChangeGoal.tsx",
  "features/goals/GoalPage.tsx",
  "features/goals/GoalPlan.tsx",
  "features/goals/NextSteps.tsx",
  "features/goals/NotReady.tsx",
  "features/goals/PlannerUpdates.tsx",
  "features/goals/SetAside.tsx",
  "features/goals/UndoSplit.tsx",
  "features/goals/needActions.tsx",
  "features/goals/tabs/PlanTab.tsx",
  "features/goals/tabs/WorkTab.tsx",
  "features/overview/Overview.tsx",
  "features/overview/WorkReport.tsx",
  "features/plan/PlanPage.tsx",
  "features/repos/Activity.tsx",
  "features/repos/health.ts",
  "features/tasks/TaskPage.tsx",
  "features/tasks/TasksPage.tsx",
];

test("no new file sends or hears a signal from before the store", () => {
  const found = having(/\b(useWorkChanged|useGoalChanged|goalChanged|workChanged|reloadNeeds)\(|PLAN_CHANGED/, ["features/goals/goalSync.ts", "features/overview/needsYou.ts", "changes.ts"]);
  expect(found.filter((path) => !OLD_SIGNALS.includes(path)), "say what changed with changed({ kinds, goal, task }) (data.ts)").toEqual([]);
  expect(OLD_SIGNALS.filter((path) => !found.includes(path)), "moved to the store: take it off OLD_SIGNALS").toEqual([]);
});

// The files that read again on a pace of their own, with a copy of their own. The list only shrinks.
const OWN_PACE = [
  "components/Inbox.tsx",
  "components/NewVersion.tsx",
  "features/admin/LogsPage.tsx",
  "features/goals/GoalPage.tsx",
  "features/goals/GoalPlan.tsx",
  "features/goals/PlannerUpdates.tsx",
  "features/overview/WorkReport.tsx",
  "features/tasks/budgetAnswer.ts",
];

test("no new file reads again on a pace of its own", () => {
  const found = having(/\buseReread\(/, ["data.ts"]);
  expect(found.filter((path) => !OWN_PACE.includes(path)), "describe the read, with its pace and why (client.ts)").toEqual([]);
  expect(OWN_PACE.filter((path) => !found.includes(path)), "moved to the store: take it off OWN_PACE").toEqual([]);
});

test("a read is described where its path is, and only the store runs one", () => {
  const describes = having(/import \{[^}]*\bread\b[^}]*\} from "[./]+client"/);
  expect(describes.filter((path) => path !== "api.ts" && !/^features\/[a-z]+\/api\.ts$/.test(path) && path !== "features/overview/needsYou.ts"), "describe the read in the feature's api.ts").toEqual([]);
  expect(having(/import \{[^}]*\brun\b[^}]*\} from "[./]+client"/), "only data.ts runs a described read").toEqual(["data.ts"]);
});

// The reads an API module still runs with call(): only taskEvents, which reads page after page until it has every
// event, so it is no one read the store can hold. Every other read is described (client.ts `read`).
const NOT_DESCRIBED: Record<string, number> = { "api.ts": 1 };

test("every read in an API module is described", () => {
  const modules = Object.keys(files).filter((path) => path === "api.ts" || /^features\/[a-z]+\/api\.ts$/.test(path));
  const counts: Record<string, number> = {};
  for (const path of modules) {
    const text = files[path];
    let reads = 0;
    for (const found of text.matchAll(/\bcall<[^(]*\(/g)) {
      // The call's own arguments, to its closing parenthesis: a send says its method there.
      let depth = 1;
      let at = found.index + found[0].length;
      while (depth && at < text.length) depth += text[at] === "(" ? 1 : text[at] === ")" ? -1 : 0, at++;
      if (!/method:/.test(text.slice(found.index, at))) reads++;
    }
    if (reads) counts[path] = reads;
  }
  expect(counts, "describe the read with read(path, about) (client.ts)").toEqual(NOT_DESCRIBED);
});

test("every kind of change makes some read out of date", () => {
  const named = new Set<string>();
  for (const [path, text] of Object.entries(files)) {
    if (path !== "api.ts" && !/^features\/[a-z]+\/api\.ts$/.test(path) && path !== "features/overview/needsYou.ts") continue;
    for (const list of text.matchAll(/\bon: \[([^\]]*)\]|: Kind\[\] = \[([^\]]*)\]/g)) for (const kind of (list[1] ?? list[2]).matchAll(/"([a-z]+)"/g)) named.add(kind[1]);
  }
  expect(KINDS.filter((kind) => !named.has(kind)), "a kind no read is on tells the console nothing").toEqual([]);
});
