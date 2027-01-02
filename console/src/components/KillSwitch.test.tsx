import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forget, KillSwitchBanner, KillSwitchButton, read } from "./KillSwitch";
import { changed } from "../data";
import { fakeTime, pass } from "../testClock";
import { theme } from "../theme";
import { AccessProvider, accessOf } from "../access";

// The kill switch is on every page: an admin can stop everything from the header, and while it is on a
// banner says so, with who did it and why, and the way back.

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

const OFF = { engaged: false, draining: false, changed_by: "migration", reason: "starts off", changed_at: "2026-11-08T10:16:00Z" };

function fakeSwitch(start: object) {
  let state = { ...OFF, ...start };
  const posted: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/kill-switch" && init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      posted.push(body);
      state = { ...state, engaged: body.engaged ?? body.mode === "stop", draining: body.mode === "drain", changed_by: "dave", reason: body.reason };
    }
    return respond(state);
  });
  return posted;
}

function show(admin: boolean) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <AccessProvider value={accessOf({ roles: admin ? ["admin"] : [] })}>
          {admin && <KillSwitchButton />}
          <KillSwitchBanner />
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("while the switch is off an admin sees Stop everything, which asks first and then stops, and the banner shows", async () => {
  const posted = fakeSwitch({ running: 2 });
  show(true);

  fireEvent.click(await screen.findByRole("button", { name: "Stop everything" }));
  expect(await screen.findByText("Stop everything?")).toBeTruthy();
  expect(posted).toEqual([]);
  expect(screen.queryByTestId("kill-switch-banner")).toBeNull();

  fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "runaway spend" } });
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop everything" }));

  expect((await screen.findByTestId("kill-switch-banner")).textContent).toContain("Kill switch is on: nothing runs");
  expect(screen.getByTestId("kill-switch-banner").textContent).toMatch(/runaway spend/i);
  expect(posted).toEqual([{ engaged: true, reason: "runaway spend" }]);
  expect(screen.getByRole("button", { name: "Lift kill switch" })).toBeTruthy();
});

test("with nothing running there is nothing to stop, so Stop everything is not shown", async () => {
  fakeSwitch({ running: 0 });
  show(true);

  await screen.findByText((_, el) => el?.tagName === "BODY");
  await new Promise((r) => setTimeout(r, 0));
  expect(screen.queryByRole("button", { name: "Stop everything" })).toBeNull();
});

test("a task that starts or ends changes what the switch offers, with no timer", async () => {
  fakeTime();
  const shown = { ...OFF, running: 0 };
  const read = vi.fn(() => respond({ ...shown }));
  vi.stubGlobal("fetch", read);
  show(true);
  await pass(3_600_000);
  expect(screen.queryByRole("button", { name: "Stop everything" })).toBeNull();
  expect(read).toHaveBeenCalledTimes(1);
  // The scheduler gave a task its area, which it tells every console (sandboxes_changed).
  shown.running = 1;
  await act(() => changed({ kinds: ["sandboxes"] }));
  expect(screen.getByRole("button", { name: "Stop everything" })).toBeTruthy();
  shown.running = 0;
  await act(() => changed({ kinds: ["sandboxes"] }));
  expect(screen.queryByRole("button", { name: "Stop everything" })).toBeNull();
  expect(read).toHaveBeenCalledTimes(3);
});

test("while the switch is on, Lift kill switch is shown whatever is running", async () => {
  fakeSwitch({ engaged: true, running: 0, reason: "runaway spend" });
  show(true);

  expect(await screen.findByRole("button", { name: "Lift kill switch" })).toBeTruthy();
});

test("an admin lifts the switch from the banner", async () => {
  const posted = fakeSwitch({ engaged: true, changed_by: "dave", reason: "runaway spend" });
  show(true);

  fireEvent.click(await screen.findByRole("button", { name: "Lift the kill switch" }));
  expect(await screen.findByText(/Queued tasks start again/)).toBeTruthy();
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Lift the kill switch" }));

  expect(await screen.findByRole("button", { name: "Stop everything" })).toBeTruthy();
  expect(screen.queryByTestId("kill-switch-banner")).toBeNull();
  expect(posted).toEqual([{ engaged: false, reason: "lifted" }]);
});

test("someone who is not an admin sees the banner, with who can lift it, and no control", async () => {
  fakeSwitch({ engaged: true, changed_by: "dave", reason: "runaway spend" });
  show(false);

  expect((await screen.findByTestId("kill-switch-banner")).textContent).toContain("An admin can lift it");
  expect(screen.queryByRole("button")).toBeNull();
});

test("a drain shows its own banner, and ending it by hand says to check for a running deploy first", async () => {
  const posted = fakeSwitch({ draining: true, changed_by: "deploy", reason: "a deploy replaces the main server" });
  show(true);

  expect((await screen.findByTestId("kill-switch-banner")).textContent).toContain("A deploy is in progress");
  fireEvent.click(screen.getByRole("button", { name: "Let tasks start again" }));
  expect(await screen.findByText(/^While a deploy replaces the main server, no new task starts\..* only if no deploy is running/)).toBeTruthy();
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Let tasks start again" }));
  await screen.findByRole("button", { name: "Stop everything" });
  expect(posted).toEqual([{ mode: "off", reason: "let tasks start again from the console" }]);
});

test("a reading that could not be refreshed says so on the banner", async () => {
  let fail = false;
  vi.stubGlobal("fetch", () =>
    fail ? Promise.reject(new TypeError("Failed to fetch")) : respond({ ...OFF, engaged: true, changed_by: "dave", reason: "incident" }),
  );
  show(true);
  await screen.findByTestId("kill-switch-banner");
  expect(screen.queryByTestId("kill-switch-stale")).toBeNull();

  fail = true;
  read();
  const stale = await screen.findByTestId("kill-switch-stale");
  expect(stale.textContent).toContain("could not read this again");
  expect(stale.textContent).toContain("it may have changed");
});

test("a kill switch that cannot be read says so with a button that reads it again now", async () => {
  let fails = true;
  vi.stubGlobal("fetch", () => (fails ? Promise.reject(new TypeError("Failed to fetch")) : respond({ ...OFF, engaged: true, changed_by: "dave", reason: "incident" })));
  show(false);
  const again = await screen.findByRole("button", { name: "Try again" });
  fails = false;
  fireEvent.click(again);
  expect((await screen.findByTestId("kill-switch-banner")).textContent).toContain("Kill switch is on: nothing runs");
  expect(screen.queryByText("Could not read the kill switch")).toBeNull();
});

test("an admin can still stop everything when the switch cannot be read at all, and the banner then shows the answer", async () => {
  // The read fails when the services are unwell, which is when a stop may be needed most.
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    init?.method === "POST" ? respond({ ...OFF, engaged: true, changed_by: "dave", reason: "incident" }) : Promise.reject(new TypeError("Failed to fetch")),
  );
  show(true);
  fireEvent.click(await screen.findByRole("button", { name: "Stop everything" }));
  expect(await screen.findByText("Could not read the kill switch")).toBeTruthy();
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop everything" }));
  expect((await screen.findByTestId("kill-switch-banner")).textContent).toContain("Kill switch is on: nothing runs");
});

test("the switch shows its new state as soon as the change is answered, before any read", async () => {
  let reads = 0;
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    if (init?.method === "POST") return respond({ ...OFF, engaged: true, changed_by: "dave", reason: "runaway spend", running: 2 });
    // Every read after the first is held: the banner does not wait for one.
    return reads++ ? new Promise<Response>(() => undefined) : respond({ ...OFF, running: 2 });
  });
  show(true);
  fireEvent.click(await screen.findByRole("button", { name: "Stop everything" }));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop everything" }));
  expect((await screen.findByTestId("kill-switch-banner")).textContent).toContain("Kill switch is on: nothing runs");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(reads).toBe(1);
});

test("the dialog's button is busy from the press until the answer, and a refusal shows beside it", async () => {
  let answer!: (response: Response) => void;
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    init?.method === "POST" ? new Promise<Response>((done) => (answer = done)) : respond({ ...OFF, running: 2 }),
  );
  show(true);
  fireEvent.click(await screen.findByRole("button", { name: "Stop everything" }));
  const dialog = await screen.findByRole("dialog");
  const confirm = within(dialog).getByRole("button", { name: "Stop everything" });

  fireEvent.click(confirm);
  // In the same frame as the press, before any answer.
  expect(confirm.getAttribute("aria-busy")).toBe("true");

  await act(async () => answer(new Response(JSON.stringify({ detail: "The scheduler is restarting." }), { status: 409 })));
  const failed = await within(dialog).findByTestId("action-failed");
  expect(failed.textContent).toContain("The scheduler is restarting.");
  expect(failed.textContent).toContain("Nothing changed.");
  expect(confirm.getAttribute("aria-busy")).toBeNull();
  expect(screen.getByRole("dialog")).toBeTruthy();
});
