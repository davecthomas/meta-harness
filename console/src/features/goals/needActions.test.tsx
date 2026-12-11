import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useLocation } from "react-router-dom";
import { expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { saysOnce } from "../../saysOnce";
import { NeedButton, needLink, type Need } from "./needActions";
import { forget, useData } from "../../data";
import { tasksApi } from "../tasks/api";
import { useNeedsYou } from "../overview/needsYou";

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

test("a link to a need opens its goal's page at the need", () => {
  expect(needLink("g-1", "raise_budget")).toBe("/goals/g-1?need=raise_budget");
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
