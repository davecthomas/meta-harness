import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf } from "../../access";
import { theme } from "../../theme";
import { describeAudit } from "./AdminPages";
import { UsersPage } from "./UsersPage";

afterEach(() => vi.unstubAllGlobals());

const USERS = [
  { email: "dave@example.com", role: "admin", status: "active", invited_by: "edge", invited_at: "2026-11-01T10:00:00Z", last_sign_in_at: "2026-11-11T09:00:00Z", invite_sent_at: "2026-11-01T10:05:00Z" },
  { email: "pat@example.com", role: "user", status: "invited", invited_by: "dave@example.com", invited_at: "2026-11-11T10:00:00Z", last_sign_in_at: null, invite_sent_at: null },
];

// Dave and a second admin, so either one's role can change.
const TWO_ADMINS = [...USERS, { email: "sam@example.com", role: "admin", status: "active", invited_by: "dave@example.com", invited_at: "2026-11-02T10:00:00Z", last_sign_in_at: null, invite_sent_at: null }];

function show(users: Record<string, unknown>[] = USERS, at = "/") {
  const asked: { method: string; url: string; body: unknown }[] = [];
  // The domains as the service keeps them: a read after a save answers the saved ones.
  let kept = ["example.com"];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") asked.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    if (url === "/v1/admin/invite-domains" && method === "PUT") kept = (JSON.parse(String(init?.body)) as { domains: string[] }).domains;
    const domains = url === "/v1/admin/invite-domains" ? { domains: kept } : url === "/v1/admin/invite-email" ? { subject: "Hello", body: "Welcome.", shipped: true, saved_by: null, saved_at: null } : null;
    const answer = domains ?? (url === "/v1/me" ? { identity: "dave@example.com", roles: ["operator", "admin"] } : method === "GET" ? { users } : USERS[1]);
    return Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[at]}><UsersPage /></MemoryRouter></MantineProvider>);
  return asked;
}

test("the users list shows each user, and the only admin cannot be changed", async () => {
  show();
  const dave = await screen.findByTestId("user-dave@example.com");
  expect(dave.textContent).toContain("(you)");
  expect(dave.textContent).toContain("The only admin");
  expect((within(dave).getByLabelText("Role of dave@example.com") as HTMLSelectElement).disabled).toBe(true);
  expect((within(dave).getByRole("button", { name: "End access" }) as HTMLButtonElement).disabled).toBe(true);
  const pat = screen.getByTestId("user-pat@example.com");
  expect(pat.textContent).toContain("Invited");
  expect(pat.textContent).toContain("Never");
});

test("an admin invites a user, sets a role, and ends access with a second click", async () => {
  const asked = show();
  await screen.findByTestId("user-pat@example.com");

  fireEvent.change(screen.getByLabelText("Invite a user"), { target: { value: "sam@example.com" } });
  fireEvent.change(screen.getByLabelText("Role"), { target: { value: "admin" } });
  fireEvent.click(screen.getByRole("button", { name: "Invite" }));
  await waitFor(() => expect(asked).toHaveLength(1));
  expect(await screen.findByText(/can sign in now. Send them this email so they know./)).toBeTruthy();
  fireEvent.click(within(await screen.findByTestId("invite-dialog")).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByTestId("invite-dialog")).toBeNull());

  fireEvent.change(screen.getByLabelText("Role of pat@example.com"), { target: { value: "admin" } });
  expect(asked).toHaveLength(1);
  fireEvent.click(await screen.findByRole("button", { name: "Make admin" }));
  await waitFor(() => expect(asked).toHaveLength(2));

  const pat = screen.getByTestId("user-pat@example.com");
  fireEvent.click(within(pat).getByRole("button", { name: "Remove" }));
  expect(asked).toHaveLength(2);
  fireEvent.click(within(pat).getByRole("button", { name: "Confirm: end their access" }));
  await waitFor(() => expect(asked).toHaveLength(3));

  expect(asked).toEqual([
    { method: "POST", url: "/v1/admin/users", body: { email: "sam@example.com", role: "admin" } },
    { method: "PATCH", url: "/v1/admin/users/pat%40example.com", body: { role: "admin" } },
    { method: "DELETE", url: "/v1/admin/users/pat%40example.com", body: null },
  ]);
});

test("an invited row says Not sent yet until a send is recorded, then when", async () => {
  show([USERS[0], USERS[1], { ...USERS[1], email: "sue@example.com", invite_sent_at: "2026-11-12T10:00:00Z" }]);
  const pat = await screen.findByTestId("user-pat@example.com");
  expect(pat.textContent).toContain("Not sent yet");
  const sue = screen.getByTestId("user-sue@example.com");
  expect(sue.textContent).not.toContain("Not sent yet");
  expect(sue.textContent).toContain("Sent ");
});

test("?invite= opens the invite dialog for an invited person, and for no one else", async () => {
  show(USERS, "/?invite=pat%40example.com");
  expect(await screen.findByTestId("invite-dialog")).toBeTruthy();
  expect(screen.queryByText(/can sign in now/)).toBeNull();
});

test("?invite= for someone who has signed in opens nothing", async () => {
  show(USERS, "/?invite=dave%40example.com");
  await screen.findByTestId("user-pat@example.com");
  expect(screen.queryByTestId("invite-dialog")).toBeNull();
});

test("cancelling the Admin confirmation sends nothing and keeps the old role", async () => {
  const asked = show();
  await screen.findByTestId("user-pat@example.com");
  const select = screen.getByLabelText("Role of pat@example.com") as HTMLSelectElement;
  fireEvent.change(select, { target: { value: "admin" } });
  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Make admin" })).toBeNull());
  expect(asked).toHaveLength(0);
  expect(select.value).toBe("user");
});

test("picking Regular user for an admin asks first, and Cancel sends nothing and keeps Admin", async () => {
  const asked = show(TWO_ADMINS);
  await screen.findByTestId("user-sam@example.com");
  const select = screen.getByLabelText("Role of sam@example.com") as HTMLSelectElement;
  fireEvent.change(select, { target: { value: "user" } });
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("Make this user a regular user?");
  expect(dialog.textContent).toContain("sam@example.com will no longer be able to change the configuration");
  // An admin works on Muxxy's own repo too, and that work ends with the role.
  expect(dialog.textContent).toContain("Muxxy pauses their goals on its own repo, cancels their tasks there and closes their open pull requests there.");
  expect(asked).toHaveLength(0);
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Make regular user" })).toBeNull());
  expect(asked).toHaveLength(0);
  expect(select.value).toBe("admin");
});

test("the dialog's button makes the admin a regular user", async () => {
  const asked = show(TWO_ADMINS);
  await screen.findByTestId("user-sam@example.com");
  fireEvent.change(screen.getByLabelText("Role of sam@example.com"), { target: { value: "user" } });
  fireEvent.click(await screen.findByRole("button", { name: "Make regular user" }));
  await waitFor(() => expect(asked).toEqual([{ method: "PATCH", url: "/v1/admin/users/sam%40example.com", body: { role: "user" } }]));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Make regular user" })).toBeNull());
});

test("a sysadmin makes a user a Muxxy dev, and the dialog says what they may then do", async () => {
  const asked = show();
  await screen.findByTestId("user-pat@example.com");
  fireEvent.change(screen.getByLabelText("Role of pat@example.com"), { target: { value: "muxxy_dev" } });
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("Make this user a Muxxy dev?");
  expect(dialog.textContent).toContain("start goals that change Muxxy's own code");
  fireEvent.click(within(dialog).getByRole("button", { name: "Make Muxxy dev" }));
  await waitFor(() => expect(asked).toEqual([{ method: "PATCH", url: "/v1/admin/users/pat%40example.com", body: { role: "muxxy_dev" } }]));
});

test("before a Muxxy dev becomes a regular user, the dialog says what ends on Muxxy's repo and that their issues wait", async () => {
  show([USERS[0], { ...USERS[1], role: "muxxy_dev" }]);
  await screen.findByTestId("user-pat@example.com");
  expect((screen.getByLabelText("Role of pat@example.com") as HTMLSelectElement).value).toBe("muxxy_dev");
  fireEvent.change(screen.getByLabelText("Role of pat@example.com"), { target: { value: "user" } });
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("Muxxy pauses their goals on that repo, cancels their tasks there and closes their open pull requests there.");
  expect(dialog.textContent).toContain("will wait for a Muxxy dev to read them");
  expect(dialog.textContent).toContain("Their trust starts over.");
});

test("an admin who becomes a Muxxy dev keeps their work on Muxxy's repo, so the dialog says nothing ends", async () => {
  show(TWO_ADMINS);
  await screen.findByTestId("user-sam@example.com");
  fireEvent.change(screen.getByLabelText("Role of sam@example.com"), { target: { value: "muxxy_dev" } });
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("They can still start goals that change Muxxy's own code");
  expect(dialog.textContent).not.toContain("Muxxy pauses");
});

test("an admin who makes themselves a regular user is told they lose this page", async () => {
  show(TWO_ADMINS);
  await screen.findByTestId("user-sam@example.com");
  fireEvent.change(screen.getByLabelText("Role of dave@example.com"), { target: { value: "user" } });
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("You will no longer be able to change the configuration");
  expect(dialog.textContent).toContain("Muxxy pauses your goals on its own repo, cancels your tasks there and closes your open pull requests there.");
  expect(dialog.textContent).toContain("You lose this page");
});

test("each change to a user reads plainly in the audit", () => {
  const event = (event_type: string, payload: Record<string, unknown>) => ({ event_type, payload }) as Parameters<typeof describeAudit>[0];
  expect(describeAudit(event("user_invited", { email: "pat@example.com", role: "user" }))).toBe("Invited pat@example.com as a regular user");
  expect(describeAudit(event("user_role_changed", { email: "pat@example.com", to: "admin" }))).toBe("Made pat@example.com an admin");
  expect(describeAudit(event("user_invited", { email: "pat@example.com", role: "muxxy_dev" }))).toBe("Invited pat@example.com as a Muxxy dev");
  expect(describeAudit(event("user_role_changed", { email: "pat@example.com", to: "muxxy_dev" }))).toBe("Made pat@example.com a Muxxy dev");
  expect(describeAudit(event("user_deprovisioned", { email: "pat@example.com" }))).toBe("Ended pat@example.com's access");
  const change = { email: "pat@example.com", change: "https://github.com/acme/muxxy/pull/9" };
  expect(describeAudit(event("trust_change_marked_reverted", change))).toBe("Marked a merged change of pat@example.com's as reverted: https://github.com/acme/muxxy/pull/9");
  expect(describeAudit(event("trust_mark_removed", change))).toBe("Removed the reverted mark from a change of pat@example.com's: https://github.com/acme/muxxy/pull/9");
  expect(describeAudit(event("trust_started_over", { email: "pat@example.com" }))).toBe("Started pat@example.com's trust record over");
});

test("each user also shows as a card with every column and every row button", async () => {
  show();
  const pat = await screen.findByTestId("card-user-pat@example.com");
  expect(within(pat).getByText("pat@example.com")).toBeTruthy();
  for (const label of ["Role", "Status", "Invited by", "Last sign-in"]) expect(within(pat).getByText(label)).toBeTruthy();
  expect(within(pat).getByText("Invited")).toBeTruthy();
  expect(within(pat).getByText("Never")).toBeTruthy();
  expect(within(pat).getByText(/dave@example.com,/)).toBeTruthy();
  expect(within(pat).getByLabelText("Role of pat@example.com (card)")).toBeTruthy();
  expect(within(pat).getByRole("button", { name: "Email invite" })).toBeTruthy();
  expect(within(pat).getByRole("button", { name: "Remove" })).toBeTruthy();
  const dave = screen.getByTestId("card-user-dave@example.com");
  expect(dave.textContent).toContain("(you)");
  expect(within(dave).getByRole("button", { name: "End access" })).toBeTruthy();
});

// Every send on the page waits for `answer`, so a test sees the control while the send is out.
function held() {
  const users = [
    ...USERS,
    { email: "sam@example.com", role: "admin", status: "active", invited_by: "dave@example.com", invited_at: "2026-11-02T10:00:00Z", last_sign_in_at: null },
    { email: "gone@example.com", role: "user", status: "deprovisioned", invited_by: "dave@example.com", invited_at: "2026-11-03T10:00:00Z", last_sign_in_at: null },
  ];
  const sends: ((status: number, body: unknown) => void)[] = [];
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if ((init?.method ?? "GET") !== "GET") return new Promise<Response>((resolve) => sends.push((status, body) => resolve(json(body, status))));
    if (url === "/v1/admin/invite-domains") return Promise.resolve(json({ domains: ["example.com"] }));
    if (url === "/v1/me") return Promise.resolve(json({ identity: "dave@example.com" }));
    return Promise.resolve(json({ users }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><UsersPage /></MemoryRouter></MantineProvider>);
  return sends;
}

// Whether the failure sits beside the control: in the same small part of the page.
function beside(control: HTMLElement, failed: HTMLElement): boolean {
  for (let at = control.parentElement, up = 0; at && up < 5; at = at.parentElement, up++) if (at.contains(failed)) return true;
  return false;
}

const CONTROLS: [string, () => Promise<HTMLElement>][] = [
  ["Invite", async () => {
    fireEvent.change(screen.getByLabelText("Invite a user"), { target: { value: "new@example.com" } });
    const button = screen.getByRole("button", { name: "Invite" });
    fireEvent.click(button);
    return button;
  }],
  ["Invite again", async () => {
    const button = within(screen.getByTestId("user-gone@example.com")).getByRole("button", { name: "Invite again" });
    fireEvent.click(button);
    return button;
  }],
  ["Confirm: end their access", async () => {
    const row = screen.getByTestId("user-pat@example.com");
    fireEvent.click(within(row).getByRole("button", { name: "Remove" }));
    const button = within(row).getByRole("button", { name: "Confirm: end their access" });
    fireEvent.click(button);
    return button;
  }],
  ["Make regular user", async () => {
    fireEvent.change(within(screen.getByTestId("user-sam@example.com")).getByLabelText("Role of sam@example.com"), { target: { value: "user" } });
    const button = await screen.findByRole("button", { name: "Make regular user" });
    fireEvent.click(button);
    return button;
  }],
  ["Make admin", async () => {
    fireEvent.change(within(screen.getByTestId("user-pat@example.com")).getByLabelText("Role of pat@example.com"), { target: { value: "admin" } });
    const button = await screen.findByRole("button", { name: "Make admin" });
    fireEvent.click(button);
    return button;
  }],
];

test.each(CONTROLS)("%s is busy from the press, and a refusal shows beside it", async (_name, press) => {
  const sends = held();
  await screen.findByTestId("user-gone@example.com");
  const control = await press();
  // The same frame as the press: no answer has come.
  expect(control.getAttribute("aria-busy")).toBe("true");
  expect(sends).toHaveLength(1);
  sends[0](409, { detail: "Muxxy turned it down." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("Muxxy turned it down. Nothing changed.");
  expect(beside(control, failed)).toBe(true);
  await waitFor(() => expect(control.getAttribute("aria-busy")).toBeNull());
});

const WORDS = { subject: "{inviter} invited you to Muxxy", body: "## Welcome\n\nSign in at {link}.\n", shipped: true, saved_by: null, saved_at: null };

test("a sysadmin sees the tabs Users, Invites and User activity, and Invites shows the domains", async () => {
  show();
  const stubbed = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => (url === "/v1/admin/invite-email" ? Promise.resolve(new Response(JSON.stringify(WORDS), { status: 200, headers: { "Content-Type": "application/json" } })) : stubbed(url, init)));
  await screen.findByTestId("user-pat@example.com");
  expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Users", "Invites", "User activity"]);
  fireEvent.click(screen.getByRole("tab", { name: "Invites" }));
  expect(await screen.findByLabelText("Only allow invites to these email domains")).toBeTruthy();
});

test("one who reads only invites sees the Invites tab alone, read only, and no request goes for the users", async () => {
  const urls: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    urls.push(url);
    const answer = url === "/v1/admin/invite-domains" ? { domains: ["example.com"] } : url === "/v1/admin/invite-email" ? WORDS : {};
    return Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <AccessProvider value={accessOf({ roles: ["operator"], areas: { invites: "read" } })}>
          <UsersPage />
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findByTestId("read-only")).textContent).toBe("Read only. Only an admin can change this");
  expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Invites"]);
  await screen.findByLabelText("Only allow invites to these email domains");
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  expect(urls.some((u) => u.startsWith("/v1/admin/users"))).toBe(false);
});
