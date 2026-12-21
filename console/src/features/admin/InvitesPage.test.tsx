import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf, type Level } from "../../access";
import { theme } from "../../theme";
import { InvitesPage } from "./InvitesPage";

afterEach(() => vi.unstubAllGlobals());

const WORDS = { subject: "{inviter} invited you to Muxxy", body: "## Welcome\n\nSign in at {link}.\n", shipped: true, saved_by: null, saved_at: null };
const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

// The page over a fake planner, for one whose level for invites is `level`. sent: each change sent, by method,
// address and body. The domains are kept as the planner keeps them: a read after a save answers the saved ones.
function show(level: Level = "change", answer: (url: string, init?: RequestInit) => Promise<Response> | null = () => null) {
  const sent: { method: string; url: string; body: unknown }[] = [];
  let kept = ["example.com"];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") sent.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    const given = answer(url, init);
    if (given) return given;
    if (url === "/v1/admin/invite-domains" && method === "PUT") kept = (JSON.parse(String(init?.body)) as { domains: string[] }).domains;
    if (url === "/v1/admin/invite-domains") return json({ domains: kept });
    if (url === "/v1/admin/invite-email") return json(WORDS);
    return json({});
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <AccessProvider value={accessOf({ roles: ["operator"], areas: { invites: level } })}>
          <InvitesPage />
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
  return sent;
}

test("a sysadmin sets the domains an invite may go to, and Save waits for a change", async () => {
  const sent = show();
  const field = (await screen.findByLabelText("Only allow invites to these email domains")) as HTMLInputElement;
  await waitFor(() => expect(field.value).toBe("example.com"));
  const save = screen.getAllByRole("button", { name: "Save" })[0] as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  fireEvent.change(field, { target: { value: "example.com, @Partner.org" } });
  expect(save.disabled).toBe(false);
  fireEvent.click(save);
  await waitFor(() => expect(sent).toContainEqual({ method: "PUT", url: "/v1/admin/invite-domains", body: { domains: ["example.com", "partner.org"] } }));
  await waitFor(() => expect(field.value).toBe("example.com, partner.org"));
});

test("the domains a save answers stay in the field, though a read of them after the save fails", async () => {
  let reads = 0;
  show("change", (url, init) => {
    if (url !== "/v1/admin/invite-domains") return null;
    if (init?.method === "PUT") return json({ domains: (JSON.parse(String(init.body)) as { domains: string[] }).domains });
    return reads++ ? json({ detail: "The planner did not answer." }, 400) : json({ domains: ["example.com"] });
  });
  const field = (await screen.findByLabelText("Only allow invites to these email domains")) as HTMLInputElement;
  await waitFor(() => expect(field.value).toBe("example.com"));
  fireEvent.change(field, { target: { value: "example.com, partner.org" } });
  const save = screen.getAllByRole("button", { name: "Save" })[0] as HTMLButtonElement;
  fireEvent.click(save);
  expect(save.getAttribute("aria-busy")).toBe("true");
  await waitFor(() => expect(save.getAttribute("aria-busy")).toBeNull());
  expect(field.value).toBe("example.com, partner.org");
  expect(save.disabled).toBe(true);
  expect(screen.queryByText(/did not answer/)).toBeNull();
});

test("Save of the domains is busy from the press, and a refusal shows beside it", async () => {
  const held: ((status: number, body: unknown) => void)[] = [];
  show("change", (_url, init) =>
    init?.method === "PUT" ? new Promise<Response>((resolve) => held.push((status, body) => resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })))) : null,
  );
  const field = (await screen.findByLabelText("Only allow invites to these email domains")) as HTMLInputElement;
  await waitFor(() => expect(field.value).toBe("example.com"));
  fireEvent.change(field, { target: { value: "example.com, partner.org" } });
  const save = screen.getAllByRole("button", { name: "Save" })[0];
  fireEvent.click(save);
  expect(save.getAttribute("aria-busy")).toBe("true");
  expect(held).toHaveLength(1);
  held[0](409, { detail: "Muxxy turned it down." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("Muxxy turned it down. Nothing changed.");
  await waitFor(() => expect(save.getAttribute("aria-busy")).toBeNull());
});

// A user and a Muxxy dev read who may be invited and what the invite says (the access table's invites area).
test("one who only reads invites sees the domains and the email, and nothing that changes them", async () => {
  const sent = show("read");
  expect((await screen.findByTestId("read-only")).textContent).toBe("Read only. Only an admin can change this");
  const field = (await screen.findByLabelText("Only allow invites to these email domains")) as HTMLInputElement;
  await waitFor(() => expect(field.value).toBe("example.com"));
  expect(field.readOnly).toBe(true);
  const body = (await screen.findByLabelText("Text of the email")) as HTMLTextAreaElement;
  expect(body.value).toBe(WORDS.body);
  expect(body.readOnly).toBe(true);
  expect((screen.getByLabelText("Subject") as HTMLInputElement).readOnly).toBe(true);
  expect(screen.getByTitle("The invite email")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Use Muxxy's own text" })).toBeNull();
  fireEvent.submit(field.closest("form")!);
  expect(sent).toEqual([]);
});
