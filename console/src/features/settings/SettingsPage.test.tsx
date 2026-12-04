import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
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
    if (url === "/v1/me/defaults") return respond({ voice: { tone: "casual", detail: "low" }, budgets: { small: "3.00", medium: "8.00", large: "20.00" }, planning: { max_usd: "4.00", max_unasked_usd: "12.00" }, max_task_usd: "100.00", max_split_parts: 8, tiers: [{ name: "standard", models: ["harness:pi-lean/claude:sonnet"] }], models: ["harness:pi-lean/claude:sonnet", "harness:pi-careful/claude:opus"] });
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
  await waitFor(() => expect(section.textContent).toContain("$3.00, the default"));
  expect(section.textContent).toContain("Casual, the default");
  // The split rule shows with its number, so a person knows how Muxxy divides an issue's work.
  expect(section.textContent).toContain("Most tasks from one issue8");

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
  await screen.findByText("Coding models for a small task");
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
