import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { theme } from "../../theme";
import { InviteDialog, InviteEmailEditor, copyInvite, fill, inviteDraft, inviteHtml, inviteText, markdownToEmail, type Invite, type InviteWords } from "./InviteEmail";

retries.baseMs = 0;
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const INVITE: Invite = { inviter: "dave@example.com", email: "pat@example.com", link: "https://console.example" };
const WORDS: InviteWords = {
  subject: "{inviter} invited you to Muxxy",
  body: "## {inviter} invited you to Muxxy\n\nYou state a goal.\n\n**After you sign in, open Settings:**\n\n1. **Connect GitHub.** So your goals work in your repos.\n2. **Add a model key.** Your keys pay.\n\nQuestions? [Write to us](mailto:help@example.com).\n",
  shipped: true,
  saved_by: null,
  saved_at: null,
};

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

test("the names in braces are filled in for each invite", () => {
  expect(fill("{inviter} asks {email} to open {link}. {other} stays.", INVITE)).toBe("dave@example.com asks pat@example.com to open https://console.example. {other} stays.");
});

test("Markdown becomes an email's HTML: a heading, bold, a numbered list and a link, each with its own style", () => {
  const html = markdownToEmail(WORDS.body);
  expect(html).toContain("{inviter} invited you to Muxxy</p>");
  expect(html).toContain("<strong>After you sign in, open Settings:</strong>");
  expect(html).toMatch(/border-radius:13px[^>]*>1<\/div>/);
  expect(html).toMatch(/border-radius:13px[^>]*>2<\/div>/);
  expect(html).toContain('<a href="mailto:help@example.com"');
  // What mail programs keep: inline styles, no style sheet, no script, no class.
  expect(html).not.toMatch(/<style|<script|class=/);
});

test("nothing typed is read as markup, and a link that would run something stays as text", () => {
  const html = markdownToEmail('<img src=x onerror="alert(1)">\n\n[press](javascript:alert(1))');
  expect(html).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;");
  expect(html).not.toContain("<img src=x");
  expect(html).not.toContain('href="javascript');
});

test("the email is the sysadmin's words between a fixed header and a fixed sign-in button", () => {
  const html = inviteHtml(WORDS, INVITE);
  expect(html).toContain('src="https://console.example/icon-192.png"');
  expect(html).toContain(">Muxxy</td>");
  expect(html).toContain("dave@example.com invited you to Muxxy");
  expect(html).toContain('<a href="https://console.example"');
  expect(html).toContain("Sign in to Muxxy");
  expect(html).toContain("Use your Google account, pat@example.com.");
  const text = inviteText(WORDS, INVITE);
  expect(text).toContain("dave@example.com invited you to Muxxy");
  expect(text).toContain("1. Connect GitHub. So your goals work in your repos.");
  expect(text).toContain("Sign in at https://console.example with your Google account, pat@example.com.");
  expect(text).not.toMatch(/\*\*|##/);
});

test("the draft is addressed and titled with the saved subject, and carries no body: the formatted email is pasted", () => {
  expect(inviteDraft("pat+x@example.com", "Hi there")).toBe("mailto:pat%2Bx%40example.com?subject=Hi%20there");
});

test("the email is copied as formatted text with plain text beside it", async () => {
  const wrote: Record<string, string>[] = [];
  class Item {
    constructor(public parts: Record<string, Blob>) {}
  }
  vi.stubGlobal("ClipboardItem", Item);
  vi.stubGlobal("navigator", {
    clipboard: {
      write: async (items: Item[]) => {
        wrote.push(Object.fromEntries(Object.entries(items[0].parts).map(([type, blob]) => [type, `${blob.type}, ${blob.size} bytes`])));
      },
    },
  });
  await copyInvite("<b>hi</b>", "hi");
  // The test browser's Blob cannot be read back: its type and size say what was put there.
  expect(wrote).toEqual([{ "text/html": "text/html, 9 bytes", "text/plain": "text/plain, 2 bytes" }]);
});

test("the dialog shows the saved email, and a browser that refuses the clipboard says what to do", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(json(WORDS)));
  vi.stubGlobal("navigator", {});
  render(<MantineProvider theme={theme}><InviteDialog email="pat@example.com" by="dave@example.com" onClose={() => undefined} /></MantineProvider>);
  const frame = await screen.findByTitle("The invite email");
  expect(frame.getAttribute("srcdoc")).toContain("dave@example.com invited you to Muxxy");
  fireEvent.click(screen.getByRole("button", { name: "Copy the email and open a draft" }));
  await waitFor(() => expect(screen.getByTestId("invite-error").textContent).toContain("Select the email below, copy it, and paste it into a new message to pat@example.com."));
});

test("the sysadmin edits the text, sees the email change as they type, and saves it", async () => {
  const asked: { method: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method === "GET") return Promise.resolve(json(WORDS));
    const sent = init?.body ? JSON.parse(String(init.body)) : null;
    asked.push({ method, body: sent });
    return Promise.resolve(json(method === "PUT" ? { ...sent, shipped: false, saved_by: "dave@example.com", saved_at: "2026-11-29T16:00:00Z" } : WORDS));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><InviteEmailEditor /></MemoryRouter></MantineProvider>);

  const body = (await screen.findByLabelText("Text of the email")) as HTMLTextAreaElement;
  expect(body.value).toBe(WORDS.body);
  expect(screen.getByTestId("invite-email-source").textContent).toBe("This is the text Muxxy came with.");
  const save = screen.getByRole("button", { name: "Save" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);

  fireEvent.change(body, { target: { value: "## Welcome\n\nGlad you are here, {email}." } });
  // The preview is the email as it will arrive, with the example names filled in.
  const preview = screen.getByTitle("The invite email").getAttribute("srcdoc") ?? "";
  expect(preview).toContain("Welcome</p>");
  expect(preview).toContain("Glad you are here, new.person@example.com.");
  expect(preview).toContain("Sign in to Muxxy");

  fireEvent.click(save);
  await waitFor(() => expect(asked).toEqual([{ method: "PUT", body: { subject: WORDS.subject, body: "## Welcome\n\nGlad you are here, {email}." } }]));
  expect((await screen.findByTestId("invite-email-saved")).textContent).toBe("Saved. The next invite uses this text.");
  expect(screen.getByTestId("invite-email-source").textContent).toContain("Last saved by dave@example.com");

  // Back to the text Muxxy came with, in one press.
  fireEvent.click(screen.getByRole("button", { name: "Use Muxxy's own text" }));
  await waitFor(() => expect(asked.at(-1)?.method).toBe("DELETE"));
  await waitFor(() => expect((screen.getByLabelText("Text of the email") as HTMLTextAreaElement).value).toBe(WORDS.body));
});

test("a text the planner refuses stays in the box with the reason and what to press", async () => {
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    Promise.resolve((init?.method ?? "GET") === "GET" ? json(WORDS) : json({ detail: "{invitor} is not a name Muxxy fills in. Use {inviter}, {email}, {link}, or take the braces out" }, 422)),
  );
  render(<MantineProvider theme={theme}><MemoryRouter><InviteEmailEditor /></MemoryRouter></MantineProvider>);
  const body = (await screen.findByLabelText("Text of the email")) as HTMLTextAreaElement;
  fireEvent.change(body, { target: { value: "Hello from {invitor}" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText(/\{invitor\} is not a name Muxxy fills in.*Fix it and press Save again\./)).toBeTruthy();
  expect(body.value).toBe("Hello from {invitor}");
});
