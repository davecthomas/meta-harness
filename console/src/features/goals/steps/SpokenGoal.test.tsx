import type { ReactNode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, useServedAccess } from "../../../access";
import { theme } from "../../../theme";
import { FORM_QUIET_MS } from "../../speech/conversation";
import { fakeTalk, type FakeSocket } from "../../speech/fakeTalk";
import { NewGoal } from "../NewGoal";
import { MIN_CHARS, WAIT_MS } from "../SimilarGoals";

// New goal filled in by a spoken conversation: what the planner's `fill` frames do to the page, and what the page
// tells it. Each goes through the page's own controls, so these tests read the page as a person sees it.

type Row = Record<string, any>;

const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
const TRACKER = { description: "", settings: [], credentials: [], missing_credentials: [], signed_in: true, configured: true, writes_progress: true, issue_url_prefix: null, goal_settings: [], goal_defaults: {} };
const kind = (name: string, label: string, stages = ["plan", "build"], may_stop_after = stages) => ({ name, label, says: "", stages, may_stop_after, sysadmin: false });
const TYPES = [
  kind("issues", "Issues that already exist"),
  kind("spec", "A document", ["review", "improve", "plan", "build"]),
  kind("describe", "I'll describe it"),
  kind("watch", "Watch a label", ["plan", "build"], ["build"]),
  { ...kind("pull_request", "A pull request", ["comment", "build", "merge"]), default_stop: "build", labels: { build: "Review, comment, and fix" } },
];
const PROPOSAL = { goal_id: null, statement: "Add a CSV export of runs. Done when a run downloads.", added: [], questions: ["Which runs?"], model: "m", usd_cost: "0.01" };
const LONG = "Add a CSV export of the runs table to its page.";

// A fake API over two repos. extra: answers a call in place of it.
function stub(created: Row[] = [], extra: (url: string, init?: RequestInit) => Promise<Response> | null = () => null) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const answer = extra(url, init);
    if (answer) return answer;
    if (url.startsWith("/v1/repos?") || url === "/v1/repos") return respond({ repos: [{ name: "acme/web" }, { name: "acme/api" }] });
    if (url === "/v1/trackers") return respond({ default: "github", trackers: [{ ...TRACKER, scheme: "github", title: "GitHub Issues" }, { ...TRACKER, scheme: "mh", title: "None: no issue tracking", built_in: true }] });
    if (url === "/v1/goals/types") return respond({ types: TYPES });
    if (url === "/v1/goals/budget-ceiling") return respond({ ceiling_usd: "100" });
    if (url.startsWith("/v1/labels")) return respond({ repos: ["acme/web"], labels: [{ label: "muxxy:bootstrap", total: 2, held: 0, held_by: [], repos: { "acme/web": 2 } }] });
    if (url === "/v1/goals/title") return respond({ title: "Add a CSV export" });
    if (url === "/v1/goals/enrich") return respond(PROPOSAL);
    if (url === "/v1/goals/draft") return respond({ title: "Fix the save bugs", statement: "Fix the two save bugs.", theme: "", modality: "fix", model: "m", usd_cost: "0" });
    if (url === "/v1/goals" && init?.method === "POST") {
      created.push(JSON.parse(String(init.body)));
      return respond({ id: "g-1" }, 201);
    }
    return respond({ detail: "not stubbed" }, 404);
  });
}

function FromMe({ children }: { children: ReactNode }) {
  return <AccessProvider value={useServedAccess()}>{children}</AccessProvider>;
}

const frames = (socket: FakeSocket, type: string): Row[] =>
  socket.sent.filter((frame): frame is string => typeof frame === "string").map((frame) => JSON.parse(frame)).filter((frame) => frame.type === type);
const field = (form: Row, name: string): Row | undefined => form.fields.find((one: Row) => one.name === name);
const button = (form: Row, label: string): Row | undefined => form.buttons.find((one: Row) => one.label === label);

// New goal, with no conversation on yet.
async function newGoal(address = "/goals/new") {
  const fake = fakeTalk();
  // A data router, as the console has (main.tsx): a step in the address is drawn a moment after it is asked for.
  const router = createMemoryRouter(
    [
      { path: "/goals/new", element: <FromMe><NewGoal conversation={fake.conversation} /></FromMe> },
      { path: "/goals/:goalId", element: <p>Goal page</p> },
    ],
    { initialEntries: [address] },
  );
  render(<MantineProvider theme={theme}><RouterProvider router={router} /></MantineProvider>);
  await screen.findByTestId("source-describe");
  return fake;
}

// New goal with a conversation on. fill: sends what the planner would against the form as it was last told, and gives
// the answer.
async function talk(address = "/goals/new") {
  const fake = await newGoal(address);
  act(() => fake.conversation.press());
  const socket = await act(() => fake.started());
  let count = 0;
  await waitFor(() => expect(frames(socket, "form").at(-1)?.form).toBeTruthy());
  const told = () => socket.sent.filter((frame): frame is string => typeof frame === "string").map((frame) => JSON.parse(frame)).filter((frame) => frame.type === "form" || frame.type === "filled").at(-1)?.form as Row;
  const fill = async (set: Row, press = "", yes = false): Promise<Row> => {
    const id = `f-${++count}`;
    await act(async () => socket.hears.frame(JSON.stringify({ type: "fill", id, version: told().version, set, press, yes })));
    return waitFor(() => {
      const answer = frames(socket, "filled").find((frame) => frame.id === id);
      expect(answer).toBeDefined();
      return answer!;
    }, { timeout: 8000 });
  };
  return { fake, socket, fill, told };
}

const quiet = () => act(() => new Promise((done) => setTimeout(done, FORM_QUIET_MS + 60)));
const open = (n: number) => screen.queryByTestId(`step-${n}`)?.getAttribute("data-open") === "true";
const description = () => screen.getByTestId<HTMLTextAreaElement>("description");

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("a goal described by voice is filled in step by step, improved once and saved on a yes", async () => {
  const created: Row[] = [];
  stub(created);
  const { fill, told } = await talk();
  expect(told()).toMatchObject({ name: "New goal", page: "/goals/new", step: 1, steps: [{ step: 1, question: "What does the goal start from?", lacks: "Choose what the goal starts from, in step 1." }] });

  // The start opens step 2, which a described goal can leave to Muxxy.
  let { form } = await fill({ source: "describe" });
  expect(open(2)).toBe(true);
  expect(form).toMatchObject({ step: 2, steps: [{}, { lacks: null }, { lacks: "Describe the goal in step 3." }, {}] });
  // A repo opens step 3, and the description stays there, where Improve with AI is.
  ({ form } = await fill({ repos: ["acme/web"] }));
  expect(form.step).toBe(3);
  ({ form } = await fill({ statement: "Add CSV export" }));
  expect(description().value).toBe("Add CSV export");
  expect(form).toMatchObject({ step: 3 });

  ({ form } = await fill({}, "Improve with AI"));
  expect(form.questions).toEqual(["Which runs?"]);
  expect(description().value).toBe(PROPOSAL.statement);
  expect(screen.getByTestId("improve-questions").textContent).toContain("Which runs?");

  ({ form } = await fill({}, "Continue"));
  expect(open(4)).toBe(true);
  const answer = await fill({ autonomy: "ask", max_usd: 40 });
  expect(screen.getByTestId("autonomy-says").textContent).toMatch(/^Muxxy asks you before/);
  // The budget is under More, which opens so the person sees it.
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: /^Budget/ }).value).toBe("$40");
  expect(button(answer.form, "Save and plan")).toEqual({ label: "Save and plan", why: null, asks: true });

  const saved = await fill({}, "Save and plan", true);
  expect(saved).toMatchObject({ pressed: true, why: "", form: null });
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created).toHaveLength(1);
  expect(created[0]).toMatchObject({ statement: PROPOSAL.statement, repos: ["acme/web"], autonomy: "ask", max_usd: "40", modality: "feature", start: true });
});

test("what a person clicks and types is in the next form frame, and Muxxy goes on from it", async () => {
  stub();
  const { fill, socket, told } = await talk();
  fireEvent.click(screen.getByTestId("source-describe"));
  await quiet();
  expect(frames(socket, "form").at(-1)?.form).toMatchObject({ step: 2 });
  expect(field(told(), "source")?.value).toBe("describe");

  fireEvent.click(within(screen.getByTestId("step-2")).getByRole("button", { name: "Continue" }));
  fireEvent.change(await screen.findByTestId("description"), { target: { value: "Typed by hand" } });
  await quiet();
  expect(field(told(), "statement")?.value).toBe("Typed by hand");
  // A budget said next goes on from what they typed.
  const { form } = await fill({ max_usd: 5 });
  expect(form.step).toBe(4);
  expect(screen.getByTestId("answer-3").textContent).toBe("Typed by hand");
});

test("a failed save shows beside the button and is told, and the form keeps what it holds", async () => {
  const refused = vi.fn();
  stub([], (url, init) => {
    if (url !== "/v1/goals" || init?.method !== "POST") return null;
    refused();
    return respond({ detail: "You have 3 open goals, the most you may have. End one first." }, 409);
  });
  const { fill } = await talk();
  await fill({ source: "describe" });
  await fill({ repos: ["acme/web"], statement: "Add CSV export" });
  await fill({}, "Continue");
  // Without the yes, nothing is sent.
  expect(await fill({}, "Save")).toMatchObject({ pressed: false });
  expect(refused).not.toHaveBeenCalled();
  const answer = await fill({}, "Save", true);
  expect(refused).toHaveBeenCalledTimes(1);
  expect(answer).toMatchObject({ pressed: true, why: "You have 3 open goals, the most you may have. End one first. Nothing changed." });
  expect(screen.getByTestId("goal-not-saved").textContent).toContain("You have 3 open goals");
  expect(field(answer.form, "statement")?.value).toBe("Add CSV export");
});

// Each start, with what a person says for it once it is picked, and what the goal is then sent with.
const PULL = "https://github.com/acme/web/pull/7";
const STARTS: { source: string; says: Row; sent: Row; press: string }[] = [
  {
    source: "watch",
    says: { label: "muxxy:bootstrap", max_usd: 25 },
    sent: { label: "muxxy:bootstrap", watch: { repos: [] }, max_usd: "25" },
    press: "Start watching",
  },
  {
    source: "issues",
    says: { repos: ["acme/web"], refs: ["github:acme/web#12"] },
    sent: { refs: ["github:acme/web#12"], statement: "Fix the two save bugs.", modality: "fix" },
    press: "Save and plan",
  },
  {
    source: "spec",
    says: { repos: ["acme/web"], "spec.path": "docs/export.md" },
    sent: { spec: { name: "docs/export.md", text: "# Export\n\nRuns as CSV.", source: "file", repo: "acme/web" } },
    press: "Save, review, improve, and plan",
  },
  {
    source: "pull_request",
    says: { repos: ["acme/web"], pull_request: PULL, stops_after: "comment" },
    sent: { pull_request: PULL, repos: ["acme/web"], stops_after: "comment" },
    press: "Save and review",
  },
];

test.each(STARTS)("a goal that starts from $source is filled in and saved as it is by hand", async ({ source, says, sent, press }) => {
  const created: Row[] = [];
  stub(created, (url) => {
    if (url.startsWith("/v1/trackers/issues/find")) return respond({ found: [{ key: "acme/web#12", issue: { ref: "github:acme/web#12", number: 12, title: "Save twice", labels: [], status: "", updated_at: "", repo: "acme/web", held_by: null }, why: "" }] });
    if (url.includes("/spec-files/text")) return respond({ path: "docs/export.md", name: "docs/export.md", text: "# Export\n\nRuns as CSV." });
    if (url.includes("/spec-files")) return respond({ files: [{ path: "docs/export.md" }], complete: true });
    if (url === "/v1/goals/draft-from-spec") return respond({ title: "Export", statement: "Export runs as CSV.", model: "m", usd_cost: "0" });
    if (url.includes("/pulls")) return respond({ pulls: [{ number: 7, title: "Export", url: PULL, author: "ana", draft: false, offered: true, why_not: "" }] });
    return null;
  });
  const { fill } = await talk();
  await fill({ source });
  let answer = await fill(says);
  expect(answer.not_set).toEqual([]);
  if (answer.form.step === 3) answer = await fill({}, "Continue");
  expect(button(answer.form, press)?.why).toBeNull();
  expect(await fill({}, press, true)).toMatchObject({ pressed: true, why: "", form: null });
  expect(created).toHaveLength(1);
  expect(created[0]).toMatchObject(sent);
});

test("a value its list lacks is not filled in, and the answer says why", async () => {
  stub([], (url) => (url.startsWith("/v1/trackers/issues/find") ? respond({ found: [{ key: "acme/web#9", issue: null, why: "acme/web#9 was not found" }] }) : null));
  const { fill } = await talk();
  await fill({ source: "issues" });
  const { not_set, form } = await fill({ repos: ["acme/web"], label: "no such label", refs: ["github:acme/web#9"], max_usd: 500 });
  expect(not_set).toEqual([
    { name: "label", why: '"no such label" is not one of the choices for Label.' },
    { name: "refs", why: "acme/web#9 was not found." },
    { name: "max_usd", why: "Budget takes $100 at the most." },
  ]);
  expect(field(form, "label")).toMatchObject({ value: "", needed: true, choices: [{ value: "muxxy:bootstrap" }] });
  expect(form.step).toBe(3);
});

test("a described goal goes on while its labels are still being read, and the form says they are", async () => {
  stub([], (url) => (url.startsWith("/v1/labels") ? new Promise(() => {}) : null));
  const { fill } = await talk();
  await fill({ source: "describe" });
  await fill({ repos: ["acme/web"], statement: LONG });
  const { form } = await fill({}, "Continue");
  expect(form.step).toBe(4);
  expect(field(form, "label")).toMatchObject({ step: 4, choices: [], reading: true, needed: false });
});

test("a save asks about a similar goal in the form, and the answer lets the same save go on", async () => {
  const created: Row[] = [];
  const similar = { goal_id: "g-9", title: "Export runs", since: "2026-12-01T00:00:00Z", score: 0.9, status: "active" };
  let full = true;
  stub(created, (url, init) => {
    if (url === "/v1/goals/similar") return respond({ goals: [similar] });
    // The first save fails, a moment after it is sent.
    if (url !== "/v1/goals" || init?.method !== "POST" || !full) return null;
    full = false;
    return new Promise((done) => setTimeout(done, 40)).then(() => respond({ detail: "You have 3 open goals. End one first." }, 409));
  });
  const { fill } = await talk();
  await fill({ source: "describe" });
  await fill({ repos: ["acme/web"], statement: LONG });
  expect(LONG.length).toBeGreaterThan(MIN_CHARS);
  await screen.findByTestId("similar-goals", {}, { timeout: WAIT_MS + 3000 });
  await fill({}, "Continue");

  const { form, why } = await fill({}, "Save", true);
  expect(why).toBe("");
  expect(form.asks).toBe('Is this the same work as "Export runs"?');
  expect(form.buttons.filter((one: Row) => one.answers).map((one: Row) => one.label)).toEqual(["Yes, same work", "No, different"]);
  expect(button(form, "Save")).toBeUndefined();
  expect(created).toHaveLength(0);

  // The answer waits for the save it let go on, so a failure of it is told.
  const answer = await fill({}, "No, different");
  expect(answer).toMatchObject({ pressed: true, form: { asks: "" } });
  expect(answer.why).toContain("You have 3 open goals. End one first.");
  expect(created).toHaveLength(0);

  // Saved again, it does not ask twice.
  expect(await fill({}, "Save", true)).toMatchObject({ pressed: true, why: "", form: null });
  expect(created).toHaveLength(1);
  expect(created[0]).toMatchObject({ statement: LONG, start: false });
});

test("New goal gives its form, and makes the reads it needs, only while a conversation is on", async () => {
  const asked: string[] = [];
  stub([], (url) => (asked.push(url), null));
  const fake = await newGoal();
  const given = vi.spyOn(fake.conversation, "form");
  fireEvent.click(screen.getByTestId("source-describe"));
  await quiet();
  expect(given).not.toHaveBeenCalled();
  expect(asked).not.toContain("/v1/goals/budget-ceiling");

  // A conversation that starts now is told what the person has already picked.
  act(() => fake.conversation.press());
  const socket = await act(() => fake.started());
  await waitFor(() => expect(field(frames(socket, "form").at(-1)?.form ?? { fields: [] }, "source")?.value).toBe("describe"));
  await waitFor(() => expect(asked).toContain("/v1/goals/budget-ceiling"));

  act(() => fake.conversation.dismiss());
  expect(given).toHaveBeenLastCalledWith(null);
});
