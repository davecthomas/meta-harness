import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { useUnsavedChanges } from "../../components/UnsavedChanges";
import { GitHubConnected, GitHubSection } from "./GitHubConnect";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
});

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
const CONNECTION = { enabled: true, why_off: null, state: "none", connected: false, login: null, scopes: "", connected_at: null, owners: [] as string[] };
const REACH = { repos: [], owners: [{ name: "acme", repos: 12 }, { name: "octo-dave", repos: 3 }], chosen: [], stale: false, why: null };

function Where() {
  const at = useLocation();
  return <span data-testid="where">{at.pathname + at.search}</span>;
}

function show(ui: React.ReactNode, at = "/settings") {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/github/connected" element={ui} />
          <Route path="*" element={<>{at.startsWith("/github") ? null : ui}<Where /></>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("an operator with no connection gets one button, which sends the browser to GitHub", async () => {
  const went: string[] = [];
  vi.stubGlobal("location", { ...window.location, pathname: "/goals/new", search: "?step=3", assign: (url: string) => went.push(url) });
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? json({ url: "https://github.com/login/oauth/authorize?client_id=cid&state=n" }) : json(CONNECTION)));
  show(<GitHubSection />);

  fireEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));

  await waitFor(() => expect(went).toEqual(["https://github.com/login/oauth/authorize?client_id=cid&state=n"]));
  expect(window.sessionStorage.getItem("mh:github-return-to")).toBe("/goals/new?step=3");
});

// An editor on the page that holds something unsaved, such as a New goal form.
function Unsaved() {
  return useUnsavedChanges({ dirty: true, describe: "the new goal", save: async () => true, discard: () => undefined }).element;
}

const APPROVAL = "https://github.com/login/oauth/authorize?client_id=cid&state=n";

test("with something unsaved on the page, Connect opens GitHub in a new tab and the page stays", async () => {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, pathname: "/goals/new", search: "?step=4", assign });
  const tab = { opener: window as Window | null, location: { href: "" }, close: vi.fn() };
  const open = vi.fn(() => tab);
  vi.stubGlobal("open", open);
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? json({ url: APPROVAL }) : json(CONNECTION)));
  window.sessionStorage.setItem("mh:github-return-to", "/setup");
  show(<><Unsaved /><GitHubSection /></>);

  fireEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));

  // Opened at the press, before GitHub's address is known, so the browser does not block it.
  expect(open).toHaveBeenCalledWith("", "_blank");
  await waitFor(() => expect(tab.location.href).toBe(APPROVAL));
  expect(tab.opener).toBeNull();
  expect(assign).not.toHaveBeenCalled();
  // The new tab keeps no place from an earlier try: it lands on Settings, which shows the connection.
  expect(window.sessionStorage.getItem("mh:github-return-to")).toBeNull();
});

// A tab's own session storage, as the page that opened it sees it. `refuses`: a browser that will not let the
// page write there.
function tabStorage(refuses = false): Storage {
  const kept = new Map<string, string>();
  return {
    get length() {
      return kept.size;
    },
    key: (n: number) => [...kept.keys()][n] ?? null,
    getItem: (name: string) => kept.get(name) ?? null,
    setItem: (name: string, value: string) => {
      if (refuses) throw new DOMException("refused", "SecurityError");
      kept.set(name, value);
    },
    removeItem: (name: string) => void kept.delete(name),
    clear: () => kept.clear(),
  };
}

// Presses Connect GitHub with something unsaved on the page, and gives back the new tab's session storage.
async function connectInNewTab(storage: Storage): Promise<Storage> {
  const tab = { opener: window as Window | null, location: { href: "" }, close: vi.fn(), sessionStorage: storage };
  vi.stubGlobal("open", () => tab);
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? json({ url: APPROVAL }) : json(CONNECTION)));
  show(<><Unsaved /><GitHubSection /></>);
  fireEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));
  await waitFor(() => expect(tab.location.href).toBe(APPROVAL));
  cleanup();
  return storage;
}

// Opens /github/connected in a tab whose session storage holds what `storage` holds.
function backInTab(storage: Storage, at = "/github/connected?code=abc&state=n1") {
  window.sessionStorage.clear();
  for (let n = 0; n < storage.length; n++) window.sessionStorage.setItem(storage.key(n)!, storage.getItem(storage.key(n)!)!);
  show(<GitHubConnected />, at);
}

test("a connection made in a new tab names the login, says the work is in the first tab, and stays put", async () => {
  const storage = await connectInNewTab(tabStorage());
  // The first tab keeps nothing of the trip: the mark is in the new tab's own storage.
  expect(window.sessionStorage.length).toBe(0);
  expect(storage.length).toBe(1);

  vi.stubGlobal("fetch", () => json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave" }));
  backInTab(storage);

  const done = await screen.findByTestId("github-connected");
  expect(done.textContent).toContain("GitHub is connected as octo-dave.");
  expect(done.textContent).toContain("Your work is still in the tab you came from. You can close this tab.");
  expect(within(done).getByRole("link", { name: "Open Settings" }).getAttribute("href")).toBe("/settings");
  // The page stays: it does not move to Settings or anywhere else.
  expect(screen.queryByTestId("where")).toBeNull();
  await waitFor(() => expect(window.sessionStorage.length).toBe(0));
});

test("a browser that refuses the mark still opens GitHub in the new tab, which lands on Settings once connected", async () => {
  const storage = await connectInNewTab(tabStorage(true));
  expect(storage.length).toBe(0);

  vi.stubGlobal("fetch", () => json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave" }));
  backInTab(storage);
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/settings"));
});

test("a connection refused in a new tab says the work is in the first tab, and links to Settings", async () => {
  const storage = await connectInNewTab(tabStorage());
  vi.stubGlobal("fetch", () => json({ detail: "this sign-in has expired" }, 409));
  backInTab(storage);

  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("this sign-in has expired");
  expect(screen.getByText("Your work is still in the tab you came from.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open Settings" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Back to Settings" })).toBeNull();
});

test("a new tab whose finish got no answer, though GitHub connected, says where the work is", async () => {
  const storage = await connectInNewTab(tabStorage());
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? Promise.reject(new TypeError("socket hang up")) : json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave" })));
  backInTab(storage);

  const done = await screen.findByTestId("github-connected");
  expect(done.textContent).toContain("GitHub is connected as octo-dave.");
  expect(done.textContent).toContain("Your work is still in the tab you came from.");
  expect(screen.queryByRole("link", { name: "Go back to where you were" })).toBeNull();
});

test("Connect GitHub on the page that finishes a connection keeps where to go back to", async () => {
  const went: string[] = [];
  window.sessionStorage.setItem("mh:github-return-to", "/goals/new?step=3");
  vi.stubGlobal("location", { ...window.location, pathname: "/github/connected", search: "?error=access_denied", assign: (url: string) => went.push(url) });
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? json({ url: APPROVAL }) : json(CONNECTION)));
  show(<GitHubConnected />, "/github/connected?error=access_denied");

  fireEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));

  await waitFor(() => expect(went).toEqual([APPROVAL]));
  // Back from GitHub, the connection goes on to where the operator was, not to this page and its old answer.
  expect(window.sessionStorage.getItem("mh:github-return-to")).toBe("/goals/new?step=3");
});

test("a connect that fails closes the tab it opened, and says why beside the button", async () => {
  const tab = { opener: window as Window | null, location: { href: "" }, close: vi.fn() };
  vi.stubGlobal("open", () => tab);
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? json({ detail: "connecting GitHub is not set up on this deployment" }, 409) : json(CONNECTION)));
  show(<><Unsaved /><GitHubSection /></>);

  fireEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));

  expect((await screen.findByTestId("action-failed")).textContent).toContain("connecting GitHub is not set up on this deployment");
  expect(tab.close).toHaveBeenCalled();
  expect(tab.location.href).toBe("");
});

test("a new tab the browser blocks moves the page to GitHub, where the browser asks before it leaves", async () => {
  const went: string[] = [];
  vi.stubGlobal("location", { ...window.location, pathname: "/goals/new", search: "?step=4", assign: (url: string) => went.push(url) });
  vi.stubGlobal("open", () => null);
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? json({ url: APPROVAL }) : json(CONNECTION)));
  show(<><Unsaved /><GitHubSection /></>);

  fireEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));

  await waitFor(() => expect(went).toEqual([APPROVAL]));
  expect(window.sessionStorage.getItem("mh:github-return-to")).toBe("/goals/new?step=4");
});

test("a connection says who it is as, and a broken one says to reconnect", async () => {
  vi.stubGlobal("fetch", (url: string) => (String(url).includes("/v1/repos/reachable") ? json(REACH) : json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave", scopes: "repo" })));
  show(<GitHubSection />);
  expect((await screen.findByTestId("github-section")).textContent).toContain("Connected as octo-dave");
  // The accounts to use are picked from what the connection reaches; with none picked, all of them count.
  await waitFor(() => expect(screen.getByTestId("github-owners").textContent).toContain("You can use 15 repos in Muxxy"));
  expect(screen.getByRole("button", { name: "Disconnect" })).toBeTruthy();
  cleanup();

  vi.stubGlobal("fetch", () => json({ ...CONNECTION, state: "broken", login: "octo-dave" }));
  show(<GitHubSection />);
  expect((await screen.findByTestId("github-section")).textContent).toContain("GitHub no longer accepts the connection as octo-dave");
  expect(screen.getByRole("button", { name: "Reconnect GitHub" })).toBeTruthy();
});

test("a deployment with no OAuth app says why connecting is off, and offers no button that cannot work", async () => {
  vi.stubGlobal("fetch", () => json({ ...CONNECTION, enabled: false, why_off: "connecting GitHub is not set up on this deployment. An admin sets three settings, then deploys" }));
  show(<GitHubSection />);
  expect((await screen.findByTestId("github-section")).textContent).toContain("An admin sets three settings");
  expect(screen.queryByRole("button", { name: "Connect GitHub" })).toBeNull();
});

test("back from GitHub, the code is handed over and the operator returns to where they were", async () => {
  const sent: unknown[] = [];
  window.sessionStorage.setItem("mh:github-return-to", "/goals/new?step=3");
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    sent.push(JSON.parse(String(init?.body)));
    return json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave" });
  });
  show(<GitHubConnected />, "/github/connected?code=abc&state=n1");

  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/goals/new?step=3"));
  expect(sent).toEqual([{ code: "abc", state: "n1" }]);
});

test("a sign-in GitHub refused, or the service refused, says why and offers to connect again", async () => {
  show(<GitHubConnected />, "/github/connected?error=access_denied&error_description=The+user+denied+access");
  expect((await screen.findByRole("alert")).textContent).toContain("GitHub did not connect: The user denied access.");
  expect(screen.getByRole("button", { name: "Connect GitHub" })).toBeTruthy();
  cleanup();

  vi.stubGlobal("fetch", () => json({ detail: "this sign-in was not started from your console session. Press Connect GitHub to start again" }, 409));
  show(<GitHubConnected />, "/github/connected?code=abc&state=stolen");
  expect((await screen.findByRole("alert")).textContent).toContain("was not started from your console session");
});

test("a connection made before Muxxy asked to change workflow files offers to reconnect, and a newer one does not", async () => {
  let workflows = false;
  vi.stubGlobal("fetch", (url: string) => (String(url).includes("/v1/repos/reachable") ? json(REACH) : json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave", workflows })));
  show(<GitHubSection />);
  expect(await screen.findByRole("button", { name: "Reconnect GitHub" })).toBeTruthy();
  expect(screen.getByTestId("github-section").textContent).toContain("Before Muxxy pushes such a change, you check it");
  cleanup();

  workflows = true;
  show(<GitHubSection />);
  await screen.findByText("octo-dave");
  expect(screen.queryByRole("button", { name: "Reconnect GitHub" })).toBeNull();
});

test("picking accounts saves them, and the count follows", async () => {
  const sent: string[] = [];
  let owners: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (String(url).includes("/v1/repos/reachable")) return json(REACH);
    if (init?.method === "PUT") {
      sent.push(String(init.body));
      owners = JSON.parse(String(init.body)).owners;
    }
    return json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave", owners });
  });
  show(<GitHubSection />);
  const box = (await screen.findByTestId("github-owners")).querySelector("input:not([type=hidden])") as HTMLElement;
  await waitFor(() => expect(screen.getByTestId("github-owners").textContent).toContain("You can use 15 repos in Muxxy"));
  expect(screen.getByTestId("action-saved").textContent).toBe("Each change saves as you make it.");
  fireEvent.click(box);
  fireEvent.click(await screen.findByRole("option", { name: "octo-dave (3)", hidden: true }));
  await waitFor(() => expect(sent).toEqual(['{"owners":["octo-dave"]}']));
  // The change says it went through: there is no Save button to look for.
  await waitFor(() => expect(screen.getByTestId("action-saved").textContent).toBe("Saved"));
  await waitFor(() => expect(screen.getByTestId("github-owners").textContent).toContain("You can use 3 repos in Muxxy"));
});

test("a failed connect shows beside the button, with no raw message outside Details", async () => {
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? Promise.reject(new TypeError("socket hang up 10.0.0.7")) : json(CONNECTION)));
  show(<GitHubSection />);

  fireEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));

  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("Muxxy could not be reached. Try again.");
  const details = screen.getByText("socket hang up 10.0.0.7");
  expect(details.closest("details")).not.toBeNull();
  expect(screen.getByRole("button", { name: "Connect GitHub" }).hasAttribute("disabled")).toBe(false);
});

// An answer the test gives when it chooses, for a send held back.
function held(): { promise: Promise<Response>; give: (body: unknown, status?: number) => void } {
  let done!: (r: Response) => void;
  const promise = new Promise<Response>((resolve) => (done = resolve));
  return { promise, give: (body, status = 200) => done(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })) };
}

test("Connect GitHub is busy in the same frame as the press, and a refusal shows beside it", async () => {
  const answer = held();
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => (init?.method === "POST" ? answer.promise : json(CONNECTION)));
  show(<GitHubSection />);

  fireEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));
  const busy = screen.getByRole("button", { name: "Connecting…" });
  expect(busy.hasAttribute("disabled")).toBe(true);

  await act(async () => answer.give({ detail: "connecting GitHub is not set up on this deployment" }, 409));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("connecting GitHub is not set up on this deployment");
  expect(screen.getByRole("button", { name: "Connect GitHub" }).hasAttribute("disabled")).toBe(false);
});

test("Disconnect is busy in the same frame as the press until the page shows the result, and a refusal shows beside it", async () => {
  let connection: Record<string, unknown> = { ...CONNECTION, state: "connected", connected: true, login: "octo-dave" };
  let answer = held();
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (String(url).includes("/v1/repos/reachable")) return json(REACH);
    if (init?.method === "DELETE") return answer.promise;
    return json(connection);
  });
  show(<GitHubSection />);

  fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
  expect(screen.getByRole("button", { name: "Disconnecting…" }).hasAttribute("disabled")).toBe(true);
  await act(async () => answer.give({ detail: "the task service did not answer" }, 409));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("the task service did not answer");

  answer = held();
  fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
  expect(screen.getByRole("button", { name: "Disconnecting…" })).toBeTruthy();
  connection = CONNECTION;
  await act(async () => answer.give(CONNECTION));
  expect(await screen.findByRole("button", { name: "Connect GitHub" })).toBeTruthy();
});

test("a disconnect shows as soon as it is answered, though a read of the connection after it fails", async () => {
  let reads = 0;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (String(url).includes("/v1/repos/reachable")) return json(REACH);
    if (init?.method === "DELETE") return json(CONNECTION);
    return reads++ ? json({ detail: "The planner did not answer." }, 400) : json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave" });
  });
  show(<GitHubSection />);

  fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
  expect(await screen.findByRole("button", { name: "Connect GitHub" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Disconnect" })).toBeNull();
  expect(screen.queryByText(/did not answer/)).toBeNull();
});

test("picking accounts is busy in the same frame as the pick, and a refusal shows beside the field", async () => {
  const answer = held();
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (String(url).includes("/v1/repos/reachable")) return json(REACH);
    if (init?.method === "PUT") return answer.promise;
    return json({ ...CONNECTION, state: "connected", connected: true, login: "octo-dave" });
  });
  show(<GitHubSection />);
  const box = (await screen.findByTestId("github-owners")).querySelector("input:not([type=hidden])") as HTMLElement;
  await waitFor(() => expect(screen.getByTestId("github-owners").textContent).toContain("You can use 15 repos in Muxxy"));
  fireEvent.click(box);
  fireEvent.click(await screen.findByRole("option", { name: "acme (12)", hidden: true }));
  expect(screen.getByTestId("action-saved").textContent).toBe("Saving…");

  await act(async () => answer.give({ detail: "acme is not an account this connection reaches" }, 400));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("acme is not an account this connection reaches");
  expect(screen.getByTestId("action-saved").textContent).toBe("Each change saves as you make it.");
});

test("a finish that gets no answer reads the connection before it offers another try, and keeps where to go back to", async () => {
  window.sessionStorage.setItem("mh:github-return-to", "/goals/new?step=3");
  let connection: Record<string, unknown> = CONNECTION;
  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") return Promise.reject(new TypeError("socket hang up"));
    reads.push(String(url));
    return json(connection);
  });
  show(<GitHubConnected />, "/github/connected?code=abc&state=n1");

  const alert = await screen.findByTestId("error-alert");
  expect(reads).toContain("/v1/github/connection");
  expect(alert.textContent).toContain("Muxxy may have made the change anyway");
  expect(alert.textContent).toContain("GitHub is not connected.");
  expect(screen.getByRole("button", { name: "Connect GitHub" })).toBeTruthy();
  expect(window.sessionStorage.getItem("mh:github-return-to")).toBe("/goals/new?step=3");
  cleanup();

  // The service saved it all the same: the page says so, offers no second try, and goes back where the operator was.
  connection = { ...CONNECTION, state: "connected", connected: true, login: "octo-dave" };
  window.sessionStorage.setItem("mh:github-return-to", "/goals/new?step=3");
  show(<GitHubConnected />, "/github/connected?code=abc&state=n1");
  expect((await screen.findByTestId("github-connected")).textContent).toContain("GitHub is connected as octo-dave.");
  expect(screen.queryByRole("button", { name: "Connect GitHub" })).toBeNull();
  await waitFor(() => expect(window.sessionStorage.getItem("mh:github-return-to")).toBeNull());
  fireEvent.click(screen.getByRole("link", { name: "Go back to where you were" }));
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/goals/new?step=3"));
});

test("a finish the service refuses says why and what to do next", async () => {
  vi.stubGlobal("fetch", () => json({ detail: "this sign-in has expired" }, 409));
  show(<GitHubConnected />, "/github/connected?code=abc&state=n1");
  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("this sign-in has expired");
  expect(alert.textContent).toContain("Nothing changed.");
  // The page's own Connect GitHub button is how to try again, so the alert neither repeats it nor offers Reload.
  expect(screen.getByRole("button", { name: "Connect GitHub" })).toBeTruthy();
  expect(alert.textContent).not.toContain("Connect GitHub");
  expect(alert.textContent).not.toContain("Reload to try again");
});

test("a link that holds no connection to finish says Connect GitHub once", async () => {
  show(<GitHubConnected />, "/github/connected");
  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("This link holds no GitHub connection to finish.");
  expect(alert.textContent?.match(/Connect GitHub/g)).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Connect GitHub" })).toBeTruthy();
});

test("a connection that cannot be read keeps the alert's Reload button", async () => {
  vi.stubGlobal("fetch", () => json({ detail: "The planner is restarting. Try again in a minute." }, 503));
  show(<GitHubSection />);
  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("The planner is restarting.");
  expect(within(alert).getByRole("button", { name: "Reload to try again" })).toBeTruthy();
  expect(alert.textContent).not.toContain("Reload the page to try again.");
});
