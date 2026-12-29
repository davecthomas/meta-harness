import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { App, HEADER_HEIGHT, LOGO_HEIGHT } from "./App";
import { api } from "./api";
import { readNow, shown } from "./data";
import { forgetRepoHealth } from "./features/repos/health";
import { theme } from "./theme";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => vi.unstubAllGlobals());

function renderAt(path: string) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the shell signs in, shows the navigation, and opens the page for the path", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com" });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });

  renderAt("/goals");

  expect(await screen.findByRole("heading", { name: "Goals" })).toBeTruthy();
  for (const name of ["Overview", "Goals", "Tasks", "New goal"]) {
    expect(screen.getAllByRole("link", { name }).length).toBeGreaterThan(0);
  }
  expect(within(screen.getByRole("main")).getByText(/No open goal yet\./)).toBeTruthy();
  // New goal sits just above Goals, and Help at the foot of the pane, after every page's entry.
  const pane = Array.from(document.querySelectorAll("nav a")).map((a) => a.textContent);
  expect(pane.indexOf("New goal")).toBe(pane.indexOf("Goals") - 1);
  expect(pane.indexOf("Help")).toBeGreaterThan(pane.indexOf("Tasks"));
  expect(pane.filter((name) => name === "Help")).toHaveLength(1);
});

test("an identity outside the access list sees why, and no page", async () => {
  vi.stubGlobal("fetch", () => respond({ detail: "someone@example.com is not on the console's access list" }, 403));

  renderAt("/");

  expect(await screen.findByText("This account may not open the console")).toBeTruthy();
  expect(screen.getByText(/not on the console's access list/)).toBeTruthy();
  // The way out: ask to be invited, or use another account.
  expect(screen.getByText(/Ask an admin to invite this Google account/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Sign out and use another account" })).toBeTruthy();
});

test("a console that cannot be reached says so, apart from an account that is refused", async () => {
  vi.stubGlobal("fetch", () => respond({ detail: "the planner did not answer" }, 502));

  renderAt("/");

  expect(await screen.findByText("The console could not be reached")).toBeTruthy();
  expect(screen.getByText("the planner did not answer")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  expect(screen.queryByText("This account may not open the console")).toBeNull();
});

test("without a session the console shows Google sign-in, and signing in opens the page", async () => {
  let signedIn = false;
  const posted: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me") return signedIn ? respond({ identity: "operator@example.com" }) : respond({ detail: "not signed in" }, 401);
    if (url === "/auth/config") return respond({ google_client_id: "client.apps.googleusercontent.com" });
    if (url === "/auth/google") {
      posted.push(JSON.parse(String(init?.body)));
      signedIn = true;
      return respond({ identity: "operator@example.com" });
    }
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  // Google Identity Services, as the page sees it: the button calls back with an ID token.
  let callback: ((r: { credential: string }) => void) | null = null;
  vi.stubGlobal("google", {
    accounts: {
      id: {
        initialize: (options: { client_id: string; callback: (r: { credential: string }) => void }) => {
          expect(options.client_id).toBe("client.apps.googleusercontent.com");
          callback = options.callback;
        },
        renderButton: (element: HTMLElement) => {
          element.textContent = "Sign in with Google";
        },
        disableAutoSelect: () => {},
      },
    },
  });

  renderAt("/goals");

  expect(await screen.findByText("Sign in with Google")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Goals" })).toBeNull();
  callback!({ credential: "google-id-token" });

  expect(await screen.findByRole("heading", { name: "Goals" })).toBeTruthy();
  expect(posted).toEqual([{ credential: "google-id-token" }]);
});

test.each([
  [["operator", "admin"], true],
  [["operator"], false],
// A /v1/me from an edge from before areas says only roles, and the console keeps the rule it had while old and new
// code run side by side during a deploy: the menu is an admin's alone.
])("roles %j, with no areas: the Sysadmin menu shows only to a sysadmin", async (roles, shown) => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });

  renderAt("/goals");

  expect(await screen.findByRole("heading", { name: "Goals" })).toBeTruthy();
  // The admin pages share one entry at the bottom of the pane: a click opens them in a menu.
  const menu = screen.queryByRole("button", { name: "Sysadmin" });
  expect(!!menu).toBe(shown);
  if (menu) {
    fireEvent.click(menu);
    await screen.findAllByRole("menuitem");
  }
  const items = screen.queryAllByRole("menuitem", { hidden: true }).map((item) => item.textContent);
  for (const name of ["Configuration", "Users", "Deploys", "Audit", "Google Cloud"]) {
    expect(items.includes(name)).toBe(shown);
  }
  // One place for each thing: repositories are under Configuration, and the kill switch is in the header.
  expect(items.includes("Repositories") || items.includes("Kill switch")).toBe(false);
});

// The levels GET /v1/me serves a user and a Muxxy dev (access_levels.TABLE): each reads most configuration kinds,
// invites, the public pages, the audit of changes, the totals and Muxxy Health in brief; a Muxxy dev also reads
// Muxxy Health's problems and the system goals.
const READS = { ai_models: "read", tiers: "read", profiles: "read", skills: "read", repos: "read", trackers: "read", planning: "read", task_policy: "read", advanced: "read", reviewers: "read", kill_switch: "read", version: "read", invites: "read", public_pages: "read", audit_changes: "read", machine_prices: "read", deploys: "read", user_statistics: "read", scale: "read", health_brief: "read" };
const USER_AREAS = { own_goal: "change", ...READS };
const DEV_AREAS = { ...USER_AREAS, system_goal: "read", team_goal: "read", system_health: "read", health: "read" };

test.each([
  ["user", USER_AREAS, ["Configuration", "User statistics", "Users", "Privacy and terms", "Deploys", "Muxxy Health", "Audit", "Reviewer findings", "Scale and cost"]],
  ["muxxy_dev", DEV_AREAS, ["Configuration", "User statistics", "Users", "Privacy and terms", "Deploys", "Muxxy Health", "Audit", "Reviewer findings", "Scale and cost"]],
])("a %s's System settings menu lists the areas they read, and no other", async (role, areas, listed) => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles: ["operator"], role, areas });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });

  renderAt("/goals");

  expect(await screen.findByRole("heading", { name: "Goals" })).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "System settings" }));
  await screen.findAllByRole("menuitem");
  expect(screen.queryByRole("button", { name: "Sysadmin" })).toBeNull();
  expect(screen.queryAllByRole("menuitem", { hidden: true }).map((item) => item.textContent)).toEqual(listed);
  // The goals Muxxy runs on itself are in the pane for one who reads them.
  expect(!!screen.queryByRole("link", { name: "System Health Goals" })).toBe(role === "muxxy_dev");
  // No one but a sysadmin is offered the kill switch.
  expect(screen.queryByRole("button", { name: /Stop everything/ })).toBeNull();
});

test.each([
  [["operator", "admin"], ["/repos", "/repos?tab=activity", "/repos?tab=adr", "/repos?tab=settings"]],
  [["operator"], ["/repos", "/repos?tab=activity", "/repos?tab=adr"]],
])("roles %j: Repos opens in the pane to its page's tabs, with the open one marked", async (roles, addresses) => {
  forgetRepoHealth();
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles });
    if (url.startsWith("/v1/activity")) return respond({ days: 91, year: new Date().getFullYear(), first_year: new Date().getFullYear(), total: 0, repos: [] });
    if (url.startsWith("/v1/repos/health")) return respond({ repos: [{ repo: "o/r", base: { state: "failing", commit: "4c1e9d0", failing: ["npm test"], checks: [] }, default_checks: [], goals: [], reruns: [] }], failing: 1 });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });

  renderAt("/repos?tab=activity");

  expect(await screen.findByTestId("no-repo-activity")).toBeTruthy();
  const pane = () => Array.from(document.querySelectorAll<HTMLAnchorElement>('nav a[href^="/repos"]'));
  // The first is Repos itself.
  const leaves = () => pane().slice(1);
  const current = () => leaves().filter((a) => a.getAttribute("aria-current") === "page").map((a) => a.textContent);
  expect(leaves().map((a) => a.getAttribute("href"))).toEqual(addresses);
  expect(current()).toEqual(["Activity"]);
  expect((await screen.findByTestId("repos-failing")).textContent).toBe("1 failing");

  fireEvent.click(leaves()[0]);
  expect(await screen.findByTestId("repo-health-o/r")).toBeTruthy();
  expect(current()).toEqual(["Health"]);

  fireEvent.click(screen.getByRole("button", { name: "Close Repos" }));
  expect(leaves()).toEqual([]);
});

test("the Overview neither shows nor reads the pull requests", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles: ["operator"] });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });

  renderAt("/");

  expect(await screen.findByRole("heading", { name: "Overview" })).toBeTruthy();
  await vi.waitFor(() => expect(asked.some((url) => url.startsWith("/v1/events"))).toBe(true));
  expect(asked.filter((url) => url.startsWith("/v1/activity"))).toEqual([]);
  expect(screen.queryByRole("heading", { name: "Pull requests" })).toBeNull();
});

test("the footer ends a signed-in page with the version and the deployed commit, linked, and the header has neither", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles: ["operator"] });
    if (url === "/v1/version") return respond({ version: "0.21.1", commit: "4a286e3c0ffee" });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });

  renderAt("/goals");

  const footer = within(screen.getByTestId("footer"));
  expect((await footer.findByTestId("version")).textContent).toBe("v0.21.1 · 4a286e3");
  expect(footer.getByRole("link", { name: "4a286e3" }).getAttribute("href")).toBe("https://github.com/davecthomas/meta-harness/commit/4a286e3c0ffee");
  expect(footer.getByRole("link", { name: "GitHub" }).getAttribute("href")).toBe("https://github.com/davecthomas/meta-harness");
  expect(footer.getByText("The Open Meta-Harness for Converting Ideas to Deployed Code, at Scale")).toBeTruthy();
  // The footer comes after the page's content, inside the main area.
  const main = screen.getByRole("main");
  expect(main.lastElementChild).toBe(screen.getByTestId("footer"));
  const header = within(screen.getByRole("banner"));
  expect(header.queryByTestId("version")).toBeNull();
  expect(header.queryByText(/v0\.21\.1/)).toBeNull();
  expect(header.queryByRole("link", { name: "4a286e3" })).toBeNull();
});

test("the sign-in screen ends with the footer, with the version and commit from /auth/config", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/me") return respond({ detail: "not signed in" }, 401);
    if (url === "/auth/config") return respond({ google_client_id: "client.apps.googleusercontent.com", version: "0.21.1", commit: "4a286e3c0ffee" });
    return respond({ detail: "not stubbed" }, 404);
  });
  vi.stubGlobal("google", {
    accounts: { id: { initialize: () => {}, renderButton: () => {}, disableAutoSelect: () => {} } },
  });

  renderAt("/");

  const footer = within(await screen.findByTestId("footer"));
  expect(footer.getByRole("img", { name: "Muxxy" })).toBeTruthy();
  expect(footer.getByText("The Open Meta-Harness for Converting Ideas to Deployed Code, at Scale")).toBeTruthy();
  expect(footer.getByRole("link", { name: "GitHub" }).getAttribute("href")).toBe("https://github.com/davecthomas/meta-harness");
  expect(screen.getByTestId("google-sign-in")).toBeTruthy();
  // Signed out, /v1/version is not asked for: the edge would refuse it.
  expect(asked).not.toContain("/v1/version");
  expect((await screen.findByTestId("version")).textContent).toBe("v0.21.1 \u00b7 4a286e3");
});

function stubSignedIn() {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles: ["operator"] });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
}

test("the header has a link to the Overview named Muxxy, and no Meta-harness name", async () => {
  stubSignedIn();
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });
  const header = within(screen.getByRole("banner"));
  expect(header.getByRole("link", { name: "Muxxy" }).getAttribute("href")).toBe("/");
  expect(header.queryByText("Meta-harness")).toBeNull();
});

test("the header shows the lockup at wide widths and the symbol alone at phone width", async () => {
  stubSignedIn();
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });
  const images = within(screen.getByRole("banner")).getAllByRole("img", { name: "Muxxy" });
  expect(images).toHaveLength(2);
  const [wide, phone] = images;
  expect(wide.getAttribute("src")).toContain("muxxy-lockup.svg");
  expect(wide.className).toContain("mantine-visible-from-sm");
  expect(phone.getAttribute("src")).toContain("muxxy-symbol.svg");
  expect(phone.className).toContain("mantine-hidden-from-sm");
  // Large enough to read: at 32 pixels the name's letters were 7 pixels tall.
  expect(LOGO_HEIGHT).toBeGreaterThanOrEqual(53);
  expect(HEADER_HEIGHT).toBeGreaterThan(LOGO_HEIGHT);
  for (const image of images) expect(image.style.getPropertyValue("--image-height") || image.style.height).toContain(`${LOGO_HEIGHT / 16}rem`);
});

test("an address that is no page's says so and offers the ways on", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles: ["operator"] });
    return respond({});
  });

  renderAt("/goalz");

  const missing = await screen.findByTestId("no-such-page");
  expect(missing.textContent).toContain("Nothing is at /goalz");
  expect(within(missing).getByRole("link", { name: "Goals" }).getAttribute("href")).toBe("/goals");
});

test("the left menu hides for more room on the page, by its button or the shortcut, and stays hidden next time", async () => {
  window.localStorage.removeItem("mh:menu-hidden");
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com" });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  const first = renderAt("/goals");

  fireEvent.click(await screen.findByRole("button", { name: "Hide the menu" }));
  expect(screen.getByRole("button", { name: "Show the menu" })).toBeTruthy();
  expect(window.localStorage.getItem("mh:menu-hidden")).toBe("1");
  first.unmount();

  renderAt("/goals");
  expect(await screen.findByRole("button", { name: "Show the menu" })).toBeTruthy();
  fireEvent.keyDown(document.documentElement, { key: "\\", code: "Backslash", ctrlKey: true });
  expect(await screen.findByRole("button", { name: "Hide the menu" })).toBeTruthy();
  expect(window.localStorage.getItem("mh:menu-hidden")).toBe("0");
});

test("one press of the theme toggle changes the theme, and the saved theme does not put the old one back", async () => {
  // The settings answer with the theme saved before the press until the press's save lands, as a slow save
  // does: the toggle once read that answer back and undid itself.
  let saved = "dark";
  let saves = 0;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com" });
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      saves += 1;
      const next = JSON.parse(String(init.body)).appearance;
      return new Promise((resolve) => setTimeout(() => resolve(respond({ appearance: (saved = next) })), 200)).then((r) => r as Response);
    }
    if (url === "/v1/me/settings") return respond({ appearance: saved, planner: { repos: [] } });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });
  const scheme = () => document.documentElement.getAttribute("data-mantine-color-scheme");
  await vi.waitFor(() => expect(scheme()).toBe("dark"));

  fireEvent.click(screen.getByRole("button", { name: "Toggle theme" }));

  await vi.waitFor(() => expect(saves).toBe(1));
  await new Promise((r) => setTimeout(r, 400));
  expect(scheme()).toBe("light");
});

test("a sysadmin viewing as a regular user sees a strip across the top with the way back, and no admin menu", async () => {
  const sent: { url: string; body: string }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push({ url, body: String(init.body) });
    if (url === "/v1/me") return respond({ identity: "dave@example.com", roles: ["operator"], view: "user" });
    if (url === "/auth/view") return respond({ identity: "dave@example.com", view: "sysadmin" });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  const reload = vi.fn();
  vi.stubGlobal("location", { ...window.location, reload, assign: vi.fn() });

  renderAt("/goals");

  const strip = await screen.findByTestId("view-as-banner");
  expect(strip.textContent).toContain("You are viewing Muxxy as a regular user.");
  // The strip is in the header, above everything, on every page.
  expect(strip.closest("header")).not.toBeNull();
  expect(screen.queryByRole("link", { name: "Users" })).toBeNull();

  expect(within(strip).getByRole("link", { name: "New user setup" }).getAttribute("href")).toBe("/setup?step=1");
  fireEvent.click(within(strip).getByRole("button", { name: "Back to sysadmin view" }));

  await vi.waitFor(() => expect(reload).toHaveBeenCalled());
  expect(sent).toEqual([{ url: "/auth/view", body: JSON.stringify({ as: "sysadmin" }) }]);
});

test("a sysadmin's account menu offers the regular user's view, and a regular user's has no such entry", async () => {
  const sent: { url: string; body: string }[] = [];
  let me: Record<string, unknown> = { identity: "dave@example.com", roles: ["operator", "admin", "sysadmin"], view: "sysadmin" };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push({ url, body: String(init.body) });
    if (url === "/v1/me") return respond(me);
    if (url === "/auth/view") return respond({ identity: "dave@example.com", view: "user" });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, reload: vi.fn(), assign });

  const first = renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });
  expect(screen.queryByTestId("view-as-banner")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Your account" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "View as a regular user" }));

  // The regular user's view opens on the Overview: the page they were on may be an admin's.
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
  expect(sent).toEqual([{ url: "/auth/view", body: JSON.stringify({ as: "user" }) }]);
  first.unmount();

  me = { identity: "pat@example.com", roles: ["operator"] };
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });
  fireEvent.click(screen.getByRole("button", { name: "Your account" }));
  await screen.findByRole("menuitem", { name: "Sign out" });
  expect(screen.queryByRole("menuitem", { name: "View as a regular user" })).toBeNull();
  expect(screen.queryByTestId("view-as-banner")).toBeNull();
});

// The edge answers each request with the role the view is of (edge/app.py): the console asks for the view, and draws
// what the answer lets it.
test("a sysadmin views Muxxy as a Muxxy dev from the account menu, sees that role's pages, and comes back", async () => {
  const sent: { url: string; body: string }[] = [];
  let me: Record<string, unknown> = { identity: "dave@example.com", roles: ["operator", "admin", "sysadmin"], view: "sysadmin", role: "admin" };
  const read: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push({ url, body: String(init.body) });
    else read.push(url);
    if (url === "/v1/me") return respond(me);
    if (url === "/v1/me/trust") return respond({ level: "new" });
    if (url === "/v1/me/settings") return respond({ appearance: "light", notifications: false, planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: false } });
    if (url === "/auth/view") return respond({ identity: "dave@example.com", view: "muxxy_dev" });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  const reload = vi.fn();
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, reload, assign });

  const first = renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });
  fireEvent.click(screen.getByRole("button", { name: "Your account" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "View as a Muxxy dev" }));
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
  expect(sent).toEqual([{ url: "/auth/view", body: JSON.stringify({ as: "muxxy_dev" }) }]);
  first.unmount();

  // A Muxxy dev reads the team's goals and System health, and none of the users' pages.
  me = { identity: "dave@example.com", roles: ["operator"], view: "muxxy_dev", role: "muxxy_dev", areas: { own_goal: "change", team_goal: "read", system_goal: "read", health: "read", users: "none" } };
  const second = renderAt("/settings");
  const strip = await screen.findByTestId("view-as-banner");
  expect(strip.textContent).toContain("You are viewing Muxxy as a Muxxy dev.");
  expect((await screen.findByTestId("my-trust")).textContent).toContain("New");
  // The menu of the admin pages has the name that role reads.
  expect(screen.getByRole("button", { name: "System settings" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sysadmin" })).toBeNull();
  second.unmount();
  read.length = 0;
  renderAt("/sysadmin/users");
  expect((await screen.findByTestId("admin-only")).textContent).toContain("You are viewing Muxxy as a Muxxy dev, who cannot open this page.");
  expect(read.filter((url) => url.startsWith("/v1/admin")), "a page that role cannot open asks for nothing").toEqual([]);

  fireEvent.click(within(screen.getByTestId("view-as-banner")).getByRole("button", { name: "Back to sysadmin view" }));
  await vi.waitFor(() => expect(reload).toHaveBeenCalled());
  expect(sent[1]).toEqual({ url: "/auth/view", body: JSON.stringify({ as: "sysadmin" }) });
});

test("an admin page opened by someone who is not an admin says so, and offers a sysadmin in the user's view the way back", async () => {
  let me: Record<string, unknown> = { identity: "pat@example.com", roles: ["operator"] };
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond(me);
    return respond({ detail: "pat@example.com is not an admin" }, 403);
  });

  const first = renderAt("/sysadmin/users");

  const said = await screen.findByTestId("admin-only");
  expect(said.textContent).toContain("This page is for admins");
  expect(screen.queryByRole("heading", { name: "Users" })).toBeNull();
  expect(within(said).queryByRole("button", { name: "Back to sysadmin view" })).toBeNull();
  first.unmount();

  me = { identity: "dave@example.com", roles: ["operator"], view: "user" };
  renderAt("/sysadmin/logs");
  const viewing = await screen.findByTestId("admin-only");
  expect(viewing.textContent).toContain("You are viewing Muxxy as a regular user, who cannot open this page.");
  expect(within(viewing).getByRole("button", { name: "Back to sysadmin view" })).toBeTruthy();
});

// jsdom applies no media query and lays nothing out, so this checks class names only. Whether the header and the
// page fit a 360 px screen is the browser test's to prove (e2e/accessibility.e2e.ts).
test("class names only: every header control is in the header, Stop everything has the phone class, and the touch ones the 44 px class", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles: ["admin"] });
    if (url.startsWith("/v1/kill-switch")) return respond({ engaged: false, draining: false, running: 1 });
    return respond({ goals: [], total: 0 }, 200);
  });

  renderAt("/goals");

  const stop = await screen.findByRole("button", { name: "Stop everything" });
  const header = document.querySelector("header") as HTMLElement;
  expect(header.contains(stop)).toBe(true);
  expect(stop.className).toContain("header-stop");
  for (const name of ["Menu", /^Needs you/, "Toggle theme", "Your account"]) {
    const control = within(header).getByRole("button", { name });
    expect(control.className).toContain("header-touch");
  }
});

// An answer the test gives when it chooses, for a send held back.
function held(): { promise: Promise<Response>; give: (body: unknown, status?: number) => void } {
  let done!: (r: Response) => void;
  const promise = new Promise<Response>((resolve) => (done = resolve));
  return { promise, give: (body, status = 200) => done(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })) };
}

test("Agent Chat opens from the menu without reading it on other pages, and an account change drops drafts and late results", async () => {
  let identity = "one@example.com";
  const search = held(), post = held(), next = held();
  const asked: string[] = [];
  const first = { id: "old", root_id: "old", repo_name: "o/r", repo_id: "github:1", seq: 1, kind: "message", text: "Old post", at: "2026-01-01T00:00:00Z" };
  const page = { entries: [first], through: 1, thread_seq: 1, before: null, newer_count: 0 };
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
    asked.push(url);
    if (url === "/v1/me") return respond({ identity, areas: { chatroom: "change" } });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    if (url === "/v1/repos?pushable=1") return respond({ repos: [{ name: "o/r" }] });
    if (url === "/v1/chatroom/room") return respond({ agents: [], categories: [] });
    if (url === "/v1/chatroom/offers") return respond({ offers: [], revision: 1 });
    if (url === "/v1/chatroom/search") return search.promise;
    if (url.startsWith("/v1/chatroom/entries")) {
      if (init.method === "POST") return post.promise;
      return identity === "one@example.com" ? respond(page) : next.promise;
    }
    return respond({}, 404);
  });
  renderAt("/goals");
  const link = await screen.findByRole("link", { name: "Agent Chat" });
  expect(link.getAttribute("href")).toBe("/chatroom");
  expect(asked.some((path) => path.includes("chatroom"))).toBe(false);
  fireEvent.click(link);
  fireEvent.click(await screen.findByRole("button", { name: "Show discussions" }));
  await screen.findByText("Old post");
  fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Secret draft" } });
  fireEvent.change(screen.getByLabelText("Search words"), { target: { value: "Secret phrase" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  // Both operations are still in flight when the identity changes.
  const privateRead = api.chatEntries({ view: "discussions", words: "Secret phrase" });
  const outstanding = readNow(privateRead);
  identity = "two@example.com";
  await act(() => readNow(api.me()));
  await screen.findByRole("heading", { name: "Agent Chat" });
  expect(screen.getByText("Your architects settle design choices, and you approve the ones that become rules.")).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "Show discussions" }));
  expect(document.body.textContent).not.toContain("Old post");
  expect(screen.queryByDisplayValue(/Secret/)).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  const count = asked.length;
  await act(async () => {
    search.give(page);
    post.give(first);
    await outstanding;
  });
  expect(asked.slice(count).filter((path) => path.includes("chatroom"))).toEqual([]);
  expect(shown(privateRead)).toBeNull();
  expect(asked.join(" ")).not.toMatch(/secret/i);
  await act(async () => next.give({ ...page, entries: [] }));
  expect(await screen.findByText(/No messages yet/)).toBeTruthy();
});

test("session loss unmounts the signed-in view and forgets the account before asking for sign-in", async () => {
  let expired = false;
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return expired ? respond({}, 401) : respond({ identity: "operator@example.com" });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({}, 404);
  });
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });
  expired = true;
  await act(() => readNow(api.me()));
  expect(await screen.findByTestId("session-ended")).toBeTruthy();
  expect(shown(api.me())).toBeNull();
  expect(screen.queryByRole("main")).toBeNull();
});

test("the theme toggle is busy in the same frame as the press while it saves, and a failed save says so beside it", async () => {
  const answer = held();
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com" });
    if (url === "/v1/me/settings" && init?.method === "PUT") return answer.promise;
    if (url === "/v1/me/settings") return respond({ appearance: "light", planner: { repos: [] } });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });
  const toggle = screen.getByRole("button", { name: "Toggle theme" });
  await vi.waitFor(() => expect(document.documentElement.getAttribute("data-mantine-color-scheme")).toBe("light"));

  fireEvent.click(toggle);
  expect(screen.getByRole("button", { name: "Toggle theme" }).getAttribute("aria-busy")).toBe("true");

  await act(async () => answer.give({ detail: "the settings could not be saved" }, 400));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("the settings could not be saved");
  expect(screen.getByRole("button", { name: "Toggle theme" }).getAttribute("aria-busy")).toBeNull();
});

test("signing out from the account menu is busy in the same frame as the pick, and a failure shows beside the menu", async () => {
  let answer = held();
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles: ["operator"] });
    if (url === "/auth/logout") return answer.promise;
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, reload: vi.fn(), assign });
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });

  fireEvent.click(screen.getByRole("button", { name: "Your account" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Sign out" }));
  expect(screen.getByRole("button", { name: "Your account" }).getAttribute("aria-busy")).toBe("true");

  await act(async () => answer.give({ detail: "the edge did not end the session" }, 409));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("the edge did not end the session");
  expect(assign).not.toHaveBeenCalled();

  answer = held();
  fireEvent.click(screen.getByRole("button", { name: "Your account" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Sign out", hidden: true }));
  await act(async () => answer.give({ signed_out: true }));
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
  expect(shown(api.me())).toBeNull();
  expect(screen.queryByRole("main")).toBeNull();
});

test("an account that is refused signs out by a button that is busy in the same frame as the press, and says why it failed beside it", async () => {
  const answer = held();
  vi.stubGlobal("fetch", (url: string) => (url === "/auth/logout" ? answer.promise : respond({ detail: "someone@example.com is not on the console's access list" }, 403)));
  renderAt("/");

  fireEvent.click(await screen.findByRole("button", { name: "Sign out and use another account" }));
  expect(screen.getByRole("button", { name: "Signing out…" }).hasAttribute("disabled")).toBe(true);

  await act(async () => answer.give({ detail: "the edge did not end the session" }, 409));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("the edge did not end the session");
  expect(screen.getByRole("button", { name: "Sign out and use another account" }).hasAttribute("disabled")).toBe(false);
});

test("a theme press before the settings are read stays busy until they are read and the theme is saved on them", async () => {
  const settings = held();
  const saved: unknown[] = [];
  let reads = 0;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com" });
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      saved.push(JSON.parse(String(init.body)));
      return respond(JSON.parse(String(init.body)));
    }
    if (url === "/v1/me/settings") return reads++ === 0 ? settings.promise : respond({ appearance: "system", planner: { repos: ["acme/web"] } });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });

  const next = document.documentElement.getAttribute("data-mantine-color-scheme") === "dark" ? "light" : "dark";
  fireEvent.click(screen.getByRole("button", { name: "Toggle theme" }));
  expect(screen.getByRole("button", { name: "Toggle theme" }).getAttribute("aria-busy")).toBe("true");
  expect(saved).toEqual([]);

  await act(async () => settings.give({ appearance: "system", planner: { repos: ["acme/web"] } }));
  await vi.waitFor(() => expect(saved).toEqual([{ appearance: next, planner: { repos: ["acme/web"] } }]));
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "Toggle theme" }).getAttribute("aria-busy")).toBeNull());
});

test("a theme press whose settings cannot be read says beside it that the theme was not saved", async () => {
  const saved: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com" });
    if (url === "/v1/me/settings" && init?.method === "PUT") {
      saved.push(init.body);
      return respond({});
    }
    if (url === "/v1/me/settings") return respond({ detail: "the settings are not there" }, 404);
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  renderAt("/goals");
  await screen.findByRole("heading", { name: "Goals" });

  fireEvent.click(screen.getByRole("button", { name: "Toggle theme" }));
  expect(screen.getByRole("button", { name: "Toggle theme" }).getAttribute("aria-busy")).toBe("true");
  expect((await screen.findByTestId("action-failed")).textContent).toContain("Muxxy could not read your settings, so it did not save the theme.");
  expect(saved).toEqual([]);
});

test("/sysadmin/invites opens the Users page with the Invites tab selected", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "dave@example.com", roles: ["operator", "admin"] });
    if (url === "/v1/admin/invite-domains") return respond({ domains: ["example.com"] });
    if (url === "/v1/admin/invite-email") return respond({ subject: "s", body: "b", shipped: true, saved_by: null, saved_at: null });
    if (url.startsWith("/v1/admin/users")) return respond({ users: [] });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });

  renderAt("/sysadmin/invites");

  expect(await screen.findByRole("heading", { name: "Users" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Invites" }).getAttribute("aria-selected")).toBe("true");
  expect(await screen.findByLabelText("Only allow invites to these email domains")).toBeTruthy();
});

function helpMenu(path: string) {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me") return respond({ identity: "operator@example.com", roles: ["admin"] });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  renderAt(path);
}

const listed = () => screen.queryByTestId("help-nav");

test("Help's list is open on a Help page and closed elsewhere", async () => {
  helpMenu("/help/issues");
  expect((await screen.findAllByRole("button", { name: "Close Help" })).length).toBeGreaterThan(0);
  expect((await screen.findAllByTestId("help-nav")).length).toBe(1);
  cleanup();
  helpMenu("/goals");
  expect((await screen.findAllByRole("button", { name: "Open Help" })).length).toBeGreaterThan(0);
  expect(listed()).toBeNull();
});

test("the arrow opens and closes Help's list without leaving the page, and the press lasts until Help is entered or left", async () => {
  helpMenu("/goals");
  fireEvent.click((await screen.findAllByRole("button", { name: "Open Help" }))[0]);
  expect((await screen.findAllByTestId("help-nav")).length).toBe(1);
  expect(screen.getByRole("heading", { name: "Goals" })).toBeTruthy();
  // Still pressed open after a move that stays outside Help.
  fireEvent.click(screen.getAllByRole("link", { name: "Tasks" })[0]);
  expect((await screen.findAllByTestId("help-nav")).length).toBe(1);
  // Entering Help sets it by the page again: pressing Help opens /help.
  fireEvent.click(screen.getAllByRole("link", { name: "Help" })[0]);
  expect(await screen.findByRole("heading", { name: "Help" })).toBeTruthy();
  fireEvent.click(screen.getAllByRole("button", { name: "Close Help" })[0]);
  expect(listed()).toBeNull();
});

test("an arrow press made outside Help does not come back after Help is entered and left", async () => {
  helpMenu("/goals");
  fireEvent.click((await screen.findAllByRole("button", { name: "Open Help" }))[0]);
  expect((await screen.findAllByTestId("help-nav")).length).toBe(1);
  fireEvent.click(screen.getAllByRole("link", { name: "Help" })[0]);
  expect(await screen.findByRole("heading", { name: "Help" })).toBeTruthy();
  fireEvent.click(screen.getAllByRole("link", { name: "Goals" })[0]);
  expect((await screen.findAllByRole("button", { name: "Open Help" })).length).toBeGreaterThan(0);
  expect(listed()).toBeNull();
});

test("Help stays above Admin, with its list scrolling inside half the menu's height", async () => {
  helpMenu("/help");
  const list = await screen.findByTestId("help-nav");
  expect(list.style.maxHeight).toBe("50vh");
  expect(list.style.overflowY).toBe("auto");
  const help = screen.getAllByRole("link", { name: "Help" })[0];
  const admin = await screen.findByText(/^(Sysadmin|Admin)$/);
  expect(help.compareDocumentPosition(admin) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});
