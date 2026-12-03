import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { describeAudit } from "./AdminPages";
import { UsersPage } from "./UsersPage";

afterEach(() => vi.unstubAllGlobals());

const USERS = [
  { email: "dave@example.com", role: "admin", status: "active", invited_by: "edge", invited_at: "2026-11-01T10:00:00Z", last_sign_in_at: "2026-11-11T09:00:00Z" },
  { email: "pat@example.com", role: "user", status: "invited", invited_by: "dave@example.com", invited_at: "2026-11-11T10:00:00Z", last_sign_in_at: null },
];

function show() {
  const asked: { method: string; url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") asked.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    const domains = url === "/v1/admin/invite-domains" ? { domains: method === "GET" ? ["example.com"] : (JSON.parse(String(init?.body)) as { domains: string[] }).domains } : null;
    const answer = domains ?? (url === "/v1/me" ? { identity: "dave@example.com", roles: ["operator", "admin"] } : method === "GET" ? { users: USERS } : USERS[1]);
    return Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><UsersPage /></MemoryRouter></MantineProvider>);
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

test("each change to a user reads plainly in the audit", () => {
  const event = (event_type: string, payload: Record<string, unknown>) => ({ event_type, payload }) as Parameters<typeof describeAudit>[0];
  expect(describeAudit(event("user_invited", { email: "pat@example.com", role: "user" }))).toBe("Invited pat@example.com as a regular user");
  expect(describeAudit(event("user_role_changed", { email: "pat@example.com", to: "admin" }))).toBe("Made pat@example.com an admin");
  expect(describeAudit(event("user_deprovisioned", { email: "pat@example.com" }))).toBe("Ended pat@example.com's access");
});

test("an admin sets the domains an invite may go to, and Save waits for a change", async () => {
  const asked = show();
  const field = (await screen.findByLabelText("Only allow invites to these email domains")) as HTMLInputElement;
  await waitFor(() => expect(field.value).toBe("example.com"));
  const save = screen.getByRole("button", { name: "Save" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  fireEvent.change(field, { target: { value: "example.com, @Partner.org" } });
  expect(save.disabled).toBe(false);
  fireEvent.click(save);
  await waitFor(() => expect(asked).toContainEqual({ method: "PUT", url: "/v1/admin/invite-domains", body: { domains: ["example.com", "partner.org"] } }));
  await waitFor(() => expect(field.value).toBe("example.com, partner.org"));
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
