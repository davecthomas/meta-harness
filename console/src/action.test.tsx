import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { CHECK_FIRST, failureText, NOTHING_CHANGED, PartlyDone, SHOWS_IF_MADE, useAction, type Run } from "./action";
import { call, read, retries, send, shows, type Read, type Rows, type Send } from "./client";
import { forget, rowsAre, useData } from "./data";

// What the service answers to each method and path, and every request, in order.
const answers = new Map<string, () => unknown>();
let asked: string[] = [];
const times = (request: string) => asked.filter((r) => r === request).length;
const NOT_OK = Symbol("status");
const status = (code: number, detail: string) => ({ [NOT_OK]: { code, detail } });

beforeEach(() => {
  asked = [];
  answers.clear();
  retries.baseMs = 0;
  vi.stubGlobal("fetch", async (path: string, init?: RequestInit) => {
    const request = `${(init?.method ?? "GET").toUpperCase()} ${path}`;
    asked.push(request);
    const answer = await answers.get(request)?.();
    const failed = (answer as { [NOT_OK]?: { code: number; detail: string } } | undefined)?.[NOT_OK];
    if (answer === undefined || failed) return new Response(JSON.stringify({ detail: failed?.detail ?? "not here" }), { status: failed?.code ?? 404 });
    return new Response(JSON.stringify(answer), { status: 200 });
  });
});

afterEach(() => {
  forget();
  vi.unstubAllGlobals();
});

function held<T>(): { promise: Promise<T>; give: (value: T) => void } {
  let give!: (value: T) => void;
  return { promise: new Promise<T>((done) => (give = done)), give };
}

function Press({ handler }: { handler: (run: Run) => Promise<unknown> }) {
  const action = useAction();
  return (
    <>
      <button onClick={() => void action.act(handler)}>{action.busy ? "busy" : "go"}</button>
      {action.failed && <p data-testid="failed">{`${action.failed.said} | ${action.failed.next}`}</p>}
    </>
  );
}
function Shows({ name, of }: { name: string; of: Read<any> }) {
  const { data } = useData(of);
  return <p data-testid={name}>{JSON.stringify(data)}</p>;
}
const text = (name: string) => screen.getByTestId(name).textContent;
const press = () => fireEvent.click(screen.getByRole("button"));

interface Task {
  id: string;
  status: string;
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
const cancel = (id: string): Send<Task> => send(`/tasks/${id}/cancel`, { method: "POST" }, { row: { kind: "task", id } });
const SETTINGS = read<string>("/settings", { on: ["config"] });
const save = send<unknown>("/settings", { method: "PUT", body: "{}" }, { changes: [{ kinds: ["config"] }] });

test("busy lasts from the press until the answer is shown and the reads the send named have landed", async () => {
  answers.set("GET /settings", () => "before");
  answers.set("PUT /settings", () => ({}));
  render(<><Press handler={(run) => run(save)} /><Shows name="s" of={SETTINGS} /></>);
  await waitFor(() => expect(text("s")).toBe('"before"'));
  const after = held<string>();
  answers.set("GET /settings", () => after.promise);
  press();
  expect(screen.getByRole("button").textContent).toBe("busy");
  await waitFor(() => expect(times("GET /settings")).toBe(2));
  expect(screen.getByRole("button").textContent).toBe("busy");
  await act(async () => after.give("after"));
  await waitFor(() => expect(screen.getByRole("button").textContent).toBe("go"));
  expect(text("s")).toBe('"after"');
});

test("a second press while one is carried out sends nothing, and a handler's sends are one busy state", async () => {
  const first = held<unknown>();
  answers.set("PUT /settings", () => first.promise);
  answers.set("POST /tasks/t-1/cancel", () => ({ id: "t-1", status: "closed" }));
  const seen: string[] = [];
  render(
    <Press
      handler={async (run) => {
        await run(save);
        seen.push(screen.getByRole("button").textContent ?? "");
        await run(cancel("t-1"));
      }}
    />,
  );
  press();
  press();
  await waitFor(() => expect(times("PUT /settings")).toBe(1));
  await act(async () => first.give({}));
  await waitFor(() => expect(screen.getByRole("button").textContent).toBe("go"));
  expect(seen).toEqual(["busy"]);
  expect(times("PUT /settings")).toBe(1);
  expect(times("POST /tasks/t-1/cancel")).toBe(1);
});

test("a send that answers with a row shows it at once in every list and its own page, with no read", async () => {
  rowsAre("task", task);
  const running = { id: "t-1", status: "running" };
  answers.set("GET /tasks?status=running", () => ({ items: [running], total: 1 }));
  answers.set("GET /tasks?status=closed", () => ({ items: [running], total: 1 }));
  answers.set("GET /tasks/t-1", () => running);
  answers.set("POST /tasks/t-1/cancel", () => ({ id: "t-1", status: "closed" }));
  answers.set("GET /tasks?status=closed", () => ({ items: [], total: 0 }));
  render(<><Press handler={(run) => run(cancel("t-1"))} /><Shows name="running" of={tasks("running")} /><Shows name="one" of={task("t-1")} /></>);
  await waitFor(() => expect(text("one")).toBe(JSON.stringify(running)));
  const before = asked.length;
  press();
  await waitFor(() => expect(screen.getByRole("button").textContent).toBe("go"));
  expect(text("running")).toBe(JSON.stringify({ items: [], total: 0 }));
  expect(text("one")).toBe(JSON.stringify({ id: "t-1", status: "closed" }));
  expect(asked.slice(before)).toEqual(["POST /tasks/t-1/cancel"]);
});

test("a deleted row leaves every list, and a list read that began before the delete does not bring it back", async () => {
  rowsAre("task", task);
  const t1 = { id: "t-1", status: "queued" };
  const t2 = { id: "t-2", status: "queued" };
  answers.set("GET /tasks?status=queued", () => ({ items: [t1, t2], total: 2 }));
  answers.set("DELETE /tasks/t-1", () => ({}));
  render(<><Press handler={(run) => run(send("/tasks/t-1", { method: "DELETE" }, { gone: { kind: "task", id: "t-1" } }))} /><Shows name="queued" of={tasks("queued")} /></>);
  await waitFor(() => expect(text("queued")).toBe(JSON.stringify({ items: [t1, t2], total: 2 })));
  press();
  await waitFor(() => expect(text("queued")).toBe(JSON.stringify({ items: [t2], total: 1 })));
});

test("a refusal says the service's reason and that nothing changed, and reads nothing again", async () => {
  answers.set("GET /settings", () => "s");
  answers.set("PUT /settings", () => status(409, "Another person is changing these settings. Wait a minute, then try again."));
  render(<><Press handler={(run) => run(save)} /><Shows name="s" of={SETTINGS} /></>);
  await waitFor(() => expect(text("s")).toBe('"s"'));
  press();
  await waitFor(() => expect(screen.getByTestId("failed").textContent).toBe(`Another person is changing these settings. Wait a minute, then try again. | ${NOTHING_CHANGED}`));
  expect(times("GET /settings")).toBe(1);
});

// A handler that stops part way says what went through and what to press for the rest, and never that nothing
// changed: some of its sends did.
test("a handler that stopped part way says the refusal's reason and what to press for the rest", async () => {
  answers.set("PUT /settings", () => status(409, "Another person is changing these settings."));
  render(<Press handler={async (run) => { await run(save).catch((err) => { throw new PartlyDone(err, "1 of 2 went through. Press Save again for the rest."); }); }} />);
  press();
  await waitFor(() => expect(screen.getByTestId("failed").textContent).toBe("Another person is changing these settings. | 1 of 2 went through. Press Save again for the rest."));
});

// The send that stopped it may itself have gone through when no answer came back: the failure says that too.
test("a handler that stopped part way on a send with no answer also says to check the page first", async () => {
  answers.set("PUT /settings", () => status(502, "The service did not answer."));
  render(<Press handler={async (run) => { await run(save).catch((err) => { throw new PartlyDone(err, "1 of 2 went through. Press Save again for the rest."); }); }} />);
  press();
  await waitFor(() => expect(screen.getByTestId("failed").textContent).toBe(`The service did not answer. | 1 of 2 went through. Press Save again for the rest. ${CHECK_FIRST}`));
});

// A test can end before its send is answered. The answer's changes then read the next test's page, which took
// answers it was not counting on.
test("a send answered after the store forgets reads nothing in the store that follows", async () => {
  const late = held<unknown>();
  answers.set("PUT /settings", () => late.promise);
  const before = render(<Press handler={(run) => run(save)} />);
  press();
  await waitFor(() => expect(times("PUT /settings")).toBe(1));
  // The test ends: its page goes, and the store forgets. The next test's page shows the settings.
  before.unmount();
  forget();
  answers.set("GET /settings", () => "the next test's");
  render(<Shows name="s" of={SETTINGS} />);
  await waitFor(() => expect(text("s")).toBe('"the next test\'s"'));
  asked = [];
  await act(async () => {
    late.give({});
    await new Promise((done) => setTimeout(done, 0));
  });
  expect(asked).toEqual([]);
});

test("a send with no answer reads again all it would change, then says to check the page", async () => {
  rowsAre("task", task);
  answers.set("GET /tasks/t-1", () => ({ id: "t-1", status: "running" }));
  answers.set("POST /tasks/t-1/cancel", () => status(502, "The service did not answer."));
  render(<><Press handler={(run) => run(cancel("t-1"))} /><Shows name="one" of={task("t-1")} /></>);
  await waitFor(() => expect(times("GET /tasks/t-1")).toBe(1));
  answers.set("GET /tasks/t-1", () => ({ id: "t-1", status: "closed" }));
  press();
  await waitFor(() => expect(screen.getByTestId("failed").textContent).toContain(CHECK_FIRST));
  expect(text("one")).toBe(JSON.stringify({ id: "t-1", status: "closed" }));
  expect(screen.getByTestId("failed").textContent).not.toMatch(/reload/i);
});

test("a send with no answer reads again the read its answer would show, though it names no change", async () => {
  answers.set("GET /settings", () => "before");
  answers.set("PUT /settings", () => status(502, "The service did not answer."));
  const shown = send<string>("/settings", { method: "PUT", body: "{}" }, { shows: shows(SETTINGS, (now: string) => now) });
  render(<><Press handler={(run) => run(shown)} /><Shows name="s" of={SETTINGS} /></>);
  await waitFor(() => expect(text("s")).toBe('"before"'));
  answers.set("GET /settings", () => "after");
  press();
  await waitFor(() => expect(screen.getByTestId("failed").textContent).toContain(CHECK_FIRST));
  expect(text("s")).toBe('"after"');
  expect(times("GET /settings")).toBe(2);
});

test("a press is carried out until a list the row joins has been read again with it", async () => {
  rowsAre("task", task);
  const running = { id: "t-1", status: "running" };
  answers.set("GET /tasks?status=closed", () => ({ items: [], total: 0 }));
  render(<><Press handler={(run) => run(cancel("t-1"))} /><Shows name="closed" of={tasks("closed")} /></>);
  await waitFor(() => expect(text("closed")).toBe(JSON.stringify({ items: [], total: 0 })));
  const later = held<unknown>();
  answers.set("POST /tasks/t-1/cancel", () => ({ ...running, status: "closed" }));
  answers.set("GET /tasks?status=closed", () => later.promise);
  press();
  await waitFor(() => expect(times("GET /tasks?status=closed")).toBe(2));
  expect(screen.getByRole("button").textContent).toBe("busy");
  await act(async () => later.give({ items: [{ id: "t-1", status: "closed" }], total: 1 }));
  await waitFor(() => expect(screen.getByRole("button").textContent).toBe("go"));
  expect(text("closed")).toBe(JSON.stringify({ items: [{ id: "t-1", status: "closed" }], total: 1 }));
});

test("a failure from no described send says the page shows the change if Muxxy made it, since the store read nothing again", async () => {
  answers.set("PUT /settings", () => status(502, "The service did not answer."));
  render(<Press handler={() => call("/settings", { method: "PUT", body: "{}" })} />);
  press();
  await waitFor(() => expect(screen.getByTestId("failed").textContent).toContain(SHOWS_IF_MADE));
  expect(screen.getByTestId("failed").textContent).not.toContain(CHECK_FIRST);
  expect(screen.getByTestId("failed").textContent).not.toMatch(/reload/i);
});

test.each([
  ["leave it out of this one", "leave it out of this one. Nothing changed."],
  ["The run has ended.", "The run has ended. Nothing changed."],
  ["Is it still open?", "Is it still open? Nothing changed."],
  ['it already started "Fix exports."', 'it already started "Fix exports." Nothing changed.'],
  ['no goal can be started from "Exports"', 'no goal can be started from "Exports". Nothing changed.'],
])("an error message and what to do next read as two sentences: %s", (said, shown) => {
  expect(failureText({ said, more: "", next: NOTHING_CHANGED, answered: true, partly: false })).toBe(shown);
});

test("an outcome is why the press failed, as its control shows it, or null, and a press made meanwhile says it did nothing", async () => {
  const first = held<unknown>();
  answers.set("PUT /settings", () => first.promise);
  const { result } = renderHook(() => useAction());
  let one!: Promise<unknown>;
  let two!: Promise<unknown>;
  act(() => {
    one = result.current.outcome((run) => run(save));
    two = result.current.outcome((run) => run(save));
  });
  expect(await two).toMatchObject({ said: "Muxxy is still doing the last thing you asked.", next: "Wait for it to finish, then try again." });
  first.give({});
  await act(async () => expect(await one).toBeNull());
  expect(times("PUT /settings")).toBe(1);

  answers.set("PUT /settings", () => status(409, "Another change is being saved."));
  await act(async () => {
    const why = await result.current.outcome((run) => run(save));
    expect(why && failureText(why)).toBe(`Another change is being saved. ${NOTHING_CHANGED}`);
  });
  expect(result.current.failed).toMatchObject({ said: "Another change is being saved." });
});
