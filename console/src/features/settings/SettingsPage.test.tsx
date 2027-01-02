import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { AccessProvider, accessOf } from "../../access";
import { SettingsPage } from "./SettingsPage";

afterEach(() => vi.unstubAllGlobals());

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

const SAVED = {
  planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: false },
  appearance: "system",
  notifications: false,
};

test("each field saves when it is committed and says Saved, with no Save settings button", async () => {
  const put: any[] = [];
  let stored: any = SAVED;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      put.push(JSON.parse(String(init.body)));
      stored = put.at(-1);
      return respond(put.at(-1));
    }
    if (url === "/v1/me/settings") return respond(stored);
    if (url === "/v1/repos") return respond({ repos: [{ name: "o/a" }, { name: "o/b" }] });
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <SettingsPage />
      </MemoryRouter>
    </MantineProvider>,
  );

  fireEvent.click(await screen.findByRole("checkbox", { name: "o/b" }));
  await waitFor(() => expect(put).toHaveLength(1));
  expect(put[0]).toMatchObject({ planner: { repos: ["o/b"], auto_merge: false } });
  expect(await screen.findByText("Saved")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Save settings" })).toBeNull();

  // How much a new goal does without asking: the same three levels as New goal and the goal's page.
  fireEvent.click(screen.getByRole("radio", { name: "Assertive" }));
  await waitFor(() => expect(put).toHaveLength(2));
  expect(put[1]).toMatchObject({ planner: { repos: ["o/b"], auto_merge: true, autonomy: "full" } });

  fireEvent.click(screen.getByRole("button", { name: "Edit Appearance" }));
  fireEvent.click(await screen.findByRole("option", { name: "Dark", hidden: true }));
  await waitFor(() => expect(put).toHaveLength(3));
  expect(put[2]).toMatchObject({ appearance: "dark", planner: { repos: ["o/b"], auto_merge: true } });

  fireEvent.click(screen.getByRole("button", { name: "Edit Budget" }));
  fireEvent.change(screen.getByLabelText("Budget"), { target: { value: "25" } });
  fireEvent.keyDown(screen.getByLabelText("Budget"), { key: "Enter" });
  await waitFor(() => expect(put).toHaveLength(4));
  expect(put[3].planner.max_usd).toBe("25");
  // Trackers are the deployment's, set up under Configuration: a person's own settings do not repeat them.
  expect(screen.queryByText("Connected trackers")).toBeNull();
});

test("two fields committed before the first save returns both persist", async () => {
  const put: any[] = [];
  const held: (() => void)[] = [];
  let stored: any = SAVED;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      const body = JSON.parse(String(init.body));
      put.push(body);
      stored = body;
      return new Promise<Response>((resolve) =>
        held.push(() => resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }))),
      );
    }
    if (url === "/v1/me/settings") return respond(stored);
    if (url === "/v1/repos") return respond({ repos: [] });
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <SettingsPage />
      </MemoryRouter>
    </MantineProvider>,
  );

  fireEvent.click(await screen.findByRole("radio", { name: "Assertive" }));
  fireEvent.click(screen.getByRole("switch", { name: "Browser notifications when something needs me" }));
  await waitFor(() => expect(put).toHaveLength(1));
  // The second waits for the first to be stored, then builds on it.
  expect(put[0]).toMatchObject({ planner: { auto_merge: true }, notifications: false });
  held[0]();
  await waitFor(() => expect(put).toHaveLength(2));
  expect(put[1]).toMatchObject({ planner: { auto_merge: true }, notifications: true });
  held[1]();
  const notify = () => screen.getByRole("switch", { name: "Browser notifications when something needs me" }) as HTMLInputElement;
  await waitFor(() => expect(notify().disabled).toBe(false));
  expect(notify().checked).toBe(true);
  expect((screen.getByRole("radio", { name: "Assertive" }) as HTMLInputElement).checked).toBe(true);
});

test("a user sets their own planner tone and a task's spend limit, and the sysadmin's default shows where they have none", async () => {
  const put: any[] = [];
  let stored: any = { ...SAVED, overrides: { voice: { tone: null, detail: null }, budgets: { small: null, medium: null, large: null }, planning: { max_usd: null, max_unasked_usd: null } } };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      put.push(JSON.parse(String(init.body)));
      stored = put.at(-1);
      return respond(put.at(-1));
    }
    if (url === "/v1/me/settings") return respond(stored);
    if (url === "/v1/repos") return respond({ repos: [] });
    if (url === "/v1/me/defaults") return respond({ voice: { tone: "casual", detail: "low" }, budgets: { small: "3.00", medium: "8.00", large: "20.00" }, planning: { max_usd: "4.00", max_unasked_usd: "12.00" }, max_task_usd: "100.00" });
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <SettingsPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  const section = await screen.findByTestId("my-overrides");
  await waitFor(() => expect(section.textContent).toContain("$3.00, set by a sysadmin"));
  expect(section.textContent).toContain("Casual, the default");
  // The section holds the planner's voice and the spend limits: models have their own, and the two planning numbers
  // only a sysadmin sets are on Advanced.
  expect(section.textContent).toContain("Planner and spend limits");
  expect(section.textContent).not.toContain("Models for your work");
  expect(section.textContent).not.toContain("Most tasks from one issue");
  expect(section.textContent).not.toContain("Most new tasks in one plan");

  fireEvent.click(screen.getByRole("button", { name: "Edit Muxxy's tone" }));
  fireEvent.click(await screen.findByRole("option", { name: "Formal", hidden: true }));
  await waitFor(() => expect(put).toHaveLength(1));
  expect(put[0].overrides.voice).toEqual({ tone: "formal", detail: null });

  fireEvent.click(screen.getByRole("button", { name: "Edit Spend limit of a small task" }));
  fireEvent.change(screen.getByLabelText("Spend limit of a small task"), { target: { value: "1.5" } });
  fireEvent.keyDown(screen.getByLabelText("Spend limit of a small task"), { key: "Enter" });
  await waitFor(() => expect(put).toHaveLength(2));
  expect(put[1].overrides.budgets.small).toBe("1.5");
  expect(put[1].overrides.voice.tone).toBe("formal");
});

test("a Settings page left open does not put back a choice made elsewhere since it loaded", async () => {
  // On 2026-11-29 a user's YOLO went back to Standard: a page saved its old copy of every setting.
  const put: any[] = [];
  let stored: any = { ...SAVED, planner: { ...SAVED.planner, autonomy: "standard", auto_merge: false } };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      put.push(JSON.parse(String(init.body)));
      stored = put.at(-1);
      return respond(stored);
    }
    if (url === "/v1/me/settings") return respond(stored);
    if (url === "/v1/repos") return respond({ repos: [] });
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <SettingsPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  const notify = await screen.findByRole("switch", { name: "Browser notifications when something needs me" });
  // Chosen on New goal, in another tab, after this page loaded.
  stored = { ...stored, planner: { ...stored.planner, autonomy: "yolo", auto_merge: true } };

  fireEvent.click(notify);

  await waitFor(() => expect(put).toHaveLength(1));
  expect(put[0].planner.autonomy).toBe("yolo");
  expect(put[0].notifications).toBe(!SAVED.notifications);
});

test("every setting name on Settings has an i tip with text", async () => {
  const jira = { scheme: "jira", title: "Jira", description: "", settings: [], goal_settings: [{ name: "project", label: "Jira project", kind: "choice", required: true, help: "" }], credentials: [], missing_credentials: [], signed_in: true, writes_progress: false, issue_url_prefix: null, configured: true, goal_defaults: {} };
  const defaults = { voice: {}, budgets: {}, planning: {}, repos: {} };
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me/settings") return respond({ ...SAVED, overrides: { voice: { tone: null, detail: null }, budgets: { small: null, medium: null, large: null }, planning: { max_usd: null, max_unasked_usd: null }, models: {}, repos: {} } });
    if (url === "/v1/repos") return respond({ repos: [{ name: "o/a" }] });
    if (url === "/v1/trackers") return respond({ default: "jira", trackers: [jira] });
    if (url === "/v1/me/defaults") return respond(defaults);
    if (url.startsWith("/v1/trackers/")) return respond({ choices: [] });
    return respond({});
  });
  const { container } = render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <SettingsPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByText("Appearance and notifications");
  await screen.findByText("Jira project");
  await screen.findByText("Deploy job");
  const heads = Array.from(container.querySelectorAll("th"));
  expect(heads.length).toBeGreaterThan(10);
  for (const head of heads) {
    const name = (head.textContent ?? "").trim();
    const tip = head.querySelector("button");
    expect(tip, name).toBeTruthy();
    fireEvent.mouseEnter(tip as Element);
    const text = await screen.findByRole("tooltip");
    expect((text.textContent ?? "").trim().length, name).toBeGreaterThan(0);
    fireEvent.mouseLeave(tip as Element);
  }
});

function page() {
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <SettingsPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the autonomy picker is busy from the press, and a refusal shows under it", async () => {
  // The save waits for its answer, so the test sees the picker while the save is out.
  const answers: ((status: number, body: unknown) => void)[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      return new Promise<Response>((resolve) => answers.push((status, body) => resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }))));
    }
    if (url === "/v1/me/settings") return respond(SAVED);
    if (url === "/v1/repos") return respond({ repos: [] });
    return respond({});
  });
  page();
  const assertive = (await screen.findByRole("radio", { name: "Assertive" })) as HTMLInputElement;
  fireEvent.click(assertive);
  expect(assertive.disabled).toBe(true);
  await waitFor(() => expect(answers).toHaveLength(1));
  answers[0](409, { detail: "Assertive is not offered here." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("Assertive is not offered here.");
  expect(screen.getByTestId("autonomy").parentElement?.contains(failed)).toBe(true);
  expect(assertive.disabled).toBe(false);
});

test("a field saves nothing when the settings cannot be read first, and says why beside it", async () => {
  // A save is built on the settings as they are now: with none to build on, it sends nothing.
  let reads = 0;
  const put: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      put.push(init.body);
      return respond(SAVED);
    }
    if (url === "/v1/me/settings") {
      reads += 1;
      return reads === 1 ? respond(SAVED) : Promise.resolve(new Response(JSON.stringify({ detail: "down" }), { status: 503, headers: { "Content-Type": "application/json" } }));
    }
    if (url === "/v1/repos") return respond({ repos: [] });
    return respond({});
  });
  page();
  const notify = (await screen.findByRole("switch", { name: "Browser notifications when something needs me" })) as HTMLInputElement;
  fireEvent.click(notify);
  expect(notify.disabled).toBe(true);
  expect(await screen.findByText("Muxxy could not read your settings, so it saved nothing. Try again.")).toBeTruthy();
  expect(put).toHaveLength(0);
  expect(notify.checked).toBe(SAVED.notifications);
});

// Each row that shows the sysadmin's value says so, and a sysadmin's row links to its field on Advanced.
async function sysadminsRows(admin: boolean) {
  const overrides = { voice: { tone: null, detail: null }, budgets: { small: null, medium: null, large: null }, planning: { max_usd: null, max_unasked_usd: null } };
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me/settings") return respond({ ...SAVED, overrides });
    if (url === "/v1/repos") return respond({ repos: [] });
    if (url === "/v1/me/defaults") return respond({ voice: { tone: "casual", detail: "low" }, budgets: { small: "3.00", medium: "8.00", large: "20.00" }, planning: { max_usd: "4.00" }, max_task_usd: "100.00" });
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={accessOf({ roles: admin ? ["admin"] : [] })}>
        <MemoryRouter>
          <SettingsPage />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
  const section = await screen.findByTestId("my-overrides");
  await waitFor(() => expect(section.textContent).toContain("$3.00, set by a sysadmin"));
  expect(section.textContent).toContain("$20.00, set by a sysadmin");
  expect(section.textContent).toContain("$4.00, the default");
  return Array.from(section.querySelectorAll("[data-testid=setting-link]")).map((a) => a.getAttribute("href"));
}

test("a row with the sysadmin's value says so, and a sysadmin's row links to the field on Advanced", async () => {
  const links = await sysadminsRows(true);
  expect(links.filter((href) => href === "/config?kind=advanced&field=max_usd_by_size")).toHaveLength(3);
});

test("anyone else reads that a sysadmin sets it, with no link", async () => {
  expect(await sysadminsRows(false)).toEqual([]);
});

// What GET /v1/me/defaults says of coding models: each kind of task with Muxxy's choice for it, its models in the order
// tried and the ones listed for easier tasks alone, and every model the person may pick, in the sysadmin's order.
const CODING = {
  tiers: [
    { name: "easy", description: "Config, copy, a one-file edit", choice: "openai-responses:luna", models: ["openai-responses:luna"], weaker: {} },
    { name: "standard", description: "A feature or fix in one place", choice: "claude:opus", models: ["claude:opus", "claude:sonnet", "openai-responses:unlisted"], weaker: { "openai-responses:luna": ["easy"] } },
    { name: "complex", description: "Work that spans services", choice: "claude:opus", models: ["claude:opus"], weaker: { "openai-responses:luna": ["easy"], "claude:sonnet": ["standard"], "openai-responses:unlisted": ["standard"] } },
  ],
  models: ["claude:opus", "claude:sonnet", "openai-responses:luna", "openai-responses:unlisted"],
};
const listed = (name: string, input: string, output: string) => ({ name, kinds: ["completions"], input_per_1m: input, output_per_1m: output, sunset_date: null });
// The gateway's catalog prices three of the four models.
const CATALOG = { models: [listed("claude:opus", "4", "20"), listed("claude:sonnet", "2", "10"), listed("openai-responses:luna", "0.20", "1.20")] };

// Settings for a person with these saved picks, against a service that answers with these coding choices and these rows
// for planning and reviews. more: what else the person's overrides hold.
function codingModels(models: Record<string, string[]> | undefined, coding: unknown = CODING, jobs?: unknown, more: object = {}) {
  const put: any[] = [];
  let stored: any = { ...SAVED, overrides: { voice: { tone: null, detail: null }, budgets: { small: null, medium: null, large: null }, planning: { max_usd: null, max_unasked_usd: null }, ...(models ? { models } : {}), ...more, repos: {} } };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      put.push(JSON.parse(String(init.body)));
      stored = put.at(-1);
      return respond(stored);
    }
    if (url === "/v1/me/settings") return respond(stored);
    if (url === "/v1/repos") return respond({ repos: [] });
    if (url === "/v1/me/defaults") return respond({ voice: {}, budgets: {}, planning: {}, ...(coding ? { coding } : {}), ...(jobs ? { job_models: jobs } : {}) });
    if (url === "/v1/config/catalog") return respond(CATALOG);
    return respond({});
  });
  page();
  return put;
}

const menu = (name: string) => screen.findByRole("button", { name });
// A kind of task's list of options, once its menu is open. Each menu keeps its list in the page while it is closed,
// and a closed list has no name to be found by.
const list = async (tasks: string) => within(await screen.findByRole("listbox", { name: tasks }));
const option = async (tasks: string, name: RegExp) => (await list(tasks)).getByRole("option", { name });

test("Models for your work is first on Settings, with a menu on Muxxy's choice for each kind of task", async () => {
  codingModels(undefined);

  const easy = await menu("Easy tasks: Muxxy's choice");
  await waitFor(() => expect(easy.textContent).toBe("Muxxy's choiceluna, $0.20 in, $1.20 out"));
  expect((await menu("Standard tasks: Muxxy's choice")).textContent).toBe("Muxxy's choiceopus, $4.00 in, $20.00 out");
  expect((await menu("Complex tasks: Muxxy's choice")).textContent).toBe("Muxxy's choiceopus, $4.00 in, $20.00 out");

  const section = screen.getByTestId("coding-models");
  expect(document.body.querySelector("h2")?.textContent).toBe("Models for your work");
  expect(section.textContent).toContain("Muxxy's choice is selected by default. You can change it based on what the sysadmin has made available.");
  expect(section.textContent).toContain("Easy tasksConfig, copy, a one-file edit");
  expect(section.textContent).toContain("Prices are per 1 million tokens.");
  // A person never reads the harness profile a model runs on, nor the engine that calls it.
  expect(section.textContent).not.toMatch(/harness|openai-responses|claude:/);
});

// What is under a kind of task's menu: the line that names the models tried next, and a warning.
const NEXT = /If it's unavailable, Muxxy tries [^.]+\./g;

test("under each menu Settings names the models tried next, and the order follows a pick", async () => {
  codingModels(undefined);

  const standard = await menu("Standard tasks: Muxxy's choice");
  const section = screen.getByTestId("coding-models");
  // Easy and complex tasks have one model each, so nothing is tried after it.
  expect(section.textContent?.match(NEXT)).toEqual(["If it's unavailable, Muxxy tries sonnet, then unlisted."]);

  fireEvent.click(standard);
  fireEvent.click(await option("Standard tasks", /^sonnet/));
  await menu("Standard tasks: sonnet");
  await waitFor(() => expect(section.textContent?.match(NEXT)).toEqual(["If it's unavailable, Muxxy tries opus, then unlisted."]));
  // The sysadmin lists it for standard tasks too, so it brings no warning.
  expect(section.textContent).not.toContain("The sysadmin chose");
});

test("a pick the sysadmin lists only for easier tasks is saved with a warning, and Muxxy's choice ends it", async () => {
  const put = codingModels({ easy: ["openai-responses:luna"], standard: ["claude:sonnet"] });

  fireEvent.click(await menu("Complex tasks: Muxxy's choice"));
  const section = screen.getByTestId("coding-models");
  expect(section.textContent).not.toContain("The sysadmin chose");
  fireEvent.click(await option("Complex tasks", /^sonnet/));

  const warning = "The sysadmin chose sonnet only for standard tasks. It may do worse on complex ones.";
  await waitFor(() => expect(section.textContent).toContain(warning));
  expect(put.at(-1).overrides.models.complex).toEqual(["claude:sonnet"]);
  expect(section.textContent?.match(/The sysadmin chose/g)).toHaveLength(1);

  fireEvent.click(await menu("Complex tasks: sonnet"));
  fireEvent.click(await option("Complex tasks", /^Muxxy's choice/));
  await waitFor(() => expect(section.textContent).not.toContain("The sysadmin chose"));
});

test("the order and the warning follow a pick while it is still being saved", async () => {
  codingModels(undefined);
  const complex = await menu("Complex tasks: Muxxy's choice");
  const answers = globalThis.fetch;
  // The save never lands.
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => (init?.method === "PUT" ? new Promise(() => undefined) : answers(url, init)));

  fireEvent.click(complex);
  fireEvent.click(await option("Complex tasks", /^sonnet/));

  await menu("Complex tasks: sonnet");
  const section = screen.getByTestId("coding-models");
  expect(section.textContent).toContain("If it's unavailable, Muxxy tries opus.");
  expect(section.textContent).toContain("The sysadmin chose sonnet only for standard tasks.");
});

test("a service from before the order shows the menus with no line and no warning under them", async () => {
  codingModels({ complex: ["claude:sonnet"] }, { ...CODING, tiers: CODING.tiers.map(({ name, description, choice }) => ({ name, description, choice })) });

  await menu("Complex tasks: sonnet");
  const section = screen.getByTestId("coding-models");
  expect(section.textContent).not.toMatch(/If it's unavailable|The sysadmin chose/);
});

test("a regular user's Settings shows its menus under Models for your work, and reads none of the pages closed to them", async () => {
  // The four kinds about harness profiles are none to a user (access_levels.py): the service answers 403 for each.
  const CLOSED = /^\/v1\/config\/(ai_models|ai-models|tiers|profiles|skills)\b/;
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (CLOSED.test(url)) return Promise.resolve(new Response(JSON.stringify({ detail: "pat@example.com cannot see this." }), { status: 403, headers: { "Content-Type": "application/json" } }));
    if (url === "/v1/me/settings") return respond({ ...SAVED, overrides: { voice: { tone: null, detail: null }, budgets: { small: null, medium: null, large: null }, planning: { max_usd: null, max_unasked_usd: null }, repos: {} } });
    if (url === "/v1/repos") return respond({ repos: [] });
    if (url === "/v1/me/defaults") return respond({ voice: {}, budgets: {}, planning: {}, coding: CODING });
    if (url === "/v1/config/catalog") return respond(CATALOG);
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <AccessProvider value={accessOf({ areas: { own_goal: "change", task_policy: "read", advanced: "read", ai_models: "none", tiers: "none", profiles: "none", skills: "none" } })}>
          <SettingsPage />
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );

  const easy = await menu("Easy tasks: Muxxy's choice");
  await waitFor(() => expect(easy.textContent).toBe("Muxxy's choiceluna, $0.20 in, $1.20 out"));
  fireEvent.click(await menu("Standard tasks: Muxxy's choice"));
  expect((await list("Standard tasks")).getAllByRole("option")).toHaveLength(5);
  // The menus come from the two reads open to every user.
  expect(asked).toContain("/v1/me/defaults");
  expect(asked).toContain("/v1/config/catalog");
  expect(asked.filter((url) => CLOSED.test(url))).toEqual([]);
  // No part of the page says a read failed.
  expect(screen.queryAllByRole("alert").map((alert) => alert.textContent).join("")).toBe("");
});

test("an open menu lists Muxxy's choice with the model it means, then each model with its price, cheapest first", async () => {
  codingModels(undefined);

  const standard = await menu("Standard tasks: Muxxy's choice");
  await waitFor(() => expect(standard.textContent).toContain("$4.00 in"));
  fireEvent.click(standard);

  expect((await list("Standard tasks")).getAllByRole("option").map((each) => each.textContent)).toEqual([
    "Muxxy's choiceopus",
    "luna$0.20 in, $1.20 out",
    "sonnet$2.00 in, $10.00 out",
    "opus$4.00 in, $20.00 out",
    "unlisted",
  ]);
});

test("a pick saves one model for its kind of task, and Muxxy's choice saves none", async () => {
  const put = codingModels({ easy: ["openai-responses:luna"] });

  fireEvent.click(await menu("Standard tasks: Muxxy's choice"));
  fireEvent.click(await option("Standard tasks", /^sonnet/));
  await waitFor(() => expect(put).toHaveLength(1));
  expect(put[0].overrides.models).toEqual({ easy: ["openai-responses:luna"], standard: ["claude:sonnet"] });
  expect((await menu("Standard tasks: sonnet")).textContent).toContain("sonnet$2.00 in, $10.00 out");
  expect(await screen.findByText("Saved")).toBeTruthy();

  fireEvent.click(await menu("Easy tasks: luna"));
  fireEvent.click(await option("Easy tasks", /^Muxxy's choice/));
  await waitFor(() => expect(put).toHaveLength(2));
  expect(put[1].overrides.models).toEqual({ standard: ["claude:sonnet"] });
  expect(await menu("Easy tasks: Muxxy's choice")).toBeTruthy();
});

test("a saved pick that is not among the models served shows Muxxy's choice", async () => {
  codingModels({ easy: ["openai-responses:luna"], standard: ["claude:retired"] });

  expect(await menu("Easy tasks: luna")).toBeTruthy();
  expect(await menu("Standard tasks: Muxxy's choice")).toBeTruthy();
});

test("a service from before the menus answers with no coding choices, and the section shows without menus", async () => {
  codingModels({ standard: ["harness:pi-lean/claude:sonnet", "harness:pi-lean/claude:opus"] }, null);

  const section = await screen.findByTestId("coding-models");
  await screen.findByText("Appearance and notifications");
  expect(section.textContent).toBe("Models for your workMuxxy's choice is selected by default. You can change it based on what the sysadmin has made available.");
  expect(section.querySelector("button")).toBeNull();
});

// What GET /v1/me/defaults says of planning and reviews: a row each, with the models the person may pick.
const JOBS = [
  { job: "planning", name: "Planning", description: "Writes the plan's tasks", choice: "claude:opus", models: ["claude:opus", "openai-responses:luna"] },
  { job: "reviews", name: "Reviews", description: "Checks plans and changes", choice: "openai-responses:luna", models: ["openai-responses:luna", "claude:sonnet", "claude:opus"] },
];

test("Planning and Reviews follow the kinds of task, each with its own models and the order they are tried in", async () => {
  codingModels(undefined, CODING, JOBS);

  await menu("Planning: Muxxy's choice");
  const section = screen.getByTestId("coding-models");
  expect(within(section).getAllByRole("button").map((each) => each.getAttribute("aria-label") ?? "").map((label) => label.split(":")[0])).toEqual(["Easy tasks", "Standard tasks", "Complex tasks", "Planning", "Reviews"]);
  expect(section.textContent).toContain("PlanningWrites the plan's tasks");
  expect(section.textContent?.match(NEXT)?.slice(1)).toEqual(["If it's unavailable, Muxxy tries luna.", "If it's unavailable, Muxxy tries sonnet, then opus."]);

  fireEvent.click(await menu("Planning: Muxxy's choice"));
  // Only the sysadmin's planning models, though the kinds of task offer more.
  await waitFor(async () => expect((await list("Planning")).getAllByRole("option").map((each) => each.textContent)).toEqual(["Muxxy's choiceopus", "luna$0.20 in, $1.20 out", "opus$4.00 in, $20.00 out"]));
});

test("a pick for planning or reviews is saved beside the kinds of task, and the line under the menu follows it", async () => {
  const put = codingModels({ easy: ["openai-responses:luna"] }, CODING, JOBS, { job_models: { planning: ["openai-responses:luna"] } });

  fireEvent.click(await menu("Reviews: Muxxy's choice"));
  fireEvent.click(await option("Reviews", /^sonnet/));
  await waitFor(() => expect(put).toHaveLength(1));
  expect(put[0].overrides).toMatchObject({ models: { easy: ["openai-responses:luna"] }, job_models: { planning: ["openai-responses:luna"], reviews: ["claude:sonnet"] } });
  await menu("Reviews: sonnet");
  const section = screen.getByTestId("coding-models");
  expect(section.textContent).toContain("If it's unavailable, Muxxy tries luna, then opus.");
  expect(section.textContent).not.toContain("The sysadmin chose");

  fireEvent.click(await menu("Planning: luna"));
  fireEvent.click(await option("Planning", /^Muxxy's choice/));
  await waitFor(() => expect(put).toHaveLength(2));
  expect(put[1].overrides.job_models).toEqual({ reviews: ["claude:sonnet"] });
});
