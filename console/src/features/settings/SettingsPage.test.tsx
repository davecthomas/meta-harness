import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
    if (url === "/v1/me/defaults") return respond({ voice: { tone: "casual", detail: "low" }, budgets: { small: "3.00", medium: "8.00", large: "20.00" }, planning: { max_usd: "4.00", max_unasked_usd: "12.00" }, max_task_usd: "100.00", max_split_parts: 8, max_new_tasks: 5, tiers: [{ name: "standard", models: ["harness:pi-lean/claude:sonnet"] }], models: ["harness:pi-lean/claude:sonnet", "harness:pi-careful/claude:opus"] });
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
  // The split rule shows with its number, so a person knows how Muxxy divides an issue's work.
  expect(section.textContent).toContain("Most tasks from one issue8");
  // So does the most new tasks one plan holds: the rest of a goal is planned when those have ended.
  expect(section.textContent).toContain("Most new tasks in one plan5");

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

  // Their own model for a kind of task, picked from what the deployment offers, each named as a person reads it.
  // With none of their own, the sysadmin's model shows picked, and a pick adds to it.
  expect(section.textContent).toContain("sonnet on pi-lean, the default");
  expect((screen.getByRole("checkbox", { name: "sonnet on pi-lean, the default" }) as HTMLInputElement).checked).toBe(true);
  fireEvent.click(screen.getByRole("checkbox", { name: "opus on pi-careful" }));
  await waitFor(() => expect(put).toHaveLength(3));
  expect(put[2].overrides.models).toEqual({ standard: ["harness:pi-lean/claude:sonnet", "harness:pi-careful/claude:opus"] });
  // Back to exactly the sysadmin's: nothing of their own is kept, so they follow its list again.
  fireEvent.click(screen.getByRole("checkbox", { name: "opus on pi-careful" }));
  await waitFor(() => expect(put).toHaveLength(4));
  expect(put[3].overrides.models).toEqual({ standard: [] });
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
  const defaults = { voice: {}, budgets: {}, planning: {}, tiers: [{ name: "small", models: [] }], models: [], repos: {} };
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
  await screen.findByText("Coding models for small tasks");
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
    if (url === "/v1/me/defaults") return respond({ voice: { tone: "casual", detail: "low" }, budgets: { small: "3.00", medium: "8.00", large: "20.00" }, planning: { max_usd: "4.00" }, max_task_usd: "100.00", max_split_parts: 8, max_new_tasks: 5 });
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
  await waitFor(() => expect(section.textContent).toContain("Most tasks from one issue8, set by a sysadmin"));
  expect(section.textContent).toContain("Most new tasks in one plan5, set by a sysadmin");
  expect(section.textContent).toContain("$3.00, set by a sysadmin");
  expect(section.textContent).toContain("$20.00, set by a sysadmin");
  expect(section.textContent).toContain("$4.00, the default");
  return Array.from(section.querySelectorAll("[data-testid=setting-link]")).map((a) => a.getAttribute("href"));
}

test("a row with the sysadmin's value says so, and a sysadmin's row links to the field on Advanced", async () => {
  const links = await sysadminsRows(true);
  expect(links).toContain("/config?kind=advanced&field=max_split_parts");
  expect(links).toContain("/config?kind=advanced&field=max_new_tasks");
  expect(links.filter((href) => href === "/config?kind=advanced&field=max_usd_by_size")).toHaveLength(3);
});

test("anyone else reads that a sysadmin sets it, with no link", async () => {
  expect(await sysadminsRows(false)).toEqual([]);
});
