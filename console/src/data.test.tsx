import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { api } from "./api";
import { ApiError, KINDS, read, retries, shows, type Read, type Rows } from "./client";
import { Refreshing, REFRESHING_AFTER_MS } from "./components/Refreshing";
import { UNREACHED } from "./errorText";
import { MantineProvider } from "@mantine/core";
import { fakeTime, pass } from "./testClock";
import { theme } from "./theme";
import { fakeTalk } from "./features/speech/fakeTalk";
import { changed, DOWN_MS, forget, fresh, LATE_AFTER_MS, PAST_DUE_MS, put, putRow, READ_AGAIN_MS, readNow, RENEWED_MS, rowsAre, sent, streamIs, useAsked, useData, useDataEach, useLate } from "./data";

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

test("private searches share only identical bodies, retry like reads and log neither the key nor the body", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const error = vi.spyOn(console, "error").mockImplementation(() => undefined);
  const search = (words: string, before?: number) => read<string>("/search", { on: ["goal"] }, undefined, { words, before });
  let fails = true;
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    asked.push(`${init.method} ${path}`);
    const { words, before } = JSON.parse(String(init.body));
    if (words === "private" && !before && fails) {
      fails = false;
      throw new Error(String(init.body));
    }
    return new Response(JSON.stringify(`${words}:${before ?? "first"}`));
  });
  render(<>
    <Shows name="first" of={search("private")} /><Shows name="same" of={search("private")} />
    <Shows name="older" of={search("private", 20)} /><Shows name="other" of={search("personal")} />
  </>);
  await waitFor(() => expect(text("first")).toBe('"private:first"'));
  expect([text("same"), text("older"), text("other")]).toEqual(['"private:first"', '"private:20"', '"personal:first"']);
  expect(asked).toEqual(Array(4).fill("POST /search"));
  expect(warn).toHaveBeenCalledTimes(1);
  expect(JSON.stringify([warn.mock.calls, error.mock.calls])).not.toMatch(/private|personal/);
  warn.mockRestore();
  error.mockRestore();
});

const FILE = read<string>("/file", { on: [] });

function Asked({ at }: { at: number }) {
  const { data, error } = useAsked(FILE, at);
  return <p data-testid="asked">{data === null && error === null ? "out" : `${data}${error ? ` (${error})` : ""}`}</p>;
}

test("a read the person asked for shows only what a read made since the ask brings", async () => {
  // The store holds a copy from before.
  let answer = held<string>();
  answers.set("/file", () => (times("/file") === 1 ? "old" : answer.promise));
  const before = render(<Shows name="s" of={FILE} />);
  await waitFor(() => expect(text("s")).toBe('"old"'));
  before.unmount();

  const page = render(<Asked at={1} />);
  expect(text("asked")).toBe("out");
  await act(async () => answer.give("new"));
  expect(text("asked")).toBe("new");
  expect(times("/file")).toBe(2);

  // A read that fails says why. Asked again, the store reads it again, and the old failure is not this ask's.
  answers.set("/file", () => refuse("the file is gone"));
  page.rerender(<Asked at={2} />);
  await waitFor(() => expect(text("asked")).toBe("null (the file is gone)"));
  answer = held<string>();
  answers.set("/file", () => answer.promise);
  page.rerender(<Asked at={3} />);
  expect(text("asked")).toBe("out");
  await waitFor(() => expect(times("/file")).toBe(4));
  expect(text("asked")).toBe("out");
  await act(async () => answer.give("back"));
  expect(text("asked")).toBe("back");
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

test("a changed frame for a goal reads again the goal's page and the goal list", async () => {
  const goal = read<string>("/goals/g-1", { on: ["goal"], goal: "g-1", row: "goal" });
  const goals = read<string>("/goals", { on: ["goal"] });
  answers.set("/goals/g-1", () => "one");
  answers.set("/goals", () => "list");
  render(
    <MantineProvider theme={theme}>
      <Shows name="page" of={goal} />
      <Shows name="list" of={goals} />
    </MantineProvider>,
  );
  await waitFor(() => expect(text("page")).toContain("one"));
  await waitFor(() => expect(text("list")).toContain("list"));
  expect([times("/goals/g-1"), times("/goals")]).toEqual([1, 1]);
  const { conversation, started } = fakeTalk({ changed: (what) => void changed(what) });
  conversation.press();
  const socket = await started();
  await act(async () => {
    socket.hears.frame(JSON.stringify({ type: "changed", goal: "g-1", task: "" }));
  });
  await waitFor(() => expect([times("/goals/g-1"), times("/goals")]).toEqual([2, 2]));
});

function ShowsEach({ of }: { of: Read<any>[] }) {
  const each = useDataEach(of);
  return <p data-testid="each">{each.map((d) => (d.loading ? "loading" : `${JSON.stringify(d.data)}${d.error ? ` (${d.error})` : ""}`)).join(" | ")}</p>;
}

test("a part showing several reads shares each with the parts showing it, and a change reads only what it touches", async () => {
  let settings = "one";
  answers.set("/settings", () => settings);
  answers.set("/users", () => "people");
  const page = render(<><ShowsEach of={[SETTINGS, USERS]} /><Shows name="a" of={SETTINGS} /></>);
  await waitFor(() => expect(text("each")).toBe('"one" | "people"'));
  expect(times("/settings")).toBe(1);
  settings = "two";
  await act(() => changed({ kinds: ["config"] }));
  expect(text("each")).toBe('"two" | "people"');
  expect(text("a")).toBe('"two"');
  expect(times("/users")).toBe(1);
  // A read added later is read once it is shown, and the others are not read again.
  answers.set("/third", () => "three");
  page.rerender(<><ShowsEach of={[SETTINGS, USERS, read<string>("/third", { on: ["repo"] })]} /><Shows name="a" of={SETTINGS} /></>);
  await waitFor(() => expect(text("each")).toBe('"two" | "people" | "three"'));
  expect(times("/settings")).toBe(2);
  expect(times("/users")).toBe(1);
});

test("a part showing several reads leaves one it drops, which is then read on no pace and no change, and shows it at once when it is back", async () => {
  vi.useFakeTimers();
  let users = "u";
  answers.set("/settings", () => "s");
  answers.set("/users", () => users);
  const everySecond = (path: string, on: "config" | "users") => read<string>(path, { on: [on], every: { ms: 1000, why: "a test" } });
  const [settings, people] = [everySecond("/settings", "config"), everySecond("/users", "users")];
  const page = render(<ShowsEach of={[settings, people]} />);
  await act(() => vi.advanceTimersByTimeAsync(1500));
  expect([times("/settings"), times("/users")]).toEqual([2, 2]);
  page.rerender(<ShowsEach of={[settings]} />);
  expect(text("each")).toBe('"s"');
  await act(() => vi.advanceTimersByTimeAsync(3000));
  expect([times("/settings"), times("/users")]).toEqual([5, 2]);
  page.rerender(<ShowsEach of={[]} />);
  expect(text("each")).toBe("");
  await act(() => vi.advanceTimersByTimeAsync(3000));
  expect([times("/settings"), times("/users")]).toEqual([5, 2]);
  users = "changed";
  page.rerender(<ShowsEach of={[people]} />);
  expect(text("each")).toBe('"u"');
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(text("each")).toBe('"changed"');
  expect([times("/settings"), times("/users")]).toEqual([5, 3]);
});

test("a part showing several reads follows each one's pace as its description changes it", async () => {
  vi.useFakeTimers();
  answers.set("/settings", () => "s");
  answers.set("/users", () => "u");
  const paced = (ms?: number) => read<string>("/settings", { on: ["config"], every: ms === undefined ? undefined : { ms, why: "a test" } });
  const page = render(<ShowsEach of={[paced(1000), USERS]} />);
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect([times("/settings"), times("/users")]).toEqual([3, 1]);
  page.rerender(<ShowsEach of={[paced(), USERS]} />);
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  expect([times("/settings"), times("/users")]).toEqual([3, 1]);
  page.rerender(<ShowsEach of={[paced(2000), USERS]} />);
  await act(() => vi.advanceTimersByTimeAsync(4500));
  expect([times("/settings"), times("/users")]).toEqual([5, 1]);
});

test("fresh reads again and gives the answer, and a read that fails rejects with why", async () => {
  let answer: unknown = "old";
  answers.set("/settings", () => answer);
  render(<Shows name="a" of={SETTINGS} />);
  await waitFor(() => expect(text("a")).toBe('"old"'));
  answer = "new";
  let got: string | undefined;
  await act(async () => {
    got = await fresh(SETTINGS);
  });
  expect(got).toBe("new");
  expect(text("a")).toBe('"new"');
  answer = refuse("The settings could not be read. Try again.");
  await act(() => expect(fresh(SETTINGS)).rejects.toThrow("The settings could not be read. Try again."));
  expect(text("a")).toBe('"new" (The settings could not be read. Try again.)');
});

function ShowsMore({ of }: { of: Read<any> }) {
  const { error, more } = useData(of);
  return <p data-testid="more">{`${error ?? ""} | ${more ?? ""}`}</p>;
}

test("a read that fails with no answer from the service says the fixed sentence, and keeps what the error said for Details", async () => {
  const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
  let fails = true;
  answers.set("/boom", () => "answer");
  const boom = read<string>("/boom", { on: ["config"] }, (answer) => {
    if (fails) throw new Error("boom");
    return answer as string;
  });
  render(<ShowsMore of={boom} />);
  await waitFor(() => expect(text("more")).toBe(`${UNREACHED} | boom`));
  // fresh rejects with the error the read failed with, so a send's failure keeps it too.
  await act(() => expect(fresh(boom)).rejects.toThrow("boom"));
  fails = false;
  await act(() => changed({ kinds: ["config"] }));
  expect(text("more")).toBe(" | ");
  quiet.mockRestore();
});

test("a read the service refused has nothing more to show, and fresh rejects with the refusal itself", async () => {
  answers.set("/settings", () => refuse("The settings could not be read. Try again."));
  render(<ShowsMore of={SETTINGS} />);
  await waitFor(() => expect(text("more")).toBe("The settings could not be read. Try again. | "));
  await act(() => expect(fresh(SETTINGS)).rejects.toBeInstanceOf(ApiError));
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

test("an answer whose newer one is being built is read again a moment later, until it is the newest", async () => {
  vi.useFakeTimers();
  let answer: unknown = { total: 1, renewing: true };
  answers.set("/settings", () => answer);
  const page = render(<Shows name="a" of={SETTINGS} />);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(text("a")).toBe('{"total":1,"renewing":true}');
  await act(() => vi.advanceTimersByTimeAsync(RENEWED_MS));
  expect(times("/settings")).toBe(2);
  answer = { total: 2 };
  await act(() => vi.advanceTimersByTimeAsync(RENEWED_MS));
  expect(text("a")).toBe('{"total":2}');
  await act(() => vi.advanceTimersByTimeAsync(10 * RENEWED_MS));
  expect(times("/settings")).toBe(3);

  // A tab out of view reads it when it is looked at, and a page no longer shown never does.
  answer = { total: 3, renewing: true };
  await act(() => changed({ kinds: ["config"] }));
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  await act(() => vi.advanceTimersByTimeAsync(10 * RENEWED_MS));
  expect(times("/settings")).toBe(4);
  hidden.mockRestore();
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(10);
  });
  expect(times("/settings")).toBe(5);
  page.unmount();
  await act(() => vi.advanceTimersByTimeAsync(10 * RENEWED_MS));
  expect(times("/settings")).toBe(5);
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

function Keeps({ name, of }: { name: string; of: Read<any> | null }) {
  const { data, error, loading, refreshing } = useData(of, { keep: true });
  return <p data-testid={name}>{loading ? "loading" : `${JSON.stringify(data)}${error ? ` (${error})` : ""}${refreshing ? " again" : ""}`}</p>;
}

const RANGE = (days: number) => read<string>(`/range?days=${days}`, { on: ["spend"] });

test("a part that keeps shows its last answer while a new range is read, and one that does not shows nothing", async () => {
  answers.set("/range?days=7", () => "week");
  const page = render(<><Shows name="plain" of={RANGE(7)} /><Keeps name="kept" of={RANGE(7)} /></>);
  await waitFor(() => expect(text("kept")).toBe('"week"'));
  const month = held<string>();
  answers.set("/range?days=30", () => month.promise);
  page.rerender(<><Shows name="plain" of={RANGE(30)} /><Keeps name="kept" of={RANGE(30)} /></>);
  expect(text("plain")).toBe("loading");
  expect(text("kept")).toBe('"week" again');
  await act(async () => month.give("month"));
  expect(text("plain")).toBe('"month"');
  expect(text("kept")).toBe('"month"');
  expect(times("/range?days=30")).toBe(1);
});

test("a part that keeps shows its last answer with the reason a new range failed, and while it reads nothing", async () => {
  answers.set("/range?days=7", () => "week");
  const page = render(<Keeps name="kept" of={RANGE(7)} />);
  await waitFor(() => expect(text("kept")).toBe('"week"'));
  answers.set("/range?days=30", () => refuse("The costs could not be read."));
  page.rerender(<Keeps name="kept" of={RANGE(30)} />);
  await waitFor(() => expect(text("kept")).toBe('"week" (The costs could not be read.)'));
  // A third range while the second has no answer: the answer shown is still the first's.
  const quarter = held<string>();
  answers.set("/range?days=90", () => quarter.promise);
  page.rerender(<Keeps name="kept" of={RANGE(90)} />);
  expect(text("kept")).toBe('"week" again');
  page.rerender(<Keeps name="kept" of={null} />);
  expect(text("kept")).toBe('"week"');
  page.rerender(<Keeps name="kept" of={RANGE(90)} />);
  await act(async () => quarter.give("quarter"));
  expect(text("kept")).toBe('"quarter"');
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

// An answer that names when it goes out of date, as the end of a hold or of a day is named.
const HOLD = read<{ until: string | null }>("/hold", { on: ["task"], until: (hold) => hold.until });
const at = (ms: number) => new Date(ms).toISOString();

test("a read whose answer names a time is read once then, and never again until the answer names another", async () => {
  vi.useFakeTimers();
  const first = Date.now() + 120_000;
  let until: string | null = at(first);
  answers.set("/hold", () => ({ until }));
  render(<><Shows name="a" of={HOLD} /><Shows name="b" of={HOLD} /></>);
  await act(() => vi.advanceTimersByTimeAsync(120_000));
  expect(times("/hold")).toBe(1);
  // The service still names the time that passed: nothing new is due.
  await act(() => vi.advanceTimersByTimeAsync(PAST_DUE_MS));
  expect(times("/hold")).toBe(2);
  await act(() => vi.advanceTimersByTimeAsync(3_600_000));
  expect(times("/hold")).toBe(2);
  // A change brings another time, and then none.
  until = at(Date.now() + 5000);
  await act(() => changed({ kinds: ["task"] }));
  expect(times("/hold")).toBe(3);
  until = null;
  await act(() => vi.advanceTimersByTimeAsync(5000 + PAST_DUE_MS));
  expect(times("/hold")).toBe(4);
  await act(() => vi.advanceTimersByTimeAsync(3_600_000));
  expect(times("/hold")).toBe(4);
});

test("a time further off than a browser's timer can wait starts no read, and no part showing the read means none either", async () => {
  vi.useFakeTimers();
  answers.set("/hold", () => ({ until: at(Date.now() + 90 * 86_400_000) }));
  const page = render(<Shows name="a" of={HOLD} />);
  await act(() => vi.advanceTimersByTimeAsync(3_600_000));
  expect(times("/hold")).toBe(1);
  answers.set("/hold", () => ({ until: at(Date.now() + 5000) }));
  await act(() => changed({ kinds: ["task"] }));
  expect(times("/hold")).toBe(2);
  page.unmount();
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(times("/hold")).toBe(2);
});

test("a tab out of view reads an answer whose time came meanwhile when it is looked at, and no other", async () => {
  vi.useFakeTimers();
  answers.set("/settings", () => "s");
  answers.set("/hold", () => ({ until: at(first) }));
  const first = Date.now() + 5000;
  render(<><Shows name="hold" of={HOLD} /><Shows name="s" of={SETTINGS} /></>);
  await act(() => vi.advanceTimersByTimeAsync(0));
  const looked = async (away: boolean) => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(away);
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(0);
    });
  };
  // Looked at again before the time: nothing is read.
  await looked(true);
  await looked(false);
  expect(times("/hold")).toBe(1);
  await looked(true);
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(times("/hold")).toBe(1);
  await looked(false);
  expect([times("/hold"), times("/settings")]).toEqual([2, 1]);
  await looked(true);
  await looked(false);
  expect(times("/hold")).toBe(2);
  vi.restoreAllMocks();
});

test("a row that arrives with a time of its own is read again then", async () => {
  vi.useFakeTimers();
  const held = { id: "t-1", until: null as string | null };
  const one = read<typeof held>("/tasks/t-1", { on: ["task"], task: "t-1", row: "task", until: (row) => row.until });
  answers.set("/tasks/t-1", () => held);
  render(<Shows name="one" of={one} />);
  await act(() => vi.advanceTimersByTimeAsync(0));
  await act(() => putRow("task", { ...held, until: at(Date.now() + 5000) } as typeof held));
  expect(times("/tasks/t-1")).toBe(1);
  await act(() => vi.advanceTimersByTimeAsync(5000 + PAST_DUE_MS));
  expect(times("/tasks/t-1")).toBe(2);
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

// A test can end while one of its reads waits to try again. The next test's service then answered it, and the
// next test's page missed the answer it was counting on.
test("a read under way when the store forgets asks nothing more, and the next page's reads take their own answers", async () => {
  vi.useFakeTimers();
  // The first try fails, and the read waits to try again.
  const waits = new Promise<void>((done) => vi.spyOn(console, "warn").mockImplementation(() => done()));
  answers.set("/tasks/t-1", () => {
    throw new TypeError("Failed to parse URL from /tasks/t-1");
  });
  const before = render(<Shows name="before" of={task("t-1")} />);
  await waits;
  // The test ends: its page goes, and the store forgets.
  before.unmount();
  forget();
  // The next test serves the same task to its own page.
  asked = [];
  answers.set("/tasks/t-1", () => ({ ...T1, title: "The next test's" }));
  render(<Shows name="after" of={task("t-1")} />);
  await act(() => vi.advanceTimersByTimeAsync(READ_AGAIN_MS));
  expect(asked).toEqual(["/tasks/t-1"]);
  expect(text("after")).toContain("The next test's");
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

test("a send whose answer is what a read shows puts it at once, and the changes it names read every read but that one", async () => {
  const other = read<string>("/other", { on: ["config"] });
  answers.set("/settings", () => "before");
  answers.set("/other", () => "o");
  render(<><Shows name="s" of={SETTINGS} /><Shows name="o" of={other} /></>);
  await waitFor(() => expect(text("o")).toBe('"o"'));
  // A read of the settings now would fail: the answer the send gave stays all the same.
  answers.set("/settings", () => refuse("The planner did not answer."));
  await act(() => sent({ changes: [{ kinds: ["config"] }], shows: shows(SETTINGS, (saved: string) => saved) }, "saved"));
  expect(text("s")).toBe('"saved"');
  expect([times("/settings"), times("/other")]).toEqual([1, 2]);
});

test("a send's answer shows on a read that has shown nothing, and a read the answer cannot make alone is read again", async () => {
  answers.set("/settings", () => refuse("The planner did not answer."));
  answers.set("/users", () => refuse("The planner did not answer."));
  render(<><Shows name="s" of={SETTINGS} /><Shows name="u" of={USERS} /></>);
  await waitFor(() => expect(text("u")).toContain("did not answer"));
  await act(() => sent({ shows: shows(SETTINGS, (saved: string) => saved) }, "saved"));
  expect(text("s")).toBe('"saved"');
  // This answer is one part of what the read shows, so with nothing shown it makes nothing, and the read is read.
  answers.set("/users", () => "pat");
  await act(() => sent({ changes: [{ kinds: ["users"] }], shows: shows(USERS, (one: string, all: string | null) => all && `${all}, ${one}`) }, "sam"));
  expect(text("u")).toBe('"pat"');
  expect(times("/users")).toBe(2);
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

// A list whose every answer is a paid model call, as a search by meaning is: its rows are tasks here.
const SEARCH = "/tasks?q=login";
const search = read<{ items: Task[]; total: number }>(SEARCH, { ...tasks("queued").about, once: true });

test("a read that runs once is read when it is shown and when a person asks, and a change reads only the rows it holds", async () => {
  rowsAre("task", task);
  const T3: Task = { id: "t-3", status: "queued", title: "Three" };
  answers.set(SEARCH, () => page(T2, T1));
  for (const row of [T1, T2, T3]) answers.set(`/tasks/${row.id}`, () => row);
  render(<Shows name="found" of={search} />);
  await waitFor(() => expect(text("found")).toBe(JSON.stringify(page(T2, T1))));

  // A change of a row it holds shows in its place. One of a row it lacks, or of a goal, reads nothing.
  const renamed = { ...T1, title: "One, renamed" };
  answers.set("/tasks/t-1", () => renamed);
  await act(() => changed([{ kinds: ["task"], task: "t-1" }, { kinds: ["task"], task: "t-3" }, { kinds: ["task"], goal: "g-1" }]));
  expect(text("found")).toBe(JSON.stringify(page(T2, renamed)));
  expect(asked).toEqual([SEARCH, "/tasks/t-1"]);
  // A row that arrives and would belong starts no search either.
  await act(() => putRow("task", T3));
  expect(asked).toHaveLength(2);

  // A change that names nothing may have touched any row, so each one held is read, and one that no longer belongs leaves.
  answers.set("/tasks/t-2", () => ({ ...T2, status: "running" }));
  await act(() => changed({ kinds: ["task"] }));
  expect(asked.slice(2).sort()).toEqual(["/tasks/t-1", "/tasks/t-2"]);
  expect(text("found")).toBe(JSON.stringify(page(renamed)));

  await act(() => readNow(search));
  expect(times(SEARCH)).toBe(2);
});

test("a read that runs once shows a row's news heard while it was being read, with no second search", async () => {
  rowsAre("task", task);
  const slow = held<{ items: Task[]; total: number }>();
  const renamed = { ...T1, title: "One, renamed" };
  answers.set(SEARCH, () => slow.promise);
  answers.set("/tasks/t-1", () => renamed);
  render(<Shows name="found" of={search} />);
  await waitFor(() => expect(times(SEARCH)).toBe(1));
  await act(() => changed({ kinds: ["task"], task: "t-1" }));
  await act(async () => slow.give(page(T1, T2)));
  await waitFor(() => expect(text("found")).toBe(JSON.stringify(page(renamed, T2))));
  expect(times(SEARCH)).toBe(1);
});

test("nothing but its reader starts a read that runs once again: no failure, stream, or tab looked at again", async () => {
  rowsAre("task", task);
  vi.useFakeTimers();
  answers.set(SEARCH, () => page(T1));
  answers.set("/tasks/t-1", () => refuse("The task service did not answer."));
  render(<Shows name="found" of={search} />);
  await act(() => vi.advanceTimersByTimeAsync(10));
  // The stream opens, then stays down: what is held is read, and a row that fails reads no search.
  act(() => streamIs(true));
  await act(() => vi.advanceTimersByTimeAsync(10));
  act(() => streamIs(false));
  await act(() => vi.advanceTimersByTimeAsync(2 * DOWN_MS));
  expect(times("/tasks/t-1")).toBeGreaterThan(1);
  expect(times(SEARCH)).toBe(1);
  act(() => streamIs(true));

  // A search that failed waits for the person.
  answers.set(SEARCH, () => refuse("The gateway did not answer."));
  await act(() => readNow(search));
  expect(text("found")).toBe(`${JSON.stringify(page(T1))} (The gateway did not answer.)`);
  await act(() => vi.advanceTimersByTimeAsync(3 * READ_AGAIN_MS));
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(10);
  });
  expect(times(SEARCH)).toBe(2);
});

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// Vitest can let real time move a fake clock. A page's timer then runs when the machine gets to it, and a read the
// test did not count can take the next answer early. A test starts fake time with fakeTime (testClock.ts), and only
// the test moves it. The pattern spells the option's name with a bracket, so this file does not match it.
const REAL_TIME_MOVES_IT = /shouldAdvance[T]ime/;

test("no test lets real time move its fake clock", () => {
  const found = Object.entries(sources)
    .filter(([, text]) => REAL_TIME_MOVES_IT.test(text))
    .map(([path]) => path.replace("/src/", ""));
  expect(found, "start fake time with fakeTime (testClock.ts): only the test moves it").toEqual([]);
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

test("a read is described where its path is", () => {
  const describes = having(/import \{[^}]*\bread\b[^}]*\} from "[./]+client"/);
  expect(describes.filter((path) => path !== "api.ts" && !/^features\/[a-z]+(\/[A-Za-z]+)?\/api\.ts$/.test(path)), "describe the read in the feature's api.ts").toEqual([]);
});

// The store runs every described read, so every part showing a path shares one copy and hears every change.
test("no file runs a read outside the store", () => {
  expect(having(/import \{[^}]*\brun\b[^}]*\} from "[./]+client"/), "show the read with useData(api.member()) (data.ts)").toEqual(["data.ts"]);
});

// useAction runs every described send, so the control is busy until the page shows the result.
test("no file runs a send outside useAction", () => {
  expect(having(/\btransmit\(/, ["client.ts", "action.ts"]), "run the send through useAction (action.ts), or use ActionButton").toEqual([]);
});

// A send whose answer is what a read shows says so in its description (client.ts `shows`), and the store shows it
// at once. A page that puts the answer in itself waits for the reads the send names first, and a copy a page keeps
// hides every later change.
test("no page puts a send's answer into the store by hand", () => {
  expect(having(/import \{[^}]*\bput\b[^}]*\} from "[./]+data"/), "say what the answer shows in the send's description (client.ts `shows`)").toEqual([]);
});

test("a control that runs a send shows that it is busy", () => {
  const silent = having(/\buseAction\(\)/, ["action.ts"]).filter((path) => !/\bbusy\b/.test(files[path]));
  expect(silent, "show the action's busy on the control, from the press until the page shows the result").toEqual([]);
});

// The store hears every change from the stream (changes.ts), and a send says what it changes in its description.
// No page tells another that something changed with an event on window, such as "mh:goal-changed".
test("no file sends or hears a window event that says something changed", () => {
  expect(having(/["'`]mh:[a-z-]*changed["'`]/), "say what a send changes in its description (client.ts `send`), or with changed({ kinds, goal, task }) (data.ts)").toEqual([]);
});

// The store reads again what pages show when the tab comes back into view, and on each read's pace (the timer
// test below). A page that does either itself keeps a copy the store does not.
test("only the store reads again when the tab comes back into view", () => {
  // The drawing pauses its clock with the tab. It has no access to the service.
  expect(files["brand/alive.ts"]).not.toMatch(/from ["']\.\.\/|\bfetch\b/);
  expect(having(/\bvisibilitychange\b/, ["data.ts", "brand/alive.ts"]), "give the read a pace, with why (client.ts `every`), and show it with useData (data.ts)").toEqual([]);
});

// The text of a call's arguments, from `from`, just past its opening parenthesis, to its closing one.
function argumentsFrom(text: string, from: number): string {
  let depth = 1;
  let at = from;
  while (depth && at < text.length) depth += text[at] === "(" ? 1 : text[at] === ")" ? -1 : 0, at++;
  return text.slice(from, at - 1);
}

// The function the file defines by `name`, or the const or let set to one, to the end of its statement; "" when
// the file defines none.
function definitionOf(text: string, name: string): string {
  const found = new RegExp(`\\b(?:function|const|let)\\s+${name.replace(/\$/g, "\\$")}\\b`).exec(text);
  if (!found) return "";
  let depth = 0;
  for (let at = found.index; at < text.length; at++) {
    const c = text[at];
    if ("([{".includes(c)) depth++;
    else if (")]}".includes(c)) {
      depth--;
      if (!depth && c === "}" && found[0].startsWith("function")) return text.slice(found.index, at + 1);
    } else if (c === ";" && !depth) return text.slice(found.index, at);
  }
  return text.slice(found.index);
}

// What a timer runs: its callback, and each function of the file the callback names or calls, one level down.
function timerRuns(text: string, args: string): string {
  const named = new Set([...args.matchAll(/^\s*([A-Za-z_$][\w$]*)\s*,|(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(/g)].map((m) => m[1] ?? m[2]));
  return [args, ...[...named].map((name) => definitionOf(text, name))].join("\n");
}

// A read outside the store (data.ts `readNow` and `fresh`), or a call to the service (client.ts `call`).
const READS = /(?<![.\w$])(readNow|fresh|call)[<(]/;
// The files that read on a timer: the store, on a read's pace (client.ts `every`), after a failed read and while
// the stream is down (data.ts); the stream of changes, which opens again on one (changes.ts); and a call, which
// tries again on one (client.ts). A timer that only draws a clock is no read: clock.ts is the hook for one, and
// no other file keeps an interval of its own.
const TIMERS_THAT_READ = new Set(["data.ts", "changes.ts", "client.ts"]);
const CLOCKS = new Set(["clock.ts"]);

test("only the store reads on a timer", () => {
  const found = new Set<string>();
  for (const [path, text] of Object.entries(files)) {
    if (/\bsetInterval\(/.test(text) && path !== "data.ts" && !CLOCKS.has(path)) found.add(path);
    if (TIMERS_THAT_READ.has(path)) continue;
    for (const timer of text.matchAll(/\bset(?:Timeout|Interval)\(/g)) {
      if (READS.test(timerRuns(text, argumentsFrom(text, timer.index + timer[0].length)))) found.add(path);
    }
  }
  expect([...found].sort(), "show it with useData (data.ts), and give the read a pace, with why (client.ts `every`), if no event says it changed").toEqual([]);
});

// The reads that keep a pace (client.ts `every`), by file and name. This list never grows: a new read names the kinds of
// change that make its answer out of date (`on`), and the time its answer goes out of date by itself (`until`). Where no
// event says a change that Muxxy makes, the service that makes it records one. These follow what sends Muxxy nothing:
// checks on GitHub and lines of the log. Only the planner can count active users again as their work turns a day old.
const ON_A_PACE = [
  "features/admin/api.ts: logsFollowed",
  "features/overview/api.ts: activeAccounts",
  "features/tasks/api.ts: pullChecks",
  "features/tasks/api.ts: taskApproval",
];

// Each read described with a pace, by the member or the const that describes it.
function pacedReads(texts: Record<string, string>): string[] {
  const found = Object.entries(texts).filter(([path]) => /(^|\/)api\.ts$/.test(path)).flatMap(([path, text]) => {
    const code = text.replace(/^\s*\/\/.*$/gm, "");
    return [...code.matchAll(/(?<![.\w$])every\s*[:,}]/g)].map((pace) => {
      const above = [...code.slice(0, pace.index).matchAll(/^(?: {2}([A-Za-z]\w*): |(?:export )?(?:const|function) ([A-Za-z]\w*))/gm)].pop();
      return `${path}: ${above?.[1] ?? above?.[2]}`;
    });
  });
  return [...new Set(found)].sort();
}

test("every read on a pace is on the list that never grows", () => {
  expect(pacedReads(files), "name what makes its answer out of date (client.ts `on` and `until`), so it is read when something changed").toEqual(ON_A_PACE);
});

test("a read on a pace that is not on the list is found", () => {
  const text = `
// How every: a comment names no read.
const followed = () => read<string>("/a", { on: [], every: { ms: 1000, why: "a test" } });
function soon(every: Pace) {
  return read<string>("/b", { on: [], every });
}
export const anApi = {
  still: () => read<string>("/c", { on: ["task"] }),
  moving: (going: boolean) =>
    read<string>("/d", {
      on: ["task"],
      every: going ? { ms: 1000, why: "a test" } : undefined,
    }),
};`;
  expect(pacedReads({ "features/new/api.ts": text, "features/new/Page.tsx": text })).toEqual([
    "features/new/api.ts: followed", "features/new/api.ts: moving", "features/new/api.ts: soon",
  ]);
});

const START = "2026-11-12T10:00:00Z";
// A read on show, its answer, and how many times it was asked for so far.
async function onShow(of: Read<any>, answer: unknown): Promise<() => number> {
  fakeTime(START);
  answers.set(of.path, () => answer);
  render(<Shows name="a" of={of} />);
  await pass(0);
  expect(text("a")).not.toContain("loading");
  return () => times(of.path);
}

test.each<[string, Read<any>, unknown]>([
  ["the kill switch", api.killSwitch(), { paused: false, running: 2 }],
  ["a task whose budget answer its workflow has not taken", api.task("t-1"), { id: "t-1", budget_request: { manager: null } }],
  ["a task the Task Manager left to a person", api.task("t-2"), { id: "t-2", budget_request: { manager: { state: "raising", until: "2026-11-12T09:59:00Z" } } }],
  ["the Task Manager's last check", api.supervisor(), { every_seconds: 60, last_pass: null }],
  ["a plan whose approval creates its tasks", api.goalPlan("g-1"), { approving: true, planning_task_id: "t-plan" }],
  ["Scale and cost", api.costsScale(), { autoscale: { waits: "adding" } }],
  ["the brief of Muxxy's problems", api.healthBrief(), { lines: [] }],
  ["how Muxxy's events are doing", api.healthEvents(), { passes: [] }],
  ["today's spend", api.spendToday(), { day: "2026-11-12", usd: "1" }],
  ["the connected apps", api.connectedApps(), { connections: [] }],
  ["what Muxxy understood", api.talkLog(), { conversations: [] }],
  ["the model catalog", api.configCatalog(), { read_at: START, models: [{ sunset_date: "2026-11-12" }, { sunset_date: "2026-11-01" }] }],
  ["the models to replace", api.aiModels(), { jobs: [], to_replace: [{ model: { sunset_date: "2026-11-12" } }] }],
])("with no event, %s is read once however long its page is open", async (_, described, answer) => {
  const read = await onShow(described, answer);
  await pass(6 * 3_600_000);
  expect(read()).toBe(1);
});

test.each<[string, Read<any>, unknown]>([
  ["the model catalog", api.configCatalog(), { read_at: START, models: [{ sunset_date: "2026-11-14" }, { sunset_date: "2026-11-12" }, { sunset_date: null }, { sunset_date: "2026-11-01" }] }],
  ["the models to replace", api.aiModels(), { jobs: [], to_replace: [{ model: { sunset_date: "2026-11-14" } }, { model: { sunset_date: "2026-11-12" } }, { model: { sunset_date: null } }] }],
])("%s is read once at the start of the UTC day after each sunset date", async (_, described, answer) => {
  const read = await onShow(described, answer);
  await pass(Date.parse("2026-11-13T00:00:00Z") - Date.parse(START));
  expect(read()).toBe(1);
  await pass(PAST_DUE_MS);
  expect(read()).toBe(2);
  await pass(36 * 3_600_000);
  expect(read()).toBe(2);
  await pass(12 * 3_600_000);
  expect(read()).toBe(3);
  await pass(7 * 24 * 3_600_000);
  expect(read()).toBe(3);
});

test.each<[string, Read<any>, unknown, number]>([
  ["a running task's checks", api.pullChecks("t-1"), { checks: [] }, 5_000],
  ["the checks of a change that waits for approval", api.taskApproval("t-1", true), {}, 30_000],
  ["a log that is followed", api.logsFollowed({ start: START }), { entries: [] }, 5_000],
  ["the active users", api.activeAccounts(), { users: [], totals: {} }, 60_000],
])("%s are still read on a pace", async (_, described, answer, ms) => {
  const read = await onShow(described, answer);
  expect(described.about.every?.ms).toBe(ms);
  await pass(ms);
  expect(read()).toBe(2);
  await pass(ms);
  expect(read()).toBe(3);
});

// Only the store and useAction reach the service (client.ts `run` and `transmit`), besides what api.ts calls
// itself (CALLS_ITSELF below). A page that calls it keeps a copy the store does not, hears no change, and shows
// no busy state from useAction.
test("no file calls the service itself", () => {
  const calls = having(/import \{[^}]*\bcall\b[^}]*\} from "[./]+(client|api)"|(?<![.\w$])call[<(]/, ["client.ts", "api.ts"]);
  expect(calls, "describe it with read or send (client.ts), then show it with useData (data.ts) or run it with useAction (action.ts)").toEqual([]);
});

// The calls api.ts makes itself, outside the store and useAction. ticket asks where to open a connection that
// stays open, the stream of changes or a spoken conversation: it changes nothing a page shows, and it is asked
// again at each try to open one (changes.ts, hooks.ts, features/speech/talk.ts). taskEvents reads page after page
// until it has every event, so it is no one read the store can hold. Every other read and send is described
// (client.ts `read` and `send`).
const CALLS_ITSELF = ["ticket", "taskEvents"];

test("api.ts calls the service itself only where it says why", () => {
  const text = files["api.ts"];
  const members = [...text.matchAll(/(?<![.\w$])call[<(]/g)].map((found) => {
    const above = [...text.slice(0, found.index).matchAll(/^ {2}([A-Za-z]\w*):/gm)];
    return above[above.length - 1]?.[1];
  });
  expect(members, "describe it with read or send (client.ts)").toEqual(CALLS_ITSELF);
});

// useAction keeps a press's busy state, from the press until the page shows the result, and the store keeps a
// read's (`loading`, `refreshing`). A flag a page keeps itself ends when its own code says, which can be before
// the page shows the result.
const BUSY_FLAG = /const \[(busy|saving|loading|doing|sending|submitting)\s*,[^\]]*\]\s*=\s*useState\b/;

// The body of each `finally { ... }` block and `.finally(...)` call in a file.
function finallyBodies(text: string): string[] {
  const bodies: string[] = [];
  for (const found of text.matchAll(/\.finally\(|\bfinally\s*\{/g)) {
    const from = found.index + found[0].length;
    if (found[0].startsWith(".")) {
      bodies.push(argumentsFrom(text, from));
      continue;
    }
    let depth = 1;
    let at = from;
    while (depth && at < text.length) depth += text[at] === "{" ? 1 : text[at] === "}" ? -1 : 0, at++;
    bodies.push(text.slice(from, at - 1));
  }
  return bodies;
}

// A flag by any name: a setter of the file's own state, called in a `finally`. The flag is set when the work
// starts and reset when the file's own code says the work ended.
function flagsInFinally(text: string): string[] {
  const setters = [...text.matchAll(/const \[\w+\s*,\s*(set\w+)\s*\]\s*=\s*useState\b/g)].map((found) => found[1]);
  const bodies = finallyBodies(text);
  return setters.filter((setter) => bodies.some((body) => new RegExp(`\\b${setter}\\(`).test(body)));
}

test("only useAction keeps a busy flag", () => {
  const remedy = "show the action's busy (action.ts), or the read's loading (data.ts useData, useAsked)";
  expect(having(BUSY_FLAG, ["action.ts"]), remedy).toEqual([]);
  const found = Object.keys(files)
    .filter((path) => path !== "action.ts")
    .sort()
    .flatMap((path) => {
      const flags = flagsInFinally(files[path]);
      return flags.length ? [`${path}: ${flags.join(", ")}`] : [];
    });
  expect(found, remedy).toEqual([]);
});

test("every kind of change makes some read out of date", () => {
  const named = new Set<string>();
  for (const [path, text] of Object.entries(files)) {
    if (path !== "api.ts" && !/^features\/[a-z]+(\/[A-Za-z]+)?\/api\.ts$/.test(path)) continue;
    for (const list of text.matchAll(/\bon: \[([^\]]*)\]|: Kind\[\] = \[([^\]]*)\]/g)) for (const kind of (list[1] ?? list[2]).matchAll(/"([a-z_]+)"/g)) named.add(kind[1]);
  }
  expect(KINDS.filter((kind) => !named.has(kind)), "a kind no read is on tells the console nothing").toEqual([]);
});
