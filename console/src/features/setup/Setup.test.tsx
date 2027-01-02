import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf } from "../../access";
import { theme } from "../../theme";
import { GettingStarted } from "../overview/GettingStarted";
import { SetupPage, STARTS } from "./Setup";
import { forgetLater } from "./state";

beforeEach(forgetLater);
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

type Have = { github?: boolean | null; keys?: string[]; needed?: string[]; deployment?: boolean; repos?: string[]; account?: string | null; jira?: boolean; pickup?: "no_status" | "unset" | "chosen"; goals?: number; fails?: string };

// A fake API over one user. sent: each change asked for, by method and address.
function serve(have: Have) {
  const sent: { what: string; body: unknown }[] = [];
  const keys = new Set(have.keys ?? []);
  let settings = {
    planner: { repos: have.repos ?? [], modality: "fix", max_usd: "25", autonomy: "standard", auto_merge: false, tracker_settings: have.account ? { jira: { project: "ABC", assignee: have.account } } : {} },
    overrides: {}, appearance: "dark", notifications: true,
  };
  const shownKeys = () => ({
    enabled: true,
    deployment_keys: !!have.deployment,
    keys: [["anthropic", "Anthropic"], ["openai", "OpenAI"], ["google", "Google"]].map(([provider, name]) => ({
      provider, name, set: keys.has(provider), needed: (have.needed ?? ["anthropic", "openai"]).includes(provider), hint: "WXYZ", set_at: null,
    })),
  });
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const answer = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
    if (method !== "GET") sent.push({ what: `${method} ${url}`, body: init?.body ? JSON.parse(String(init.body)) : null });
    if (have.fails && url.startsWith(have.fails)) return answer({ detail: "the planner refused" }, 400);
    if (url === "/v1/github/connection") return answer({ enabled: have.github !== null, connected: !!have.github, state: have.github ? "connected" : "none", login: have.github ? "pat-dev" : null, owners: [], why_off: null });
    if (url.startsWith("/v1/me/keys/") && method === "PUT") {
      keys.add(url.split("/").pop()!);
      return answer(shownKeys());
    }
    if (url === "/v1/me/keys") return answer(shownKeys());
    if (url === "/v1/me/settings") {
      if (method === "PUT") settings = JSON.parse(String(init!.body));
      return answer(settings);
    }
    if (url === "/v1/trackers") {
      const jira = { scheme: "jira", title: "Jira", configured: true, signed_in: true, built_in: false, settings: [], goal_settings: [{ name: "project", label: "Project", kind: "choice", required: true, help: "" }], goal_defaults: { project: "ABC" } };
      return answer({ default: "jira", trackers: have.jira === false ? [] : [jira] });
    }
    if (url.startsWith("/v1/trackers/jira/pickup")) {
      const state = have.pickup ?? "no_status";
      return answer({ state, status: state === "chosen" ? "Ready for Development" : "", said: state === "unset" ? "The Jira project ABC has no pick-up status, so Muxxy picks up none of its issues and files none there. A sysadmin chooses one under Configuration, Issue trackers, Jira, in the project ABC" : "" });
    }
    if (url.includes("/choices/project")) return answer({ choices: [{ value: "ABC", label: "Apps (ABC)" }] });
    if (url.includes("/choices/assignee")) return answer({ choices: [{ value: "acc-pat", label: "Pat Lee (pat@example.com)" }], mine: "", suggested: "acc-pat" });
    if (url.startsWith("/v1/repos")) return answer({ repos: [{ name: "o/web" }, { name: "o/api" }] });
    if (url.startsWith("/v1/goals")) return answer({ goals: [], total: have.goals ?? 0 });
    return answer({ tasks: [], total: 0 });
  });
  return { sent, settings: () => settings };
}

function Where() {
  const at = useLocation();
  return <p data-testid="where">{at.pathname + at.search}</p>;
}

function open(address: string, admin = false) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[address]}>
        <AccessProvider value={accessOf({ roles: admin ? ["admin"] : [] })}>
          <Where />
          <Routes>
            <Route path="/setup" element={<SetupPage />} />
            <Route path="/" element={<GettingStarted />} />
            <Route path="*" element={null} />
          </Routes>
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
}
const where = () => screen.getByTestId("where").textContent;
const done = (step: string) => screen.getByTestId(`setup-step-${step}`).getAttribute("data-done");
const FINISHED: Have = { github: true, keys: ["anthropic", "openai"], repos: ["o/web"], account: "acc-pat", goals: 1 };

test("a new user's Overview opens setup at its first step, and Finish later leaves one reminder there", async () => {
  serve({});
  open("/");
  expect(await screen.findByTestId("setup-panel-github")).toBeTruthy();
  expect(where()).toBe("/setup");
  expect(screen.getByRole("button", { name: "Connect GitHub" })).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Finish later" }));
  expect((await screen.findByTestId("finish-setup")).textContent).toContain("0 of 4 done. Next: connect GitHub.");
  expect(where()).toBe("/");
  fireEvent.click(screen.getByRole("link", { name: "Continue setup" }));
  expect(await screen.findByTestId("setup-panel-github")).toBeTruthy();
});

test("setup opens at the first step not done, and Back and Continue go between the steps", async () => {
  serve({ github: true, keys: ["anthropic", "openai"] });
  open("/setup");
  expect(await screen.findByTestId("setup-panel-workspace")).toBeTruthy();
  expect([done("github"), done("key"), done("workspace"), done("goal")]).toEqual(["true", "true", "false", "false"]);
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  expect(await screen.findByTestId("setup-panel-key")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
  expect(await screen.findByTestId("setup-panel-goal")).toBeTruthy();
});

test("the key step names every key the models need, and is done only once all of them are saved", async () => {
  const { sent } = serve({ github: true, keys: ["anthropic"] });
  open("/setup");
  expect(await screen.findByText("Add a key for Anthropic and OpenAI. Your keys pay for your work, and Muxxy's models need one from each.")).toBeTruthy();
  expect(done("key")).toBe("false");
  expect(within(await screen.findByTestId("model-key-google")).getByText("Optional")).toBeTruthy();

  const openai = within(screen.getByTestId("model-key-openai"));
  fireEvent.change(openai.getByLabelText("OpenAI API key"), { target: { value: "a-key-for-a-test" } });
  fireEvent.click(openai.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(done("key")).toBe("true"));
  expect(screen.getByTestId("setup-panel-key")).toBeTruthy();
  expect(sent.map((s) => s.what)).toEqual(["PUT /v1/me/keys/openai"]);
});

test("the deployment's keys, or no GitHub sign-in, leave nothing to do for that step", async () => {
  serve({ github: null, deployment: true });
  open("/setup");
  expect(await screen.findByTestId("setup-panel-workspace")).toBeTruthy();
  expect(screen.queryByTestId("setup-step-github")).toBeNull();
  expect(done("key")).toBe("true");
});

test("the workspace step saves the repositories and the suggested account, and nothing else changes", async () => {
  const { settings } = serve({ github: true, keys: ["anthropic", "openai"] });
  open("/setup");
  fireEvent.click(await screen.findByRole("checkbox", { name: "o/web" }));
  await waitFor(() => expect(settings().planner.repos).toEqual(["o/web"]));
  expect(done("workspace")).toBe("false");
  fireEvent.click(await screen.findByRole("button", { name: "Use this account" }));
  await waitFor(() => expect(done("workspace")).toBe("true"));
  expect(settings().planner).toMatchObject({ repos: ["o/web"], max_usd: "25", autonomy: "standard", tracker_settings: { jira: { assignee: "acc-pat" } } });
});

test.each(STARTS.map((s) => [s.title, s.key, s.to]))("%s is a way to start the first goal, and opens New goal with it chosen", async (_, key, to) => {
  serve({ ...FINISHED, goals: 0 });
  open("/setup");
  fireEvent.click(await screen.findByTestId(`start-${key}`));
  expect(where()).toBe(to);
});

test("?step=1 opens the first step for an account that is already set up, and looking changes nothing", async () => {
  const { sent } = serve(FINISHED);
  open("/setup?step=1");
  expect(await screen.findByText("Connected as pat-dev")).toBeTruthy();
  for (const step of ["key", "workspace", "goal"]) {
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByTestId(`setup-panel-${step}`);
  }
  fireEvent.click(screen.getByRole("button", { name: "Finish later" }));
  expect(sent).toEqual([]);
});

test("the Overview asks nothing of a user whose setup is done, or of a sysadmin", async () => {
  serve(FINISHED);
  const user = open("/");
  await new Promise((r) => setTimeout(r, 80));
  expect(where()).toBe("/");
  expect(screen.queryByTestId("finish-setup")).toBeNull();
  user.unmount();
  serve({});
  open("/", true);
  expect(await screen.findByTestId("getting-started")).toBeTruthy();
  expect(where()).toBe("/");
});

test("a setup that cannot be read says so, and never shows as done", async () => {
  serve({ ...FINISHED, fails: "/v1/me/keys" });
  open("/setup");
  expect((await screen.findByTestId("read-failed")).textContent).toContain("Could not read your setup");
  expect(screen.queryByTestId("setup")).toBeNull();
});

test("a failed setup read says a fixed sentence, and what the error said is one click away under Details", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("socket hang up 10.0.0.7")));
  open("/setup");
  const failed = await screen.findByTestId("read-failed");
  const said = within(failed).getByText(/Could not read your setup/).textContent ?? "";
  expect(said).toContain("Muxxy could not be reached");
  expect(said).not.toContain("socket hang up");
  expect(within(failed).getByTestId("said-details").textContent).toContain("socket hang up 10.0.0.7");
});

// Holds each save of the settings until the test answers it, so the test sees the control while the save is out.
function holdSaves(): ((status: number, body: unknown) => void)[] {
  const answers: ((status: number, body: unknown) => void)[] = [];
  const served = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      return new Promise<Response>((resolve) => answers.push((status, body) => resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }))));
    }
    return served(url, init);
  });
  return answers;
}

test("the repositories are busy from the pick, show what is saved, and a refusal shows under them", async () => {
  serve({ github: true, keys: ["anthropic", "openai"] });
  const answers = holdSaves();
  open("/setup");
  const web = (await screen.findByRole("checkbox", { name: "o/web" })) as HTMLInputElement;
  fireEvent.click(web);
  // The field shows the saved repositories, and says the pick is being saved until the answer shows.
  expect(web.disabled).toBe(true);
  expect(web.checked).toBe(false);
  expect(screen.getByTestId("repos-saving").textContent).toBe("Saving your repositories.");
  await waitFor(() => expect(answers).toHaveLength(1));
  answers[0](400, { detail: "o/web is not a repository you can push to." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("o/web is not a repository you can push to.");
  expect(failed.parentElement?.contains(web)).toBe(true);
  expect(web.disabled).toBe(false);
  expect(web.checked).toBe(false);
  expect(screen.queryByTestId("repos-saving")).toBeNull();

  // A pick that is saved shows at once from the save's answer.
  fireEvent.click(web);
  await waitFor(() => expect(answers).toHaveLength(2));
  answers[1](200, { planner: { repos: ["o/web"], modality: "fix", max_usd: "25", autonomy: "standard", auto_merge: false, tracker_settings: {} }, overrides: {}, appearance: "dark", notifications: true });
  await waitFor(() => expect(web.checked).toBe(true));
  expect(web.disabled).toBe(false);
});

test("Use this account in setup is busy from the press, and a refusal shows under it", async () => {
  serve({ github: true, keys: ["anthropic", "openai"], repos: ["o/web"] });
  const answers = holdSaves();
  open("/setup");
  const button = await screen.findByRole("button", { name: "Use this account" });
  fireEvent.click(button);
  expect(button.getAttribute("aria-busy")).toBe("true");
  await waitFor(() => expect(answers).toHaveLength(1));
  answers[0](400, { detail: "That account can't be assigned issues in ABC." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("That account can't be assigned issues in ABC.");
  expect(button.parentElement?.contains(failed)).toBe(true);
  expect(done("workspace")).toBe("false");
});

const LABEL = "Muxxy works on the open issues with that label.";

test("a tracker with no statuses leaves the label card and the workspace step as they were", async () => {
  serve({ ...FINISHED, goals: 0, pickup: "no_status" });
  open("/setup?step=workspace");
  await screen.findByTestId("setup-panel-workspace");
  await screen.findByText("Apps (ABC)");
  expect(screen.queryByTestId("no-pickup-status")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect((await screen.findByTestId("start-label")).textContent).toContain(`A label${LABEL}`);
  expect(screen.getByTestId("start-label").textContent).not.toContain("pick-up");
});

test("a project with a pick-up status says on the label card that the issue must be in it", async () => {
  serve({ ...FINISHED, goals: 0, pickup: "chosen" });
  open("/setup?step=goal");
  await waitFor(() => expect(screen.getByTestId("start-label").textContent).toContain("pick-up status, Ready for Development."));
  expect(screen.getByTestId("start-label").textContent).toContain(LABEL);
});

test("a project with no pick-up status shows the tracker's refusal in the workspace step and says a sysadmin chooses it", async () => {
  serve({ ...FINISHED, goals: 0, pickup: "unset" });
  open("/setup?step=workspace");
  const warning = await screen.findByTestId("no-pickup-status");
  expect(warning.textContent).toContain("so Muxxy picks up none of its issues and files none there. A sysadmin chooses one under Configuration");
  expect(warning.textContent).toContain("Ask a sysadmin to choose one.");
  expect(within(warning).queryByRole("link")).toBeNull();
  cleanup();

  // A sysadmin chooses it, so the warning leads there and asks nobody.
  serve({ ...FINISHED, goals: 0, pickup: "unset" });
  open("/setup?step=workspace", true);
  const mine = await screen.findByTestId("no-pickup-status");
  expect(mine.textContent).not.toContain("Ask a sysadmin");
  expect(within(mine).getByRole("link", { name: "Open Issue trackers" }).getAttribute("href")).toBe("/config?kind=trackers");
});
