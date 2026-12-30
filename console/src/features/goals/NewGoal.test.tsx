import type { ReactNode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, RouterProvider, Routes, createMemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { NewGoal } from "./NewGoal";
import { changed } from "../../data";
import { holdSends, isBusy } from "../../pressTest";
import { CHECK_FIRST } from "../../action";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { AccessProvider, useServedAccess } from "../../access";

// The access the console reads from GET /v1/me, as App provides every page (access.ts).
function FromMe({ children }: { children: ReactNode }) {
  return <AccessProvider value={useServedAccess()}>{children}</AccessProvider>;
}


// The New goal page, one decision at a time (docs/technical-design.md).

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

const BASE = { description: "", settings: [], credentials: [], missing_credentials: [], signed_in: true, configured: true, writes_progress: true, issue_url_prefix: null, goal_settings: [], goal_defaults: {} };
const TRACKERS = { default: "github", trackers: [{ ...BASE, scheme: "github", title: "GitHub Issues" }, { ...BASE, scheme: "mh", title: "None: no issue tracking", built_in: true }] };
// The goal types as the planner serves them (GET /v1/goals/types): step 1 draws its cards from them.
// A type that may stop after its review reviews and improves its document before it plans.
const DOCUMENT_STAGES = ["review", "improve", "plan", "build"];
const kind = (name: string, label: string, says: string, may_stop_after = ["plan", "build"], sysadmin = false) => ({ name, label, says, stages: may_stop_after.includes("review") || name === "spec" ? DOCUMENT_STAGES : ["plan", "build"], may_stop_after, sysadmin });
const TYPES = {
  types: [
    kind("issues", "Issues that already exist", "Muxxy works on open issues as they are."),
    kind("spec", "A document", "Muxxy reviews a document, improves it, plans it and builds it.", DOCUMENT_STAGES),
    kind("describe", "I'll describe it", "A planner splits your description into tasks."),
    kind("watch", "Watch a label", "Muxxy takes in each open issue with a label.", ["build"]),
    kind("self_healing", "Self-healing system", "Muxxy fixes the problems System health finds.", ["build"], true),
  ],
};

// A fake API over one repo. asked: every call, by method and address; created: each goal posted.
function stub(created: Record<string, unknown>[], asked: string[] = [], extra: (url: string, init?: RequestInit) => Promise<Response> | null = () => null) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    // A draft saves nothing, so the edge may send it again when a restart cuts it short.
    if (url === "/v1/goals/draft") expect(new Headers(init?.headers).get("X-MH-Repeatable")).toBe("1");
    const answer = extra(url, init);
    if (answer) return answer;
    if (url === "/v1/repos" || url === "/v1/repos?pushable=1") return respond({ repos: [{ name: "o/a" }] });
    if (url === "/v1/trackers") return respond(TRACKERS);
    if (url === "/v1/goals/types") return respond(TYPES);
    if (url.startsWith("/v1/labels")) return respond({ repos: ["o/a"], labels: [{ label: "bug", total: 2, repos: { "o/a": 2 } }] });
    if (url === "/v1/goals/title") return respond({ title: "Add a CSV export" });
    if (url === "/v1/goals/draft")
      return respond({ title: "Fix the save bugs", statement: "Fix the two save bugs users hit.", theme: "", modality: "fix", model: "m", usd_cost: "0", label: "bug", labels: ["bug"], repos: ["o/a"], refs: [] });
    if (url === "/v1/goals" && init?.method === "POST") {
      created.push(JSON.parse(String(init.body)));
      return respond({ id: "g-1" }, 201);
    }
    return respond({ detail: "not stubbed" }, 404);
  });
}

function show() {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/new"]}>
        <Routes>
          <Route path="/goals/new" element={<FromMe><NewGoal /></FromMe>} />
          <Route path="/goals/:goalId" element={<p>Goal page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

async function pick(source: "issues" | "spec" | "describe" | "watch" | "pull_request") {
  const card = await screen.findByTestId(`source-${source}`);
  await waitFor(() => expect(card.hasAttribute("disabled")).toBe(false));
  fireEvent.click(card);
}

async function next(panel: number) {
  const button = within(screen.getByTestId(`step-${panel}`)).getByRole("button", { name: "Continue" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
}

test("only the first question shows at first, and each answer opens the next", async () => {
  stub([]);
  show();

  expect(await screen.findByText("What does the goal start from?")).toBeTruthy();
  expect(screen.queryByTestId("step-2")).toBeNull();
  expect(screen.queryByLabelText(/Description/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Save/ })).toBeNull();
  expect(screen.getByRole("heading", { name: "New goal" })).toBeTruthy();

  await pick("describe");
  // The first panel folds to its answer, with a pencil; the second opens.
  expect(screen.getByTestId("answer-1").textContent).toBe("I'll describe it");
  expect(screen.getByTestId("step-2").getAttribute("data-open")).toBe("true");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  expect(screen.queryByTestId("step-3")).toBeNull();
});

test("a described goal gets a written title as the page's title, and is saved to be planned", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created);
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);

  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);

  // The title is written from the description and becomes the page's title, with a pencil to change it.
  expect(await screen.findByRole("heading", { name: "Add a CSV export" })).toBeTruthy();
  expect(screen.getByText("How much Muxxy does without asking")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({
    title: "Add a CSV export",
    statement: "Add CSV export",
    repos: ["o/a"],
    modality: "feature",
    autonomy: "standard",
    start: true,
  });
});

test("a described goal is saved with nothing asked first and no look for similar goals, however long the description waits", async () => {
  fakeTime();
  const [created, asked]: [Record<string, unknown>[], string[]] = [[], []];
  const statement = "Add a CSV export of the runs table to its page, with every column.";
  stub(created, asked);
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: statement } });
  await pass(5000);
  await next(3);
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created).toHaveLength(1);
  expect(created[0]).toMatchObject({ statement });
  expect(asked.filter((call) => call.startsWith("POST /v1/goals"))).toEqual(["POST /v1/goals/title", "POST /v1/goals"]);
});

test("a goal on issues that exist has its description and title written from them, and is planned first", async () => {
  const created: Record<string, unknown>[] = [];
  const asked: string[] = [];
  stub(created, asked);
  show();
  await pick("issues");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);

  fireEvent.change(screen.getByRole("combobox", { name: /^Label/ }), { target: { value: "bug" } });
  await next(3);

  // The system writes the description: the operator typed none.
  expect(await screen.findByRole("heading", { name: "Fix the save bugs" })).toBeTruthy();
  expect(asked).toContain("POST /v1/goals/draft");
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ statement: "Fix the two save bugs users hit.", label: "bug", modality: "fix", title: "Fix the save bugs" });
});

// The open issues of label bug, and a draft the test answers when it likes.
function heldDrafts() {
  const bodies: { labels: string[] }[] = [];
  const answers: ((r: Response) => void)[] = [];
  const extra = (url: string, init?: RequestInit) => {
    if (url.startsWith("/v1/repos/o/a/issues")) {
      const label = new URL(url, "http://x").searchParams.get("label");
      return respond({ issues: label === "bug" || label === "ux" ? [{ ref: `o/a#${label}`, title: "One", held_by: null }] : [], next_cursor: null, total: 1 });
    }
    if (url !== "/v1/goals/draft") return null;
    bodies.push(JSON.parse(String(init?.body)));
    return new Promise<Response>((resolve) => answers.push(resolve));
  };
  const reply = async (n: number, title: string, statement: string) => {
    const response = await respond({ title, statement });
    await act(async () => answers[n](response));
  };
  return { bodies, answers, extra, reply };
}

async function toIssues() {
  show();
  await pick("issues");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
}

const typeLabel = (value: string) => fireEvent.change(screen.getByRole("combobox", { name: /^Label/ }), { target: { value } });
const description = () => screen.getByTestId("description") as HTMLTextAreaElement;

test("choosing a label writes the description in its own step, with the writing animation, before Continue", async () => {
  const drafts = heldDrafts();
  stub([], [], drafts.extra);
  await toIssues();
  typeLabel("bug");

  // The writing starts with the label, before Continue.
  await waitFor(() => expect(drafts.bodies).toHaveLength(1));
  expect(drafts.bodies[0].labels).toEqual(["bug"]);
  expect(screen.queryByTestId("step-4")).toBeNull();
  // The description is in step 4, where it shows the writing inside the field.
  await next(3);
  const marker = within(screen.getByTestId("step-4")).getByTestId("ai-writing-field");
  expect(within(marker).getByText("AI is writing")).toBeTruthy();
  await drafts.reply(0, "Fix the save bugs", "Fix the bug.");

  await waitFor(() => expect(description().value).toBe("Fix the bug."));
  expect(screen.queryByTestId("ai-writing-field")).toBeNull();
  // Continue had nothing left to write.
  expect(drafts.bodies).toHaveLength(1);
});

test("another label writes the description again, and the first label's late answer is dropped", async () => {
  const drafts = heldDrafts();
  stub([], [], drafts.extra);
  await toIssues();
  typeLabel("bug");
  await waitFor(() => expect(drafts.bodies).toHaveLength(1));
  typeLabel("ux");
  await waitFor(() => expect(drafts.bodies).toHaveLength(2));
  await next(3);
  await drafts.reply(1, "Fix the screens", "Fix the screens.");
  await drafts.reply(0, "Late", "Late.");

  expect(drafts.bodies[1].labels).toEqual(["ux"]);
  await waitFor(() => expect(description().value).toBe("Fix the screens."));
});

test("what the operator types while the description is being written is kept", async () => {
  const drafts = heldDrafts();
  stub([], [], drafts.extra);
  await toIssues();
  typeLabel("bug");
  await waitFor(() => expect(drafts.bodies).toHaveLength(1));
  await next(3);
  fireEvent.change(description(), { target: { value: "My own words" } });
  expect(screen.queryByTestId("ai-writing-field")).toBeNull();
  await drafts.reply(0, "Fix the save bugs", "Fix the bug.");

  expect(description().value).toBe("My own words");
});

test("a description that could not be written says why, and Try again writes it", async () => {
  const drafts = heldDrafts();
  stub([], [], drafts.extra);
  await toIssues();
  typeLabel("bug");
  await waitFor(() => expect(drafts.answers).toHaveLength(1));
  await next(3);
  const refused = await respond({ detail: "The model gave no answer." }, 422);
  await act(async () => drafts.answers[0](refused));

  const failed = await screen.findByTestId("draft-failed");
  expect(failed.textContent).toContain("The model gave no answer.");
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(drafts.answers).toHaveLength(2));
  await drafts.reply(1, "Fix the save bugs", "Fix the bug.");
  await waitFor(() => expect(description().value).toBe("Fix the bug."));
  expect(screen.queryByTestId("draft-failed")).toBeNull();
});

test("a label with no open issue writes nothing", async () => {
  const drafts = heldDrafts();
  stub([], [], drafts.extra);
  await toIssues();
  typeLabel("bu");
  await act(() => new Promise((resolve) => setTimeout(resolve, 1000)));

  expect(drafts.bodies).toHaveLength(0);
  expect(screen.queryByTestId("ai-writing-field")).toBeNull();
});

test("a title the operator wrote with the pencil is kept over one written for them", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created);
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  await screen.findByRole("heading", { name: "Add a CSV export" });

  fireEvent.click(screen.getByRole("button", { name: "Change the goal's title" }));
  const field = screen.getByLabelText("The goal's title");
  fireEvent.change(field, { target: { value: "Exports" } });
  fireEvent.blur(field);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ title: "Exports", start: false });
});

test("a panel's pencil opens it again, and another source starts the goal's makeup again", async () => {
  stub([]);
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  await screen.findByText("How much Muxxy does without asking");

  fireEvent.click(screen.getByRole("button", { name: "Change: What does the goal start from?" }));
  expect(screen.getByTestId("step-1").getAttribute("data-open")).toBe("true");
  await pick("issues");
  // The description was the operator's, so it stays; the issues are asked for afresh.
  expect(screen.getByTestId("answer-1").textContent).toBe("Issues that already exist");
});

test("step 1 draws each card's label and words from the planner's list of goal types, in its order", async () => {
  const served = { types: [kind("describe", "Say what you want", "Muxxy plans what you say."), kind("spec", "A document", "Muxxy reviews it, plans it and builds it.", DOCUMENT_STAGES)] };
  stub([], [], (url) => (url === "/v1/goals/types" ? respond(served) : null));
  show();

  const describe = await screen.findByTestId("source-describe");
  await waitFor(() => expect(describe.textContent).toContain("Muxxy plans what you say."));
  expect(describe.textContent).toContain("Say what you want");
  expect(screen.getByTestId("source-spec").textContent).toBe("A documentMuxxy reviews it, plans it and builds it.");
  // Only the types the planner serves are cards, in its order.
  expect(screen.getAllByTestId(/^source-/).map((card) => card.getAttribute("data-testid"))).toEqual(["source-describe", "source-spec"]);
  expect(screen.queryByTestId("read-failed")).toBeNull();

  await pick("describe");
  expect(screen.getByTestId("answer-1").textContent).toBe("Say what you want");
});

test("when the list of goal types cannot be read, step 1 says why and still offers each card by its label", async () => {
  stub([], [], (url) => (url === "/v1/goals/types" ? respond({ detail: "No such list." }, 404) : null));
  show();

  const failed = await screen.findByTestId("read-failed");
  expect(failed.textContent).toContain("Could not read the kinds of goal");
  expect(screen.getAllByTestId(/^source-/).map((card) => card.getAttribute("data-testid"))).toEqual(["source-issues", "source-spec", "source-describe", "source-watch", "source-pull_request"]);
  expect(screen.getByTestId("source-spec").textContent).toBe("A document");

  await pick("describe");
  expect(screen.getByTestId("answer-1").textContent).toBe("I'll describe it");
  expect(screen.getByTestId("step-2").getAttribute("data-open")).toBe("true");
});

test("until the list of goal types is read, step 1 says it is reading it and offers no card", async () => {
  let release: () => void = () => {};
  const held = new Promise<Response>((resolve) => (release = () => resolve(new Response(JSON.stringify(TYPES), { status: 200, headers: { "Content-Type": "application/json" } }))));
  stub([], [], (url) => (url === "/v1/goals/types" ? held : null));
  show();

  const reading = await screen.findByTestId("sources-reading");
  expect(reading.getAttribute("aria-busy")).toBe("true");
  expect(reading.textContent).toBe("Reading the kinds of goal.");
  expect(screen.queryAllByTestId(/^source-/)).toEqual([]);

  release();
  expect((await screen.findByTestId("source-spec")).textContent).toBe("A documentMuxxy reviews a document, improves it, plans it and builds it.");
  expect(screen.queryByTestId("sources-reading")).toBeNull();
});

test("issues that exist cannot be chosen with no issue tracker set up, and say why", async () => {
  stub([], [], (url) => (url === "/v1/trackers" ? respond({ default: "mh", trackers: [{ ...BASE, scheme: "mh", title: "None", built_in: true }] }) : null));
  show();
  const card = await screen.findByTestId("source-issues");
  await waitFor(() => expect(card.hasAttribute("disabled")).toBe(true));
  expect(card.textContent).toContain("No issue tracker is set up yet");
});

test("a goal planned from an uploaded spec sends the file, with the title and description written from it", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], (url) =>
    url === "/v1/goals/draft-from-spec" ? respond({ title: "Data export", statement: "Users can export their data as CSV.", spec: "exports-prd.md" }) : null,
  );
  show();
  await pick("spec");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);

  fireEvent.click(screen.getByRole("radio", { name: "Upload a file" }));
  const file = new File(["# Exports\n\n- An export button.\n"], "exports-prd.md", { type: "text/markdown" });
  fireEvent.change(screen.getByTestId("spec-field").querySelector("input[type=file]")!, { target: { files: [file] } });
  await screen.findByTestId("spec-loaded");
  expect(await screen.findByRole("heading", { name: "Data export" })).toBeTruthy();
  await next(3);
  // A document is reviewed before it is planned.
  fireEvent.click(await screen.findByRole("button", { name: "Save, review, improve, and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0].spec).toEqual({ name: "exports-prd.md", text: "# Exports\n\n- An export button.\n", source: "upload" });
  expect(created[0].stops_after).toBe("build");
  expect(created[0]).toMatchObject({ title: "Data export", statement: "Users can export their data as CSV.", modality: "feature" });
});

// A pull request goal stops after Review and comment, Review, comment, and fix (picked at first), or Merge, left to
// right, and its button and note say what each does.
const PULL_TYPE = {
  name: "pull_request",
  label: "A pull request",
  says: "Muxxy reviews an open pull request and posts the review on it.",
  stages: ["comment", "build", "merge"],
  may_stop_after: ["comment", "build", "merge"],
  labels: { comment: "Review and comment", build: "Review, comment, and fix", merge: "Merge" },
  default_stop: "build",
  sysadmin: false,
};
const PULL = { number: 12, url: "https://github.com/o/a/pull/12", title: "Fix the login", author: "dana", branch: "dana/login", draft: false, updated_at: "", offered: true, why_not: "" };

test.each([
  ["Review and comment", "comment", "Save and review", "Review pull request #12.", "pushes nothing"],
  ["Review, comment, and fix", "build", "Save, review, and fix", "Review and fix pull request #12.", "Then you merge it."],
  ["Merge", "merge", "Save, review, fix, and merge", "Review and fix pull request #12.", "Then Muxxy merges it."],
])("a pull request goal stops after the stage picked: %s", async (stage, sent, label, statement, note) => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], (url) =>
    url === "/v1/goals/types" ? respond({ types: [...TYPES.types, PULL_TYPE] }) : url === "/v1/repos/o/a/pulls" ? respond({ repo: "o/a", pulls: [PULL] }) : null,
  );
  show();
  await pick("pull_request");
  const repo = await within(await screen.findByTestId("step-2")).findByLabelText("Repository");
  if ((repo as HTMLInputElement).value !== "o/a") {
    fireEvent.click(repo);
    fireEvent.click(await screen.findByRole("option", { name: "o/a" }));
  }
  await next(2);
  fireEvent.click(await screen.findByTestId("pull-pick"));
  fireEvent.click(await screen.findByText("#12 Fix the login (dana)"));
  const stops = within(screen.getByTestId("stop-after"));
  expect(Array.from(screen.getByTestId("stop-after").querySelectorAll("[data-step]")).map((mark) => mark.getAttribute("data-step"))).toEqual(["comment", "build", "merge"]);
  expect(stops.getByRole("slider").getAttribute("aria-valuetext")).toBe("Review, comment, and fix");
  await stopAt(stage);
  await next(3);
  const button = await screen.findByRole("button", { name: label });
  expect(screen.getByTestId("plan-note").textContent).toContain(note);
  fireEvent.click(button);

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ stops_after: sent, statement, pull_request: PULL.url, repos: ["o/a"] });
});

// Which document? asks where a goal from a document stops, with Build picked.
test.each([
  ["Build", "build", "Save, review, improve, and plan"],
  ["Plan", "plan", "Save, review, improve, and plan"],
  ["Improve", "improve", "Save, review, and improve"],
  ["Review", "review", "Save and review"],
])("a goal from a document stops after the stage picked: %s", async (stage, sent, label) => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], (url) =>
    url === "/v1/goals/draft-from-spec" ? respond({ title: "Data export", statement: "Users can export their data as CSV.", spec: "exports-prd.md" }) : null,
  );
  show();
  await pick("spec");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.click(screen.getByRole("radio", { name: "Upload a file" }));
  const file = new File(["# Exports\n"], "exports-prd.md", { type: "text/markdown" });
  fireEvent.change(screen.getByTestId("spec-field").querySelector("input[type=file]")!, { target: { files: [file] } });
  await screen.findByTestId("spec-loaded");
  const stops = within(screen.getByTestId("stop-after"));
  expect(stops.getByRole("slider").getAttribute("aria-valuetext")).toBe("Build");
  await stopAt(stage as string);
  await next(3);
  const button = await screen.findByRole("button", { name: label });
  // A goal that runs Improve says the document is fixed in a pull request.
  expect(screen.getByTestId("plan-note").textContent?.includes("Muxxy fixes the document in a pull request")).toBe(sent !== "review");
  fireEvent.click(button);

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0].stops_after).toBe(sent);
});

test("a goal from a document says document where Muxxy writes its title and description", async () => {
  stub([], [], (url) =>
    url === "/v1/goals/draft-from-spec" ? respond({ title: "Data export", statement: "Users can export their data as CSV.", spec: "exports-prd.md" }) : null,
  );
  show();
  await pick("spec");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.click(screen.getByRole("radio", { name: "Upload a file" }));
  const file = new File(["# Exports\n"], "exports-prd.md", { type: "text/markdown" });
  fireEvent.change(screen.getByTestId("spec-field").querySelector("input[type=file]")!, { target: { files: [file] } });
  await screen.findByTestId("spec-loaded");
  await next(3);

  expect((await screen.findByTestId("spec-draft-filled")).textContent).toContain("The planner still reads the full document.");
  expect(await screen.findByText("Muxxy writes this from the document. Change it, or add anything the document leaves out.")).toBeTruthy();
});

test("Stop after offers only the stages the planner says a goal from a document may stop after", async () => {
  const types = { types: [kind("spec", "A document", "Muxxy reviews a document, plans it and builds it.", ["plan", "build"])] };
  stub([], [], (url) =>
    url === "/v1/goals/types" ? respond(types) : url === "/v1/goals/draft-from-spec" ? respond({ title: "Data export", statement: "Users can export their data as CSV.", spec: "exports-prd.md" }) : null,
  );
  show();
  await pick("spec");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  const stops = within(await screen.findByTestId("stop-after"));
  await waitFor(() => expect(stops.getByText("Plan").getAttribute("data-pickable")).toBe("true"));
  expect(stops.getByText("Review").getAttribute("data-pickable")).toBe("false");
  expect(stops.getByRole("slider").getAttribute("aria-valuetext")).toBe("Build");
});

// The form under a data router, so leaving it can be blocked and asked about.
function editorRouter(created: Record<string, unknown>[], asked: string[] = [], extra: (url: string, init?: RequestInit) => Promise<Response> | null = () => null) {
  stub(created, asked, extra);
  const router = createMemoryRouter(
    [
      { path: "/goals/new", element: <NewGoal /> },
      { path: "/goals", element: <p>Goals list</p> },
      { path: "/goals/:goalId", element: <p>Goal page</p> },
    ],
    { initialEntries: ["/goals/new"] },
  );
  render(
    <MantineProvider theme={theme}>
      <RouterProvider router={router} />
    </MantineProvider>,
  );
  return router;
}

test("stepping between panels is not leaving: nothing asks, under the router the console runs", async () => {
  // On production, Continue changed the address (?step=3) and the leave-page guard asked to save: the guard
  // runs only under a data router, which the other tests here do not use.
  const router = editorRouter([]);
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);

  expect(router.state.location.search).toContain("step=3");
  expect(screen.queryByText("Discard your changes?")).toBeNull();
  expect(screen.getByTestId("step-3").getAttribute("data-open")).toBe("true");
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  expect(screen.queryByText("Discard your changes?")).toBeNull();
  expect(await screen.findByText("How much Muxxy does without asking")).toBeTruthy();
});

test("leaving a started New goal asks first: keep editing stays, discard leaves", async () => {
  const router = editorRouter([]);
  await pick("describe");

  await act(() => router.navigate("/goals"));
  expect(await screen.findByText("Discard your changes?")).toBeTruthy();
  expect(within(screen.getByRole("dialog")).queryByRole("button", { name: "Save" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(screen.queryByText("Discard your changes?")).toBeNull());

  await act(() => router.navigate("/goals"));
  fireEvent.click(await screen.findByRole("button", { name: "Discard" }));
  expect(await screen.findByText("Goals list")).toBeTruthy();
});

// A described goal filled in to its last panel, under the router, with the goal's save answered as `create` says.
async function describedUnder(create: () => Promise<Response>) {
  const router = editorRouter([], [], (url, init) => (url === "/v1/goals" && init?.method === "POST" ? create() : null));
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  await screen.findByRole("heading", { name: "Add a CSV export" });
  return router;
}

test("Save that gets no answer says Muxxy may have saved the goal, never that nothing was created", async () => {
  await describedUnder(() => Promise.reject(new TypeError("Failed to fetch")));
  const save = screen.getByRole("button", { name: "Save and plan" });
  fireEvent.click(save);

  const alert = await screen.findByTestId("goal-not-saved");
  expect(alert.textContent).toContain("Muxxy may have saved the goal");
  expect(alert.textContent).toContain(CHECK_FIRST);
  expect(alert.textContent).not.toContain("Nothing was created");
  expect(within(alert).getByTestId("said-details").textContent).toContain("Failed to fetch");
  await waitFor(() => expect(isBusy(save)).toBe(false));
});

test("an untouched New goal leaves without asking", async () => {
  const router = editorRouter([]);
  await screen.findByText("What does the goal start from?");
  await act(() => router.navigate("/goals"));
  expect(await screen.findByText("Goals list")).toBeTruthy();
});

test("backing out to the first question takes the written title with it", async () => {
  const router = editorRouter([]);
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  await screen.findByRole("heading", { name: "Add a CSV export" });

  await act(() => router.navigate("/goals/new"));

  expect(await screen.findByRole("heading", { name: "New goal" })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Add a CSV export" })).toBeNull();
  // With nothing answered, there is no title to change and no later panel.
  expect(screen.queryByRole("button", { name: "Change the goal's title" })).toBeNull();
  expect(screen.queryByTestId("step-2")).toBeNull();
});

test("the autonomy chosen last time is where a new goal starts, and this goal's choice is kept for the next", async () => {
  const created: Record<string, unknown>[] = [];
  const put: Record<string, unknown>[] = [];
  const mine = { planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: false, autonomy: "ask" }, appearance: "system", notifications: false };
  stub(created, [], (url, init) => {
    if (url !== "/v1/me/settings") return null;
    if (init?.method === "PUT") put.push(JSON.parse(String(init.body)));
    return respond(init?.method === "PUT" ? JSON.parse(String(init.body)) : mine);
  });
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);

  const levels = await screen.findByRole("radiogroup", { name: "How much Muxxy does without asking" });
  expect((within(levels).getByRole("radio", { name: "Chill" }) as HTMLInputElement).checked).toBe(true);
  fireEvent.click(within(levels).getByRole("radio", { name: "Assertive" }));
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ autonomy: "full" });
  await waitFor(() => expect(put[0]).toMatchObject({ planner: { autonomy: "full", auto_merge: true } }));
});

test("a choice the person made is kept when the store reads the settings and repos again", async () => {
  const asked: string[] = [];
  const mine = { planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: false, autonomy: "ask" }, appearance: "system", notifications: false };
  stub([], asked, (url) => (url === "/v1/me/settings" ? respond(mine) : null));
  show();
  await pick("describe");
  // The one registered repo starts chosen; the person takes it off.
  fireEvent.click(await screen.findByRole("checkbox", { name: "o/a", checked: true }));
  await screen.findByRole("checkbox", { name: "o/a", checked: false });
  const reads = () => asked.filter((call) => call === "GET /v1/me/settings").length;
  const before = reads();

  // Another tab saves the account's settings: the store reads them and the repos again.
  await act(() => changed({ kinds: ["account"] }));
  expect(reads()).toBeGreaterThan(before);
  expect(screen.getByRole("checkbox", { name: "o/a", checked: false })).toBeTruthy();
});

test("adversarial plan review starts off and then keeps the last choice", async () => {
  let mine: Record<string, unknown> = { planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: false }, appearance: "system", notifications: false };
  const created: Record<string, unknown>[] = [];
  stub(created, [], (url, init) => {
    if (url !== "/v1/me/settings") return null;
    if (init?.method === "PUT") mine = JSON.parse(String(init.body));
    return respond(mine);
  });
  const create = async (turn: boolean | null) => {
    show();
    await pick("describe");
    await screen.findByRole("checkbox", { name: "o/a", checked: true });
    await next(2);
    fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
    await next(3);
    fireEvent.click(await screen.findByTestId("more-settings"));
    const box = (await screen.findByTestId("new-goal-plan-review")) as HTMLInputElement;
    await waitFor(() => expect(box.checked).toBe(turn === null ? false : !turn));
    if (turn !== null) fireEvent.click(box);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Goal page")).toBeTruthy();
    await waitFor(() => expect((mine.planner as { plan_review?: boolean }).plan_review ?? false).toBe(turn ?? false));
    cleanup();
  };
  await create(true);
  expect(created[0]).toMatchObject({ adversarial_review: true });
  await create(false);
  expect(created[1]).toMatchObject({ adversarial_review: false });
});

test.each([
  [false, "Save, plan, and build"],
  [true, "Save and plan"],
])("at YOLO the main button says it builds too, unless the goal stops after its plan: %s", async (stopsAtPlan, label) => {
  const created: Record<string, unknown>[] = [];
  const mine = { planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: true, autonomy: "yolo" }, appearance: "system", notifications: false };
  stub(created, [], (url, init) => (url === "/v1/me/settings" ? respond(init?.method === "PUT" ? JSON.parse(String(init.body)) : mine) : null));
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  if (stopsAtPlan) await stopAt("Plan");
  await next(3);

  expect(await screen.findByRole("button", { name: label })).toBeTruthy();
  expect(screen.getByTestId("plan-note").textContent?.startsWith(`${label} starts the planner`)).toBe(true);
});

// A tracker whose goals can name a parent, as Jira's can, and its project.
const PARENTS = {
  default: "jira",
  trackers: [{
    ...BASE, scheme: "jira", title: "Jira", goal_defaults: { project: "ABC" },
    goal_settings: [
      { name: "project", label: "Project", kind: "choice", required: true, help: "" },
      { name: "parent", label: "Parent", kind: "choice", required: false, help: "" },
    ],
  }],
};
const EPIC = "Create an epic for this goal, and add child work items";

async function describeOn(trackers: unknown, created: Record<string, unknown>[]) {
  stub(created, [], (url) => {
    if (url === "/v1/trackers") return respond(trackers);
    if (url.includes("/choices/")) return respond({ choices: [{ value: "ABC", label: "ABC" }] });
    return null;
  });
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
}

test.each([[true], [false]])("a described goal on a tracker with parents asks for an epic, on by default, and sends the choice: %s", async (wanted) => {
  const created: Record<string, unknown>[] = [];
  await describeOn(PARENTS, created);
  const box = screen.getByRole("checkbox", { name: EPIC }) as HTMLInputElement;
  expect(box.checked).toBe(true);
  if (!wanted) fireEvent.click(box);
  await next(3);

  await screen.findByRole("heading", { name: "Add a CSV export" });
  if (wanted) expect(screen.getByTestId("creates-epic").textContent).toContain("creates an epic in ABC");
  else expect(screen.queryByTestId("creates-epic")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));
  await waitFor(() => expect(created.length).toBe(1));
  expect(created[0].create_epic).toBe(wanted);
});

test.each([["Review", true], ["Improve", true], ["Plan", false]])("a goal from a document that stops after %s starts with the epic box %s", async (stage, unticked) => {
  stub([], [], (url) => {
    if (url === "/v1/trackers") return respond(PARENTS);
    if (url.includes("/choices/")) return respond({ choices: [{ value: "ABC", label: "ABC" }] });
    return null;
  });
  show();
  await pick("spec");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  expect(await screen.findByRole("button", { name: "Review, improve, plan, and build from a document" })).toBeTruthy();
  expect((screen.getByRole("checkbox", { name: EPIC }) as HTMLInputElement).checked).toBe(true);
  await stopAt(stage as string);
  const box = screen.getByRole("checkbox", { name: EPIC }) as HTMLInputElement;
  expect(box.checked).toBe(!unticked);
  const title = { Review: "Review a document", Improve: "Review and improve a document", Plan: "Review, improve, and plan from a document" }[stage as string]!;
  expect(screen.getByRole("button", { name: title })).toBeTruthy();
});

// Stop after, as every type that may stop after more than one stage offers it: the planner's stops, Build picked.
// The stages on the Stop after track, in order.
const markStages = (): (string | null)[] => Array.from(document.querySelectorAll('[data-testid="stop-after"] [data-step]')).map((m) => m.getAttribute("data-step"));

const stopAfter = async () => within(await screen.findByTestId("stop-after"));

// Moves the Stop after slider to a stage by its label: Home, then ArrowRight until it reads the name.
const stopAt = async (name: string) => {
  const thumb = within(await screen.findByTestId("stop-after")).getByRole("slider");
  fireEvent.keyDown(thumb, { key: "Home" });
  for (let i = 0; i < 6 && thumb.getAttribute("aria-valuetext") !== name; i++) fireEvent.keyDown(thumb, { key: "ArrowRight" });
  expect(thumb.getAttribute("aria-valuetext")).toBe(name);
};

test.each([["Plan"], ["Build"]])("a described goal offers Stop after, on Build at first, and Plan says nothing will be built: %s", async (stage) => {
  const created: Record<string, unknown>[] = [];
  await describeOn(PARENTS, created);
  const stops = await stopAfter();
  expect(markStages()).toEqual(["plan", "build"]);
  expect(stops.getByRole("slider").getAttribute("aria-valuetext")).toBe("Build");
  await stopAt(stage);
  await next(3);

  await screen.findByRole("heading", { name: "Add a CSV export" });
  if (stage === "Plan") expect(screen.getByTestId("plans-only").textContent).toContain("Nothing is built until you press Build this plan");
  else expect(screen.queryByTestId("plans-only")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));
  await waitFor(() => expect(created.length).toBe(1));
  expect(created[0].stops_after).toBe(stage === "Plan" ? "plan" : "build");
});

// The list of goal types that cannot be read: step 1 says why, and offers each card by the label the console keeps.
const NO_TYPES = (url: string) => (url === "/v1/goals/types" ? respond({ detail: "No such list." }, 404) : null);

test("when the list of goal types cannot be read, Stop after says why, offers every stage and sends the one picked", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], NO_TYPES);
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });

  expect(within(screen.getByTestId("step-3")).getByTestId("read-failed").textContent).toContain("Could not read where the goal may stop");
  const stops = await stopAfter();
  expect(markStages()).toEqual(["review", "improve", "plan", "build"]);
  expect(stops.getByRole("slider").getAttribute("aria-valuetext")).toBe("Build");
  await stopAt("Plan");
  await next(3);
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));
  await waitFor(() => expect(created.length).toBe(1));
  expect(created[0]).toMatchObject({ stops_after: "plan" });
});

test("when the list of goal types cannot be read, a document still says Muxxy reviews it before it plans", async () => {
  stub([], [], (url) =>
    NO_TYPES(url) ?? (url === "/v1/goals/draft-from-spec" ? respond({ title: "Data export", statement: "Users can export their data as CSV.", spec: "exports-prd.md" }) : null),
  );
  show();
  await pick("spec");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.click(screen.getByRole("radio", { name: "Upload a file" }));
  const file = new File(["# Exports\n"], "exports-prd.md", { type: "text/markdown" });
  fireEvent.change(screen.getByTestId("spec-field").querySelector("input[type=file]")!, { target: { files: [file] } });
  await screen.findByTestId("spec-loaded");
  await next(3);

  expect(await screen.findByRole("button", { name: "Save, review, improve, and plan" })).toBeTruthy();
  expect(screen.getByTestId("plan-note").textContent).toContain("starts Muxxy's review of the document");
});

test("a goal on issues that exist offers Stop after and sends the stage picked", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created);
  show();
  await pick("issues");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByRole("combobox", { name: /^Label/ }), { target: { value: "bug" } });
  const stops = await stopAfter();
  expect(stops.getByRole("slider").getAttribute("aria-valuetext")).toBe("Build");
  expect(stops.queryByText("Review")).toBeNull();
  await stopAt("Plan");
  await next(3);
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ label: "bug", stops_after: "plan" });
});

test("a type that may stop after one stage shows the slider fixed at it", async () => {
  stub([]);
  show();
  await pick("watch");
  await next(2);
  await within(await screen.findByTestId("watch-label")).findByPlaceholderText("muxxy:bootstrap");
  const stops = await stopAfter();
  expect(stops.getByRole("slider").getAttribute("aria-disabled")).toBe("true");
  expect(stops.getByTestId("stop-after-fixed").textContent).toBe("This kind of goal always stops after Build.");
});

test("a tracker with no parents asks for no epic and sends no choice", async () => {
  const created: Record<string, unknown>[] = [];
  await describeOn(TRACKERS, created);
  expect(screen.queryByRole("checkbox", { name: EPIC })).toBeNull();
  await next(3);
  await screen.findByRole("heading", { name: "Add a CSV export" });
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));
  await waitFor(() => expect(created.length).toBe(1));
  expect(created[0]).not.toHaveProperty("create_epic");
});

test("a goal whose issues change a workflow file draws the GitHub permission need's button", async () => {
  const asked: string[] = [];
  const need = { what: "Muxxy needs one more GitHub permission: to change workflow files", ref: "", action: "grant_github", scope: "workflow", issues: ["o/a#1"] };
  stub([], asked, (url) => (url === "/v1/goals/scope-need" ? respond({ needs: [need] }) : null));
  show();
  await pick("issues");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByRole("combobox", { name: /^Label/ }), { target: { value: "bug" } });
  await next(3);

  const alert = await screen.findByTestId("goal-permission");
  expect(within(alert).getByRole("button", { name: "Give the permission" })).toBeTruthy();
  // Beside it, the issues that wait for it, before the goal is saved.
  expect(within(alert).getByTestId("grant-issues").textContent).toBe("Waiting: o/a#1");
  expect(asked).toContain("POST /v1/goals/scope-need");
});

const WORKFLOW_NEED = { what: "Muxxy needs one more GitHub permission: to change workflow files", ref: "", action: "grant_github", scope: "workflow", issues: ["o/a#1"] };
const APPROVAL = "https://github.com/login/oauth/authorize?scope=repo+workflow&state=n";
const CONNECTION = { enabled: true, why_off: null, state: "connected", connected: true, login: "octo", scopes: "repo", connected_at: "2026-12-01T00:00:00Z", owners: [] };

// Up to the last panel of a goal on the label bug, where the permission its issues need shows.
async function toPermission() {
  show();
  await pick("issues");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByRole("combobox", { name: /^Label/ }), { target: { value: "bug" } });
  await next(3);
}

test("Give the permission opens GitHub in a new tab, and the form keeps what the person chose", async () => {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  const tab = { opener: window as Window | null, location: { href: "" }, close: vi.fn() };
  const open = vi.fn(() => tab);
  vi.stubGlobal("open", open);
  stub([], [], (url) => (url === "/v1/goals/scope-need" ? respond({ needs: [WORKFLOW_NEED] }) : url === "/v1/github/connect" ? respond({ url: APPROVAL }) : null));
  await toPermission();

  fireEvent.click(within(await screen.findByTestId("goal-permission")).getByRole("button", { name: "Give the permission" }));
  // Opened at the press, before GitHub's address is known, so the browser does not block it.
  expect(open).toHaveBeenCalledWith("", "_blank");
  await waitFor(() => expect(tab.location.href).toBe(APPROVAL));
  expect(tab.opener).toBeNull();
  expect(assign).not.toHaveBeenCalled();
  expect(screen.getByTestId("answer-3").textContent).toContain("label bug");
  expect(screen.getByTestId("step-4").getAttribute("data-open")).toBe("true");
});

test("a permission given in another tab asks for the need again, and the warning goes", async () => {
  const asked: string[] = [];
  let scopes = "repo";
  stub([], asked, (url) =>
    url === "/v1/github/connection"
      ? respond({ ...CONNECTION, scopes })
      : url === "/v1/goals/scope-need"
        ? respond({ needs: scopes.includes("workflow") ? [] : [WORKFLOW_NEED] })
        : null,
  );
  await toPermission();
  expect(await screen.findByTestId("goal-permission")).toBeTruthy();
  const asks = () => asked.filter((call) => call === "POST /v1/goals/scope-need").length;
  const before = asks();

  // The other tab connects again with the permission: the event service says the account changed.
  scopes = "repo workflow";
  await act(() => changed({ kinds: ["account"] }));
  await waitFor(() => expect(screen.queryByTestId("goal-permission")).toBeNull());
  expect(asks()).toBe(before + 1);
});

test("a need that cannot be asked for says so beside the save buttons", async () => {
  stub([], [], (url) => (url === "/v1/goals/scope-need" ? respond({ detail: "the tracker could not be read" }, 409) : null));
  await toPermission();

  const line = await screen.findByTestId("permission-unread");
  expect(line.textContent).toBe(
    "Muxxy could not check which GitHub permissions these issues need: the tracker could not be read. You can still save. If one is missing, the goal's page shows a button to give it.",
  );
  expect(screen.queryByTestId("goal-permission")).toBeNull();
});

test("a refused save says why until the form changes, and the next press saves", async () => {
  const created: Record<string, unknown>[] = [];
  let refusals = 1;
  stub(created, [], (url, init) =>
    url === "/v1/goals" && init?.method === "POST" && refusals-- > 0 ? respond({ detail: "jira:VL-1 belongs to goal g-2, which is active. Remove it from that goal first, or leave it out" }, 409) : null,
  );
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));
  expect((await screen.findByTestId("goal-not-saved")).textContent).toContain("belongs to goal g-2");

  // Changing what the save sends means the refusal no longer applies.
  fireEvent.click(screen.getByRole("button", { name: "Change: What should it do?" }));
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export of goals" } });
  expect(screen.queryByTestId("goal-not-saved")).toBeNull();
  await next(3);
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created).toHaveLength(1);
});

test("Save and plan is busy from the press until the goal's page opens, and Save waits", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created);
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  const start = await screen.findByRole("button", { name: "Save and plan" });
  const held = holdSends();
  fireEvent.click(start);
  await waitFor(() => expect(held.sent).toContain("POST /v1/goals"));
  expect(isBusy(start)).toBe(true);
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  held.pass();
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created).toHaveLength(1);
});

// Issue keys in the description: the issues the find route reads, by key, and every draft and title asked for.
function keyed(issues: Record<string, { title: string; why?: string } | null>) {
  const drafts: { refs: string[] }[] = [];
  const titles: string[] = [];
  const answers: ((r: Response) => void)[] = [];
  const extra = (url: string, init?: RequestInit) => {
    if (url.startsWith("/v1/trackers/issues/find")) {
      const keys = new URL(url, "http://x").searchParams.get("keys")!.split(",");
      const found = keys.map((sent) => {
        // The service names an issue by its key, whether it was sent as a key or a link.
        const key = sent.replace(/^.*\/browse\//, "").replace(/\/$/, "");
        const known = issues[key];
        const n = Number(key.replace(/\D/g, ""));
        const issue = known ? { ref: `jira:${key}`, number: n, title: known.title, labels: [], status: "To Do", repo: "", updated_at: "", held_by: null } : null;
        return { key, issue, why: known?.why ?? (known ? "" : `Jira has no issue ${key}`) };
      });
      return respond({ found });
    }
    if (url === "/v1/goals/title") {
      titles.push(JSON.parse(String(init?.body)).statement);
      return null;
    }
    if (url !== "/v1/goals/draft") return null;
    drafts.push(JSON.parse(String(init?.body)));
    return new Promise<Response>((resolve) => answers.push(resolve));
  };
  return { drafts, titles, answers, extra };
}

async function toDescribe() {
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
}

const paste = (value: string) => {
  fireEvent.paste(description());
  fireEvent.change(description(), { target: { value } });
};

test("a description of only keys puts the issues in the Issues field and drafts the goal from them", async () => {
  const keys = keyed({ "VL-1": { title: "Timer stops" }, "VL-2": { title: "Export breaks" }, "VL-3": { title: "Login loops" } });
  const created: Record<string, unknown>[] = [];
  stub(created, [], keys.extra);
  await toDescribe();
  paste("VL-1 VL-2, VL-3");

  const field = await screen.findByTestId("description-issues");
  await waitFor(() => expect(within(field).getByText(/Login loops/)).toBeTruthy());
  expect(within(field).getByText(/Timer stops/)).toBeTruthy();
  expect(description().value).toBe("");
  await waitFor(() => expect(keys.drafts).toHaveLength(1));
  expect(keys.drafts[0].refs).toEqual(["jira:VL-1", "jira:VL-2", "jira:VL-3"]);

  const drafted = await respond({ title: "Fix three bugs", statement: "Fix the timer, export and login bugs.", refs: [] });
  await act(async () => keys.answers[0](drafted));
  await waitFor(() => expect(description().value).toBe("Fix the timer, export and login bugs."));
  expect(screen.getByRole("heading", { name: "Fix three bugs" })).toBeTruthy();
  await next(3);
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  // The drafted title stands: no title is written again from the drafted description.
  expect(keys.titles).toEqual([]);
  expect(created[0]).toMatchObject({ title: "Fix three bugs", refs: ["jira:VL-1", "jira:VL-2", "jira:VL-3"] });
});

test("a description of only issue links adds both issues and leaves no URL behind", async () => {
  const keys = keyed({ "VL-1": { title: "Timer stops" }, "VL-2": { title: "Export breaks" } });
  const created: Record<string, unknown>[] = [];
  stub(created, [], keys.extra);
  await toDescribe();
  paste("https://example.atlassian.net/browse/VL-1\nhttps://example.atlassian.net/browse/VL-2/");

  const field = await screen.findByTestId("description-issues");
  await waitFor(() => expect(within(field).getByText(/Export breaks/)).toBeTruthy());
  expect(within(field).getByText(/Timer stops/)).toBeTruthy();
  expect(description().value).toBe("");
  await waitFor(() => expect(keys.drafts).toHaveLength(1));
  expect(keys.drafts[0].refs).toEqual(["jira:VL-1", "jira:VL-2"]);
});

test("a sentence with two keys keeps the sentence, and the title is written from it without them", async () => {
  const keys = keyed({ "VL-7": { title: "Slow export" }, "VL-8": { title: "Export times out" } });
  const created: Record<string, unknown>[] = [];
  stub(created, [], keys.extra);
  await toDescribe();
  paste("Make exports faster. VL-7, VL-8");

  const field = await screen.findByTestId("description-issues");
  await waitFor(() => expect(within(field).getByText(/Export times out/)).toBeTruthy());
  expect(description().value).toBe("Make exports faster.");
  expect(keys.drafts).toEqual([]);
  await next(3);
  expect(await screen.findByRole("heading", { name: "Add a CSV export" })).toBeTruthy();
  expect(keys.titles).toEqual(["Make exports faster."]);
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ statement: "Make exports faster.", refs: ["jira:VL-7", "jira:VL-8"] });
});

test("a key that can't be read stays in the description, and the field says why", async () => {
  const keys = keyed({ "VL-1": { title: "Timer stops" }, "VL-9": null });
  stub([], [], keys.extra);
  await toDescribe();
  fireEvent.change(description(), { target: { value: "Fix the timer VL-1 VL-9" } });
  // Typing reads nothing; leaving the field does.
  expect(screen.queryByTestId("description-issues")).toBeNull();
  fireEvent.blur(description());

  expect(await screen.findByText("Jira has no issue VL-9")).toBeTruthy();
  expect(within(screen.getByTestId("description-issues")).getByText(/Timer stops/)).toBeTruthy();
  expect(description().value).toBe("Fix the timer VL-9");
  expect(keys.drafts).toEqual([]);

  // A key taken in by mistake comes out of the field.
  fireEvent.click(screen.getByRole("button", { name: "Take jira:VL-1 out of the goal" }));
  expect(screen.queryByText(/Timer stops/)).toBeNull();
});

test("keys pasted into a goal on issues that exist join its picked issues", async () => {
  const keys = keyed({ "VL-4": { title: "Docs" } });
  const created: Record<string, unknown>[] = [];
  stub(created, [], keys.extra);
  await toIssues();
  typeLabel("bug");
  await next(3);
  await waitFor(() => expect(keys.answers).toHaveLength(1));
  const drafted = await respond({ title: "Fix the save bugs", statement: "Fix the two save bugs users hit.", refs: [] });
  await act(async () => keys.answers[0](drafted));
  await waitFor(() => expect(description().value).toBe("Fix the two save bugs users hit."));
  paste("Fix the two save bugs users hit. VL-4");

  await waitFor(() => expect(description().value).toBe("Fix the two save bugs users hit."));
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ label: "bug", refs: ["jira:VL-4"] });
});

test("a described goal saves with no repos chosen, leaves the saved default repos alone, and says Muxxy picks them", async () => {
  const created: Record<string, unknown>[] = [];
  const put: Record<string, unknown>[] = [];
  const mine = { planner: { repos: ["o/a"], modality: "fix", latitude: null, max_usd: null, auto_merge: false, autonomy: "standard" }, appearance: "system", notifications: false };
  stub(created, [], (url, init) => {
    if (url !== "/v1/me/settings") return null;
    if (init?.method === "PUT") put.push(JSON.parse(String(init.body)));
    return respond(mine);
  });
  show();
  await pick("describe");
  fireEvent.click(await screen.findByRole("checkbox", { name: "o/a", checked: true }));
  expect(screen.getByText("Muxxy picks the repos when you save the goal.")).toBeTruthy();
  await next(2);

  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ statement: "Add CSV export", repos: [], modality: "feature" });
  expect(put.filter((body) => (body.planner as { repos: string[] }).repos.length === 0)).toEqual([]);
});

test("a described goal given a label needs its repos chosen", async () => {
  stub([]);
  show();
  await pick("describe");
  fireEvent.click(await screen.findByRole("checkbox", { name: "o/a", checked: true }));
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  expect(screen.queryByTestId("goal-lacking")).toBeNull();
  fireEvent.click(await screen.findByTestId("more-settings"));
  fireEvent.change(await screen.findByLabelText("Label"), { target: { value: "exports" } });

  expect((await screen.findByTestId("goal-lacking")).textContent).toBe("Choose the goal's repositories and tracker in step 2.");
  expect((screen.getByRole("button", { name: "Save and plan" }) as HTMLButtonElement).disabled).toBe(true);
});

test("a goal on issues still needs a repo chosen", async () => {
  stub([]);
  show();
  await pick("issues");
  fireEvent.click(await screen.findByRole("checkbox", { name: "o/a", checked: true }));
  expect(screen.queryByText("Muxxy picks the repos when you save the goal.")).toBeNull();
  const button = within(screen.getByTestId("step-2")).getByRole("button", { name: "Continue" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(true));
});

// Start after: the goals a new goal waits for.
const OPEN = (id: string, title: string, repos: string[]) => ({ id, title, statement: title, repos, status: "active", priority: 0 });

// Serves the open goals by page: the first page is full (1000), the next holds the rest.
function goalsPages(rest: ReturnType<typeof OPEN>[]) {
  const filler = Array.from({ length: 1000 }, (_, i) => OPEN(`g-f${i}`, `Filler ${i}`, ["o/other"]));
  return (url: string) => {
    if (!url.startsWith("/v1/goals?")) return null;
    const offset = Number(new URL(url, "http://x").searchParams.get("offset"));
    return respond(offset === 0 ? { goals: filler, total: 1000 + rest.length } : { goals: rest, total: 1000 + rest.length });
  };
}

async function toLastPanel() {
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  await screen.findByText("How much Muxxy does without asking");
}

async function choose(name: string) {
  await waitFor(() => expect(screen.queryByPlaceholderText("Reading the open goals")).toBeNull());
  const field = screen.getByRole("combobox", { name: /Start after/ });
  fireEvent.click(field);
  fireEvent.click(await screen.findByRole("option", { name: new RegExp(name), hidden: true }));
}

test("Start after offers open goals, those in the goal's repos first, and reads every page", async () => {
  const asked: string[] = [];
  stub([], asked, goalsPages([OPEN("g-late", "Late goal in o/a", ["o/a"])]));
  show();
  await toLastPanel();

  await waitFor(() => expect(asked.filter((a) => a.startsWith("GET /v1/goals?")).length).toBe(2));
  expect(asked.find((a) => a.startsWith("GET /v1/goals?"))).toContain("limit=1000");
  const field = screen.getByRole("combobox", { name: /Start after/ });
  fireEvent.click(field);
  const options = await screen.findAllByRole("option", { hidden: true });
  // The goal served on the second page is in o/a, so it comes before the 1000 on the first.
  expect(options[0].textContent).toContain("Late goal in o/a");
});

test("Save and start with goals picked sends start_after, and says the goal waits", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], goalsPages([OPEN("g-late", "Late goal in o/a", ["o/a"])]));
  show();
  await toLastPanel();
  await waitFor(() => expect(screen.getByRole("combobox", { name: /Start after/ })).toBeTruthy());
  await choose("Late goal");

  expect((await screen.findByTestId("starts-when")).textContent).toBe("Starts when Late goal in o/a end.");
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ start: true, start_after: ["g-late"] });
});

test("with Start after empty, Save sends start false and no start_after, and Save and start sends none", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], goalsPages([]));
  show();
  await toLastPanel();
  expect(screen.queryByTestId("save-cannot-wait")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ start: false });
  expect(created[0]).not.toHaveProperty("start_after");
});

test("with goals picked, Save is disabled with its note and creates nothing", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], goalsPages([OPEN("g-late", "Late goal in o/a", ["o/a"])]));
  show();
  await toLastPanel();
  await choose("Late goal");

  const note = "Save does not start the goal, so it cannot wait. Press Save and start to wait, or clear Start after.";
  expect((await screen.findByTestId("save-cannot-wait")).textContent).toBe(note);
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(created).toEqual([]);
});

test("when the open goals cannot be read, Start after says why and takes a typed id", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], (url) => (url.startsWith("/v1/goals?") ? respond({ detail: "the planner is down" }, 500) : null));
  show();
  await toLastPanel();
  expect(await screen.findByText(/Muxxy could not read the open goals/)).toBeTruthy();
  const field = screen.getByRole("textbox", { name: /Start after/ });
  fireEvent.change(field, { target: { value: "g-typed" } });
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ start: true, start_after: ["g-typed"] });
});

test("a follow-on goal opens at Describe with the earlier goal's repos and settings, and names it when saved", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], (url) =>
    url === "/v1/goals/g-0/issues"
      ? respond({
          issues: [
            { ref: "github:o/a#1", pr_url: "https://github.com/o/a/pull/7", pr_state: "merged" },
            { ref: "github:o/a#2", pr_url: "https://github.com/o/a/pull/8", pr_state: "open" },
          ],
        })
      : url === "/v1/goals/g-0"
      ? respond({
          id: "g-0", title: "Hourly billing export", statement: "Read the export hourly.", repos: ["o/a"], status: "met",
          tracker: "github", tracker_settings: {}, max_usd: "40", budget_overage_percent: 20, max_parallel: 2, priority: 3, autonomy: "full",
        })
      : null,
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/new?step=3&from=describe&follow=g-0"]}>
        <Routes>
          <Route path="/goals/new" element={<FromMe><NewGoal /></FromMe>} />
          <Route path="/goals/:goalId" element={<p>Goal page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );

  const description = (await screen.findByTestId("description")) as HTMLTextAreaElement;
  await waitFor(() => expect(description.value).toBe("Follow on from Hourly billing export (https://github.com/o/a/pull/7): "));
  fireEvent.change(description, { target: { value: `${description.value}Read it every 30 minutes.` } });
  await next(3);
  fireEvent.click(await screen.findByRole("button", { name: "Save and plan" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({
    statement: "Follow on from Hourly billing export (https://github.com/o/a/pull/7): Read it every 30 minutes.",
    repos: ["o/a"],
    follows: "g-0",
    max_usd: "40",
    budget_overage_percent: 20,
    max_parallel: 2,
    priority: 3,
    autonomy: "full",
  });
});

test("Budget and Adversarial plan review sit in More, and its closed line shows what is not at its default", async () => {
  stub([]);
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  const more = await screen.findByTestId("more-settings");
  expect(screen.queryByTestId("new-goal-plan-review")).toBeNull();
  expect(screen.queryByLabelText("Budget")).toBeNull();
  expect(screen.getByTestId("more-line").textContent).toBe("budget, plan review, priority, parallel tasks, overage, label");
  fireEvent.click(more);
  fireEvent.change(await screen.findByLabelText("Budget"), { target: { value: "25" } });
  fireEvent.click(screen.getByTestId("new-goal-plan-review"));
  expect(await screen.findByLabelText("Allowed overage")).toBeTruthy();
  fireEvent.click(more);
  expect(screen.getByTestId("more-line").textContent).toBe("Budget $25 · plan review on");
});

// To step 4 of a goal described in words, with More open and a budget of $40.
async function toBudget() {
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await next(3);
  fireEvent.click(await screen.findByTestId("more-settings"));
  fireEvent.change(await screen.findByLabelText("Budget"), { target: { value: "40" } });
}

test("Allowed overage starts at Default overage for a new goal, and the goal is sent with it", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], (url) => (url === "/v1/me/defaults" ? respond({ voice: { tone: "casual", detail: "low" }, budgets: {}, planning: {}, max_task_usd: "100.00", default_overage_percent: 25 }) : null));
  await toBudget();
  await waitFor(() => expect((screen.getByLabelText("Allowed overage") as HTMLInputElement).value).toBe("25%"));
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ max_usd: "40", budget_overage_percent: 25 });
});

test("while Default overage for a new goal cannot be read, the field is empty and the goal is sent without one", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created);
  await toBudget();
  const field = (await screen.findByLabelText("Allowed overage")) as HTMLInputElement;
  expect(field.value).toBe("");
  expect(field.placeholder).toBe("The default");
  fireEvent.click(screen.getByRole("button", { name: "Save and plan" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ max_usd: "40" });
  expect("budget_overage_percent" in created[0]).toBe(false);
});

test("a closed, answered step is compact and an open step has the full padding", async () => {
  stub([]);
  show();
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  expect(screen.getByTestId("step-1").style.padding).toBe("var(--mantine-spacing-sm)");
  expect(screen.getByTestId("step-3").style.padding).toBe("var(--mantine-spacing-lg)");
});

test("New goal offers Watch a label, saves with Repositories empty, and sends watch", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created);
  show();
  expect(await screen.findByText("Watch a label")).toBeTruthy();
  await pick("watch");
  // Repositories is optional and starts empty, whatever the one registered repo.
  expect(await screen.findByPlaceholderText("Every repo you can push to")).toBeTruthy();
  await next(2);
  fireEvent.change(await within(await screen.findByTestId("watch-label")).findByPlaceholderText("muxxy:bootstrap"), { target: { value: "bug" } });
  await next(3);
  fireEvent.change(await screen.findByLabelText(/Budget per month/), { target: { value: "50" } });
  fireEvent.click(screen.getByRole("button", { name: "Start watching" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({
    statement: "Fix each open issue labeled bug as it appears.",
    label: "bug",
    repos: [],
    watch: { repos: [] },
    modality: "fix",
    max_usd: "50",
    start: true,
  });
  expect(created[0]).not.toHaveProperty("title");
});

test("Watch a label takes a label that no issue has yet", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created);
  show();
  await pick("watch");
  await next(2);
  const field = within(await screen.findByTestId("watch-label"));
  // The service lists only "bug": a label made later, or one nothing has yet, is typed.
  fireEvent.change(await field.findByPlaceholderText("muxxy:bootstrap"), { target: { value: "security-2027" } });
  expect(await field.findByText("No open issue has this label yet.")).toBeTruthy();
  await next(3);
  fireEvent.change(await screen.findByLabelText(/Budget per month/), { target: { value: "50" } });
  fireEvent.click(screen.getByRole("button", { name: "Start watching" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ label: "security-2027", statement: "Fix each open issue labeled security-2027 as it appears.", watch: { repos: [] } });
});

test("a watching goal refuses to start without a budget", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created);
  show();
  await pick("watch");
  await next(2);
  fireEvent.change(await within(await screen.findByTestId("watch-label")).findByPlaceholderText("muxxy:bootstrap"), { target: { value: "bug" } });
  await next(3);
  const start = (await screen.findByRole("button", { name: "Start watching" })) as HTMLButtonElement;
  expect(start.disabled).toBe(true);
  expect(screen.getByTestId("goal-lacking").textContent).toBe("Set a budget per month in step 4.");
  expect(created).toHaveLength(0);
});

// Up to the last panel of a described goal set to stop after its plan, wait for a goal and run first, then back to
// the first question to watch a label instead.
async function choicesThenWatch() {
  await pick("describe");
  await screen.findByRole("checkbox", { name: "o/a", checked: true });
  await next(2);
  fireEvent.change(screen.getByTestId("description"), { target: { value: "Add CSV export" } });
  await stopAt("Plan");
  await next(3);
  await choose("Late goal");
  fireEvent.click(screen.getByTestId("more-settings"));
  fireEvent.change(await screen.findByLabelText("Priority"), { target: { value: "5" } });
  fireEvent.click(screen.getByRole("button", { name: "Change: What does the goal start from?" }));
  await pick("watch");
}

test("a watching goal sends none of the choices Watch a label hides, and its answer does not name them", async () => {
  const created: Record<string, unknown>[] = [];
  stub(created, [], goalsPages([OPEN("g-late", "Late goal in o/a", ["o/a"])]));
  show();
  await choicesThenWatch();

  expect(screen.getByTestId("answer-4").textContent).not.toContain("Stop after");
  await next(2);
  fireEvent.change(await within(await screen.findByTestId("watch-label")).findByPlaceholderText("muxxy:bootstrap"), { target: { value: "bug" } });
  expect((await stopAfter()).getByTestId("stop-after-fixed")).toBeTruthy();
  await next(3);
  fireEvent.change(await screen.findByLabelText(/Budget per month/), { target: { value: "50" } });
  expect(screen.queryByTestId("starts-when")).toBeNull();
  expect(screen.queryByTestId("more-settings")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Start watching" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created[0]).toMatchObject({ label: "bug", watch: { repos: [] }, start: true });
  for (const hidden of ["stops_after", "start_after", "priority", "max_parallel", "adversarial_review", "budget_overage_percent"]) {
    expect(created[0]).not.toHaveProperty(hidden);
  }
});

test("going back to a start that shows a choice shows it as the person left it", async () => {
  stub([], [], goalsPages([OPEN("g-late", "Late goal in o/a", ["o/a"])]));
  show();
  await choicesThenWatch();

  fireEvent.click(screen.getByRole("button", { name: "Change: What does the goal start from?" }));
  await pick("describe");
  expect(screen.getByTestId("answer-4").textContent).not.toContain("Stop after");
  expect(screen.getByTestId("answer-3").textContent).toContain("Stop after Plan");
  await next(2);
  expect((await stopAfter()).getByRole("slider").getAttribute("aria-valuetext")).toBe("Plan");
});

// The Self-healing system card (planner/self_healing.py). The label is the planner's to name: no file here spells
// System health's own.
const HEALING_LABEL = "mh:health-label";
const HEALING = { label: HEALING_LABEL, title: "Self-healing system", tracker: "github", project: "", repo: "o/a", goal: null };
const SYSADMIN = { identity: "root@example.com", roles: ["operator", "admin", "sysadmin"] };

// The fake API for a person, a sysadmin when me says so, and the read the card and the Fixing row share.
function healingStub(created: Record<string, unknown>[], me: unknown, healing: unknown = HEALING, asked: string[] = []) {
  stub(created, asked, (url) => {
    if (url === "/v1/me") return respond(me);
    if (url === "/v1/sysadmin/self-healing") return respond(healing);
    return null;
  });
}

function showAt(entry: string) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/goals/new" element={<FromMe><NewGoal /></FromMe>} />
          <Route path="/goals/:goalId" element={<p>Goal page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("only a sysadmin sees the Self-healing system card, and only the sysadmin's address picks it", async () => {
  const asked: string[] = [];
  healingStub([], { identity: "ana@example.com", roles: ["operator"] }, HEALING, asked);
  showAt("/goals/new?from=self_healing&step=4");
  expect(await screen.findByTestId("source-watch")).toBeTruthy();
  expect(screen.queryByTestId("source-self_healing")).toBeNull();
  // The address names a start this person does not have: the page asks the first question.
  expect(screen.getByTestId("step-1").getAttribute("data-open")).toBe("true");
  expect(screen.queryByText("How should it run?")).toBeNull();
  // The card's read is a sysadmin's: anyone else's New goal never asks for it.
  await waitFor(() => expect(asked).toContain("GET /v1/me"));
  expect(asked.filter((call) => call.includes("/v1/sysadmin/"))).toEqual([]);
  cleanup();

  healingStub([], SYSADMIN);
  showAt("/goals/new");
  const card = await screen.findByTestId("source-self_healing");
  expect(within(card).getByText("Self-healing system")).toBeTruthy();
  expect(within(card).getByText("Sysadmin")).toBeTruthy();
});

test("after the Self-healing system card, New goal asks only for the budget per month and the level, and sends the preset", async () => {
  const created: Record<string, unknown>[] = [];
  healingStub(created, SYSADMIN);
  showAt("/goals/new");
  fireEvent.click(await screen.findByTestId("source-self_healing"));

  // Steps 2 and 3 are the card's: How should it run? is step 2, with one line on what the card set.
  const runs = await screen.findByTestId("step-2");
  expect(within(runs).getByText("How should it run?")).toBeTruthy();
  expect(screen.queryByTestId("step-3")).toBeNull();
  expect(screen.queryByText("Which repositories and issue tracker?")).toBeNull();
  const sets = within(runs).getByTestId("self-healing-sets").textContent ?? "";
  for (const said of ["Self-healing system", HEALING_LABEL, "GitHub Issues", "o/a", "Only sysadmins see it"]) expect(sets).toContain(said);
  expect(within(runs).getByText("How much Muxxy does without asking")).toBeTruthy();
  expect(screen.queryByTestId("more-settings")).toBeNull();
  expect(screen.queryByTestId("description")).toBeNull();
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Change the goal's title" })).toBeNull();
  expect(screen.getByTestId("goal-lacking").textContent).toBe("Set a budget per month in step 2.");

  fireEvent.change(within(runs).getByLabelText(/Budget per month/), { target: { value: "50" } });
  fireEvent.click(screen.getByRole("button", { name: "Start watching" }));

  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(created).toEqual([{ watch: { preset: "self_healing" }, max_usd: "50", autonomy: "standard" }]);
});

test("New goal opens with the Self-healing system card picked from the System health tab's link", async () => {
  healingStub([], SYSADMIN);
  showAt("/goals/new?from=self_healing&step=4");

  expect(await screen.findByTestId("self-healing-sets")).toBeTruthy();
  expect(screen.getByTestId("answer-1").textContent).toBe("Self-healing system");
  expect(screen.getByTestId("step-2").getAttribute("data-open")).toBe("true");
});

test("with an open goal watching the label, the card links to it and starts no other", async () => {
  const created: Record<string, unknown>[] = [];
  const goal = { id: "g-heal", title: "Self-healing system", status: "active", autonomy: "full", in_progress: 1, spent_usd: "2.00", max_usd: "50.00" };
  healingStub(created, SYSADMIN, { ...HEALING, goal });
  showAt("/goals/new?from=self_healing&step=4");

  await screen.findByTestId("self-healing-running");
  const card = screen.getByTestId("source-self_healing");
  const link = within(card).getByRole("link", { name: "Self-healing system" });
  expect(link.getAttribute("href")).toBe("/goals/g-heal");
  // The card is no button, and the page asks nothing more of it.
  expect(card.tagName).not.toBe("BUTTON");
  expect(screen.queryByText("How should it run?")).toBeNull();
  expect(screen.queryByRole("button", { name: "Start watching" })).toBeNull();
  expect(created).toHaveLength(0);
});
