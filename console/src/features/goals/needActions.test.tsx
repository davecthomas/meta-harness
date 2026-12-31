import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useLocation } from "react-router-dom";
import { expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { saysOnce } from "../../saysOnce";
import { NeedButton, needLink, type Need } from "./needActions";
import { forget, useData } from "../../data";
import { tasksApi } from "../tasks/api";
import { useNeedsYou } from "../overview/needsYou";
import type { IssueProgress } from "../../api";

// The console's frame shows the one list of needs on every page (the Inbox), so the store reads it again
// whenever a send changes it.
function Frame() {
  useNeedsYou();
  return null;
}

// A list the frame reads beside the needs, served empty.
const LISTS = /^\/v1\/(tasks|goals)\?/;
const EMPTY = { tasks: [], goals: [], total: 0 };

function Where() {
  const { pathname, search } = useLocation();
  return <span data-testid="where">{pathname}{search}</span>;
}

function show(need: Need, goalId = "", away = false) {
  const { container } = render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={need} planning={false} goalId={goalId} label={null} onDone={() => undefined} away={away} />
        <Where />
        <Frame />
      </MemoryRouter>
    </MantineProvider>,
  );
  // Each need fixture says each sentence once.
  saysOnce(container);
}

test("an unsent invite's need draws Email invite, which opens the Users page at that person", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({}), { status: 200, headers: { "Content-Type": "application/json" } })));
  show({ what: "pat@example.com was invited more than a day ago.", ref: "", action: "send_invite", email: "pat@example.com" }, "", true);
  const link = await screen.findByRole("link", { name: "Email invite" });
  expect(link.getAttribute("href")).toBe("/sysadmin/users?invite=pat%40example.com");
});

const DEPLOYS = "https://github.com/octo/muxxy/actions/workflows/deploy.yml";

test.each<[string, Partial<Need>, string, string]>([
  ["a server to add", { action: "servers_due", add: 1 }, "Add 1 server", '{"add":1}'],
  ["two servers to add", { action: "servers_due", add: 2 }, "Add 2 servers", '{"add":2}'],
  ["a server to remove", { action: "servers_due", server: "mh-server-2" }, "Remove 1 server", '{"remove":"mh-server-2"}'],
  ["a change no deploy could make", { action: "servers_failed", link: DEPLOYS }, "Try again", '{"now":true}'],
])("the need for %s is done by one press", async (_, need, label, body) => {
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push(`${url} ${String(init.body)}`);
    return Promise.resolve(new Response(JSON.stringify({}), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  show({ what: "Work needs servers.", ref: "", ...need }, "", true);
  fireEvent.click(await screen.findByRole("button", { name: label }));
  await waitFor(() => expect(sent).toEqual([`/v1/costs/scale/servers ${body}`]));
  expect(screen.queryByRole("link", { name: "Deploys on GitHub" })?.getAttribute("href") ?? null).toBe(need.link ?? null);
});

test("the need for a higher limit asks first, and says what the raise makes room for", async () => {
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push(`${url} ${String(init.body)}`);
    return Promise.resolve(new Response(JSON.stringify({}), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  show({ what: "Work needs servers.", ref: "", action: "servers_limit", limit: 900, more: 1, usd_per_month: 278.82, autoscale: true }, "", true);
  fireEvent.click(screen.getByRole("button", { name: "Raise the limit to $900" }));
  const dialog = within(await screen.findByRole("dialog", { name: "Raise the limit to $900?" }));
  expect(dialog.getByText("Added servers can cost up to $900 per month. Muxxy adds 1 server, for about $279 more per month.")).toBeTruthy();
  expect(sent, "nothing is sent before the answer").toEqual([]);
  fireEvent.click(dialog.getByRole("button", { name: "Raise the limit to $900" }));
  await waitFor(() => expect(sent).toEqual(['/v1/costs/scale/servers {"raise_to":900}']));
});

test("the need for a higher limit has no button when it names no amount", () => {
  show({ what: "Work needs servers.", ref: "", action: "servers_limit" }, "", true);
  expect(screen.queryAllByRole("button")).toEqual([]);
});

test("a link to a need opens its goal's page at the need", () => {
  expect(needLink("g-1", "raise_budget")).toBe("/goals/g-1?need=raise_budget");
});

test("a link to a need with a key names that need, so two needs with one action open at their own cards", () => {
  expect(needLink("g-1", "edit_issue", "edit_issue:github:o/r#2")).toBe("/goals/g-1?need=edit_issue&key=edit_issue%3Agithub%3Ao%2Fr%232");
  expect(needLink("g-1", "edit_issue", null)).toBe("/goals/g-1?need=edit_issue");
  expect(needLink("g-1", "edit_issue", "")).toBe("/goals/g-1?need=edit_issue");
});

test("Choose the repos opens the Change goal page at its repos step, on the goal's page and away from it", () => {
  show({ what: "", ref: "", action: "no_repo_found", key: "no_repo_found:g-1" }, "g-1", true);
  fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));
  expect(screen.getByTestId("where").textContent).toBe("/goals/g-1/change?step=2");
  cleanup();

  show({ what: "", ref: "", action: "no_repo_found", key: "no_repo_found:g-1" }, "g-1");
  fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));
  expect(screen.getByTestId("where").textContent).toBe("/goals/g-1/change?step=2");
});

test("Raise the budget on the goal's page opens the need's tab there", () => {
  const heard: unknown[] = [];
  const hear = (event: Event) => heard.push((event as CustomEvent).detail);
  window.addEventListener("mh:open-need", hear);
  show({ what: "", ref: "", action: "raise_budget" }, "g-1");
  fireEvent.click(screen.getByRole("button", { name: "Raise the budget" }));
  window.removeEventListener("mh:open-need", hear);
  expect(heard).toEqual([{ goalId: "g-1", action: "raise_budget" }]);
  expect(screen.getByTestId("where").textContent).toBe("/");
});

test("Raise the budget away from the goal's page goes to the goal's page at the need", () => {
  show({ what: "", ref: "", action: "raise_budget" }, "g-1", true);
  fireEvent.click(screen.getByRole("button", { name: "Raise the budget" }));
  expect(screen.getByTestId("where").textContent).toBe("/goals/g-1?need=raise_budget");
});

test("a watching goal its month's budget stopped offers Raise the budget and Stop watching", () => {
  show({ what: "", ref: "", action: "raise_or_stop_watching" }, "g-1", true);
  expect(screen.getByRole("button", { name: "Stop watching" })).toBeTruthy();
  // Raise the budget opens the same place as a plain budget need's.
  fireEvent.click(screen.getByRole("button", { name: "Raise the budget" }));
  expect(screen.getByTestId("where").textContent).toBe("/goals/g-1?need=raise_budget");
  expect(screen.queryByRole("button", { name: "Show the goal's issues" })).toBeNull();
});

test("Stop watching turns the goal's watch off, then reads the needs again", async () => {
  const asked: { call: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ call: `${init?.method ?? "GET"} ${url}`, body: init?.body ? JSON.parse(String(init.body)) : null });
    const body = url === "/v1/needs" ? { needs: [], informs: [] } : LISTS.test(url) ? EMPTY : { id: "g-1", status: "budget_exhausted" };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  show({ what: "", ref: "", action: "raise_or_stop_watching" }, "g-1");
  const button = screen.getByRole("button", { name: "Stop watching" });
  fireEvent.click(button);
  // Busy from the press, in the same frame, until the needs have been read again.
  expect(button.textContent).toBe("Stopping…");
  await waitFor(() => expect(asked.find((a) => a.call === "POST /v1/goals/g-1/watch")?.body).toEqual({ on: false }));
  const calls = asked.map((a) => a.call);
  await waitFor(() => expect(calls.lastIndexOf("GET /v1/needs")).toBeGreaterThan(calls.indexOf("POST /v1/goals/g-1/watch")));
  vi.unstubAllGlobals();
});

test("Build this plan starts a goal that only planned, wherever its need shows", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    return Promise.resolve(new Response(JSON.stringify({ id: "g-1", status: "active" }), { status: 200 }));
  });
  show({ what: "You asked for a plan only, and its 2 tasks are written. Build this plan starts the work.", ref: "", action: "build_plan" }, "g-1", true);
  fireEvent.click(screen.getByRole("button", { name: "Build this plan" }));
  await waitFor(() => expect(asked).toContain("POST /v1/goals/g-1/resume"));
  expect(screen.getByTestId("where").textContent).toBe("/");
  vi.unstubAllGlobals();
});

test("a plan that finds every part done offers one Finish button, which marks the goal met", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    return Promise.resolve(new Response(JSON.stringify({ id: "g-1", status: "met" }), { status: 200 }));
  });
  show({ what: "Every part of this goal is already done. Finish the goal to close it as met.", ref: "", action: "finish_goal" }, "g-1", true);
  expect(screen.getAllByRole("button")).toHaveLength(1);
  expect(screen.queryByRole("button", { name: /plan again/i })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Finish the goal" }));
  await waitFor(() => expect(asked).toContain("POST /v1/goals/g-1/complete"));
  vi.unstubAllGlobals();
});

test("a problem a service reported opens the logs at it, over the last day", () => {
  show({ what: "The planner reported an error 4 times in the last day: could not read goal g-1.", ref: "", action: "fix_problem", search: "could not read goal g-1" });
  expect(screen.getByRole("link", { name: "Open the logs" }).getAttribute("href")).toBe("/sysadmin/logs?minutes=1440&q=could%20not%20read%20goal%20g-1");
});

test("a setting a service runs on the default for opens the logs", () => {
  show({ what: "The scheduler runs on 3 for MH_ADMISSION_SECONDS.", ref: "", action: "fix_setting" });
  expect(screen.getByRole("link", { name: "Open the logs" }).getAttribute("href")).toBe("/sysadmin/logs");
});

test("a missing GitHub permission has a button that opens GitHub's approval page", async () => {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  vi.stubGlobal("fetch", async (url: string) =>
    url.endsWith("/v1/github/connect") ? new Response(JSON.stringify({ url: "https://github.com/login/oauth/authorize?scope=repo+workflow" })) : new Response("{}", { status: 404 }),
  );
  show({ what: "Muxxy needs one more GitHub permission: to change workflow files", ref: "", action: "grant_github", scope: "workflow", issues: ["mh:i-1"] }, "g-1");
  fireEvent.click(screen.getByRole("button", { name: "Give the permission" }));
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("https://github.com/login/oauth/authorize?scope=repo+workflow"));
  vi.unstubAllGlobals();
});

const WORKFLOW = "Muxxy needs one more GitHub permission: to change workflow files";
const held = (n: number) => Array.from({ length: n }, (_, i) => `github:o/r#${i + 1}`);

test("the GitHub permission need links each issue it holds beside its button", () => {
  show({ what: WORKFLOW, ref: "", action: "grant_github", scope: "workflow", issues: held(2) }, "g-1", true);
  const waiting = screen.getByTestId("grant-issues");
  expect(within(waiting).getByRole("link", { name: "o/r#1" }).getAttribute("href")).toBe("https://github.com/o/r/issues/1");
  expect(within(waiting).getByRole("link", { name: "o/r#2" }).getAttribute("href")).toBe("https://github.com/o/r/issues/2");
  expect(screen.getByRole("button", { name: "Give the permission" })).toBeTruthy();
});

test("past five issues the GitHub permission need shows their count, with the list one click away", () => {
  show({ what: WORKFLOW, ref: "", action: "grant_github", scope: "workflow", issues: held(7) }, "g-1", true);
  const waiting = screen.getByTestId("grant-issues");
  const fold = waiting.querySelector("details")!;
  expect(fold.open).toBe(false);
  expect(within(fold).getByText("Waiting: 7 issues")).toBeTruthy();
  // Every issue is in the fold, and none is drawn outside it.
  expect(within(fold).getAllByRole("link").map((a) => a.textContent)).toEqual(held(7).map((r) => r.replace("github:", "")));
  expect(within(waiting).getAllByRole("link").length).toBe(7);
  fireEvent.click(within(fold).getByText("Waiting: 7 issues"));
  expect(fold.open).toBe(true);
});

test("a GitHub permission need that holds no issue draws only its button", () => {
  show({ what: "Muxxy needs one more GitHub permission: to read your organization", ref: "", action: "grant_github", scope: "read:org", issues: [] }, "g-1", true);
  expect(screen.getByRole("button", { name: "Give the permission" })).toBeTruthy();
  expect(screen.queryByTestId("grant-issues")).toBeNull();
});

test("on one of its own issues the GitHub permission need lists none of them", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: WORKFLOW, ref: "", action: "grant_github", scope: "workflow", issues: held(2) }} planning={false} goalId="g-1" label={null} onDone={() => undefined} onIssue />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByRole("button", { name: "Give the permission" })).toBeTruthy();
  expect(screen.queryByTestId("grant-issues")).toBeNull();
});

test("Start now starts a waiting goal, then reads the needs again", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    const body = url === "/v1/needs" ? { needs: [], informs: [] } : LISTS.test(url) ? EMPTY : { id: "g-1", status: "active" };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  show({ what: "It waits for g-2, which is stalled.", ref: "", action: "resume" }, "g-1", true);
  const button = screen.getByRole("button", { name: "Start now" });
  fireEvent.click(button);
  // Busy from the press, in the same frame, until the needs have been read again.
  expect(button.textContent).toBe("Starting…");
  await waitFor(() => expect(asked).toContain("POST /v1/goals/g-1/resume"));
  await waitFor(() => expect(asked.lastIndexOf("GET /v1/needs")).toBeGreaterThan(asked.indexOf("POST /v1/goals/g-1/resume")));
  vi.unstubAllGlobals();
});

test("a waiting goal whose start would find nothing to plan opens the goal that stopped, on its page and away", () => {
  for (const away of [false, true]) {
    show({ what: "It waits to take issues that g-2 holds, and g-2 is paused.", ref: "", action: "awaited_stopped", awaited_id: "g-2" }, "g-1", away);
    expect(screen.queryByRole("button", { name: "Start now" })).toBeNull();
    fireEvent.click(screen.getByRole("link", { name: "Open the goal it waits for" }));
    expect(screen.getByTestId("where").textContent).toBe("/goals/g-2");
    cleanup();
  }
});

test("Retry says it is retrying from the press until the needs have been read again", async () => {
  const asked: string[] = [];
  let needsAnswered: (() => void) | undefined;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    const answer = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    // The needs are slow, as they are on a busy planner: the test lets them answer.
    if (url === "/v1/needs") return new Promise<Response>((done) => (needsAnswered = () => done(answer({ needs: [], informs: [] }))));
    return Promise.resolve(answer(LISTS.test(url) ? EMPTY : { id: "t-1", status: "queued", max_usd: "5.00" }));
  });
  show({ what: "Export failed.", ref: "", action: "retry", task_id: "t-1" }, "g-1");
  const button = await screen.findByRole("button", { name: "Retry" });
  await waitFor(() => expect(asked).toContain("GET /v1/tasks/t-1"));
  // The frame's first read of the needs is answered before the press.
  await waitFor(() => expect(needsAnswered).toBeDefined());
  needsAnswered!();
  needsAnswered = undefined;
  fireEvent.click(button);
  // The press is answered at once, before the service is.
  expect(button.textContent).toBe("Retrying…");
  expect(button.getAttribute("aria-busy")).toBe("true");
  await waitFor(() => expect(asked).toContain("POST /v1/tasks/t-1/retry"));
  await waitFor(() => expect(needsAnswered).toBeDefined());
  // The service has answered, and the needs are still being read: the button still says so.
  expect(button.textContent).toBe("Retrying…");
  needsAnswered!();
  await waitFor(() => expect(button.textContent).toBe("Retry"));
  // One read when the frame showed the list, and one after the retry.
  expect(asked.filter((a) => a === "GET /v1/needs")).toHaveLength(2);
  vi.unstubAllGlobals();
});

test("Retry's answer shows the task's new row in every list at once, and the need goes when the needs land", async () => {
  const failed = { id: "t-1", goal_id: "g-1", status: "failed", max_usd: "5.00" };
  const queued = { ...failed, status: "queued" };
  const asked: string[] = [];
  let retried = false;
  let needsAnswered: (() => void) | undefined;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    const answer = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    if (url === "/v1/tasks/t-1/retry") {
      retried = true;
      return answer(queued);
    }
    const now = retried ? queued : failed;
    if (url === "/v1/tasks/t-1") return answer(now);
    for (const status of ["failed", "queued"]) {
      if (url.startsWith(`/v1/tasks?status=${status}`)) return answer(now.status === status ? { tasks: [now], total: 1 } : { tasks: [], total: 0 });
    }
    if (url === "/v1/needs") return new Promise<Response>((done) => (needsAnswered = () => void answer({ needs: [], informs: [] }).then(done)));
    return answer(LISTS.test(url) ? EMPTY : {});
  });
  function List({ status }: { status: string }) {
    const { data } = useData(tasksApi.tasks({ statuses: [status], goalId: "g-1" }, 0, 50));
    return <p data-testid={status}>{data?.items.map((t) => `${t.id} ${t.status}`).join(", ")}</p>;
  }
  function Own() {
    const { data } = useData(tasksApi.task("t-1"));
    return <p data-testid="own">{data?.status}</p>;
  }
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "Export failed.", ref: "", action: "retry", task_id: "t-1" }} planning={false} goalId="g-1" label={null} onDone={() => undefined} />
        <List status="failed" />
        <List status="queued" />
        <Own />
        <Frame />
      </MemoryRouter>
    </MantineProvider>,
  );
  await waitFor(() => expect(screen.getByTestId("failed").textContent).toBe("t-1 failed"));
  await waitFor(() => expect(screen.getByTestId("own").textContent).toBe("failed"));
  // The frame's first read of the needs is answered before the press.
  await waitFor(() => expect(needsAnswered).toBeDefined());
  needsAnswered!();
  needsAnswered = undefined;
  const button = screen.getByRole("button", { name: "Retry" });
  fireEvent.click(button);
  expect(button.textContent).toBe("Retrying…");
  await waitFor(() => expect(screen.getByTestId("own").textContent).toBe("queued"));
  // The answer held the new row: the failed list dropped it, and the queued list it joined is read again.
  expect(screen.getByTestId("failed").textContent).toBe("");
  await waitFor(() => expect(screen.getByTestId("queued").textContent).toBe("t-1 queued"));
  expect(asked.filter((a) => a === "GET /v1/tasks/t-1")).toHaveLength(1);
  expect(button.textContent).toBe("Retrying…");
  await waitFor(() => expect(needsAnswered).toBeDefined());
  needsAnswered!();
  await waitFor(() => expect(button.textContent).toBe("Retry"));
  forget();
  vi.unstubAllGlobals();
});

// The task's read has not landed when the button is pressed: the console sends no limit, so the task keeps the one
// the server holds, whatever its owner set. It never stands in a default for the read.
test("Retry and Try another fix pressed before the task is read send no spend limit", async () => {
  const bodies: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const answer = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    // The task's read never lands.
    if (url === "/v1/tasks/t-1") return new Promise<Response>(() => undefined);
    if (url === "/v1/tasks/t-1/retry") {
      bodies.push(JSON.parse(String(init?.body)));
      return answer({ id: "t-1", status: "queued", max_usd: "3.00" });
    }
    if (url === "/v1/needs") return answer({ needs: [], informs: [] });
    return answer(LISTS.test(url) ? EMPTY : {});
  });
  show({ what: "Export failed.", ref: "", action: "retry", task_id: "t-1" }, "g-1");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(bodies).toEqual([{}]));
  await waitFor(() => expect(screen.getByRole("button", { name: "Retry" }).textContent).toBe("Retry"));
  forget();
  cleanup();

  show({ what: "The review still asks for changes.", ref: "", action: "settle_review", task_id: "t-1" }, "g-1");
  fireEvent.click(screen.getByRole("button", { name: "Try another fix" }));
  await waitFor(() => expect(bodies).toEqual([{}, {}]));
  forget();
  vi.unstubAllGlobals();
});

test("Retry sends the task's own spend limit once its read has landed", async () => {
  const bodies: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const answer = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    if (url === "/v1/tasks/t-1/retry") {
      bodies.push(JSON.parse(String(init?.body)));
      return answer({ id: "t-1", status: "queued", max_usd: "3.00" });
    }
    if (url === "/v1/tasks/t-1") return answer({ id: "t-1", status: "failed", max_usd: "3.00" });
    if (url === "/v1/needs") return answer({ needs: [], informs: [] });
    return answer(LISTS.test(url) ? EMPTY : {});
  });
  function Own() {
    const { data } = useData(tasksApi.task("t-1"));
    return <p data-testid="own">{data?.max_usd}</p>;
  }
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "Export failed.", ref: "", action: "retry", task_id: "t-1" }} planning={false} goalId="g-1" label={null} onDone={() => undefined} />
        <Own />
        <Frame />
      </MemoryRouter>
    </MantineProvider>,
  );
  // The read answers before the press.
  await waitFor(() => expect(screen.getByTestId("own").textContent).toBe("3.00"));
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(bodies).toEqual([{ max_usd: 3 }]));
  forget();
  vi.unstubAllGlobals();
});

test("a send that fails gives the button back with the reason beside it", async () => {
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    Promise.resolve(
      init?.method === "POST"
        ? new Response(JSON.stringify({ detail: "The task's run is still going. Wait for it to end, then retry." }), { status: 409 })
        : new Response(JSON.stringify({ id: "t-1", status: "failed", max_usd: "5.00" }), { status: 200 }),
    ),
  );
  show({ what: "Export failed.", ref: "", action: "retry", task_id: "t-1" }, "g-1");
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  const said = await screen.findByTestId("action-failed");
  expect(said.textContent).toBe("The task's run is still going. Wait for it to end, then retry. Nothing changed.");
  expect(screen.getByRole("button", { name: "Retry" }).hasAttribute("disabled")).toBe(false);
  forget();
  vi.unstubAllGlobals();
});

// An issue whose task ran out of turns after Muxxy used its own split tries: it has a task and no hold, and the
// planner serves Split for it (actions.OUTGROWN_BUTTONS). Its need is about the task.
const OUTGROWN: IssueProgress = {
  ref: "github:o/r#6", title: "Rework the goal page", repo: "o/r", state: "open", depends_on: [], refused_reason: null,
  task_id: "t-6", task_status: "failed", task_status_reason: null, pr_url: null, pr_state: null, checks: null,
  held_reason: null, held_buttons: ["split"], paths: ["console/src/features/goals"], checks_named: ["npm test"],
};
const OUTGROWN_NEED: Need = { what: "The task ran out of turns.", ref: OUTGROWN.ref, action: "open_task", task_id: "t-6" };

// The goal's issues, the failed task, the needs and the split drafts, as the services answer them.
function outgrown(issue: IssueProgress) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    const answer = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    if (url.endsWith("/split-drafts")) return answer({ ref: issue.ref, drafts: [{ title: "Rework the board", body: "Paths: console/src\n\n## Acceptance checks\n\n- npm test\n" }] });
    if (url === "/v1/goals/g-1/issues") return answer({ goal_id: "g-1", goal_status: "active", issues: [issue] });
    if (url === "/v1/tasks/t-6") return answer({ id: "t-6", status: "failed", max_usd: "5.00" });
    if (url === "/v1/needs") return answer({ needs: [], informs: [] });
    return answer(LISTS.test(url) ? EMPTY : {});
  });
  return asked;
}

test("a need about a failed task too large for one run offers Split beside the task's button, and Split opens the split window", async () => {
  const asked = outgrown(OUTGROWN);
  // As the Overview's Needs you list shows it, away from the goal's page.
  show(OUTGROWN_NEED, "g-1", true);
  const split = await screen.findByRole("button", { name: "Split" });
  expect(screen.getByRole("link", { name: "Open the task" }).getAttribute("href")).toBe("/tasks/t-6");
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
  fireEvent.click(split);
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("Split o/r#6")).toBeTruthy();
  await waitFor(() => expect((within(dialog).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("Rework the board"));
  expect(asked).toContain("POST /v1/goals/g-1/issues/split-drafts");
  vi.unstubAllGlobals();
});

test("a need about a failed task whose issue the planner serves no buttons for offers only the task's", async () => {
  const asked = outgrown({ ...OUTGROWN, held_buttons: [] });
  show(OUTGROWN_NEED, "g-1");
  expect(await screen.findByRole("link", { name: "Open the task" })).toBeTruthy();
  await waitFor(() => expect(asked).toContain("GET /v1/goals/g-1/issues"));
  await new Promise((done) => setTimeout(done, 20));
  expect(screen.queryByRole("button", { name: "Split" })).toBeNull();
  vi.unstubAllGlobals();
});

// An issue that nothing moves (planner/stuck.py), as the planner serves it: no hold, and the buttons of its need.
const STUCK: IssueProgress = {
  ...OUTGROWN, ref: "github:o/r#9", title: "Fix the login", task_id: null, task_status: null,
  held_buttons: ["plan_again_issue", "open_issue", "remove_issue"],
};

test("a stuck issue's need draws the buttons the planner serves, in order, and Plan again plans that issue", async () => {
  const asked = outgrown(STUCK);
  // As the Overview's Needs you list shows it, away from the goal's page.
  show({ what: "Fix the login is stuck.", ref: STUCK.ref, action: "stuck_issue" }, "g-1", true);
  const again = await screen.findByRole("button", { name: "Plan again" });
  const drawn = [...again.parentElement!.querySelectorAll("button, a")].map((el) => el.getAttribute("aria-label") ?? el.textContent);
  expect(drawn).toEqual(["Plan again", "Open the issue", "Remove o/r#9 from the goal"]);
  fireEvent.click(again);
  await waitFor(() => expect(asked).toContain("POST /v1/goals/g-1/issues/github%3Ao/r%239/plan-again"));
  vi.unstubAllGlobals();
});

test("a workflow hold on a goal that acts as the GitHub App opens the App's permission page", () => {
  const page = "https://github.com/settings/apps/muxxy/permissions";
  show({ what: WORKFLOW, ref: "", action: "grant_github", scope: "workflow", issues: held(1), link: page }, "g-1");
  const open = screen.getByRole("link", { name: "Open the GitHub App" });
  expect(open.getAttribute("href")).toBe(page);
  expect(screen.queryByRole("button", { name: "Give the permission" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Edit the issue" })).toBeNull();
});

test("no need on the goal's own page draws Show the goal's issues, and one shown away from it still does", () => {
  for (const action of ["split_or_run", "open_task", "stuck_goal", "open_issue"] as const) {
    show({ what: "", ref: action === "stuck_goal" ? "" : "mh:i-1", action }, "g-1");
    expect(screen.queryByRole("button", { name: "Show the goal's issues" })).toBeNull();
    cleanup();
  }
  show({ what: "", ref: "", action: "stuck_goal" }, "g-1", true);
  expect(screen.getByRole("button", { name: "Show the goal's issues" })).toBeTruthy();
});
