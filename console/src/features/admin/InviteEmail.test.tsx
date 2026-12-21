import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { theme } from "../../theme";
import { InviteDialog, InviteEmailEditor, aroundButton, fill, firstName, gmailDraft, inviteDraft, inviteHtml, inviteText, markdownToEmail, type Invite, type InviteWords } from "./InviteEmail";

retries.baseMs = 0;
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const INVITE: Invite = { inviter: "dave@example.com", "inviter-firstname": "Dave", email: "pat@example.com", link: "https://console.example" };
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
  expect(html).toContain('src="https://console.example/logo-44.png"');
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

test("the email signs off with the inviter's first name, under the Sign in button, with the tagline under the logo", () => {
  const words: InviteWords = { subject: "Hi", body: "## Welcome\n\n{button}\n\nHappy building!\n-{inviter-firstname}\n" };
  const html = inviteHtml(words, INVITE);
  // The tagline is in the fixed header, straight under the logo and the name, before any of the text.
  const tagline = html.indexOf("The Open Meta-Harness for Converting Ideas to Deployed Code, at Scale");
  expect(tagline).toBeGreaterThan(html.indexOf(">Muxxy</td>"));
  expect(tagline).toBeLessThan(html.indexOf("Welcome"));
  expect(html).toMatch(/padding:2px 32px 0 32px[^>]*>The Open Meta-Harness/);
  // The sign-off comes after the button, and the line that placed the button is not shown.
  expect(html.indexOf("Happy building!<br>-Dave")).toBeGreaterThan(html.indexOf("Sign in to Muxxy"));
  expect(html).not.toContain("{button}");
  expect(inviteText(words, INVITE)).toBe("Welcome\n\nSign in at https://console.example with your Google account, pat@example.com.\n\nHappy building!\n-Dave");
  // With no line for the button, it follows all of the text, as it always did.
  expect(aroundButton("One.\nTwo.")).toEqual(["One.\nTwo.", ""]);
});

test("a first name is the one Google gave, or the start of the address before the person has signed in", () => {
  expect(firstName("dave.thomas@example.com", "David")).toBe("David");
  expect(firstName("dave.thomas@example.com", null)).toBe("Dave");
  expect(firstName("pat@example.com", "  ")).toBe("Pat");
});

test("a Gmail draft opens in the browser, addressed and titled", () => {
  expect(gmailDraft("pat+x@example.com", "Hi there")).toBe("https://mail.google.com/mail/?view=cm&fs=1&to=pat%2Bx%40example.com&su=Hi%20there");
});

test("the draft is addressed and titled with the saved subject, and carries no body: the formatted email is pasted", () => {
  expect(inviteDraft("pat+x@example.com", "Hi there")).toBe("mailto:pat%2Bx%40example.com?subject=Hi%20there");
});

test("the dialog shows the saved email, and a browser with no clipboard says what to do", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(json(WORDS)));
  vi.stubGlobal("navigator", {});
  render(<MantineProvider theme={theme}><InviteDialog email="pat@example.com" by="dave@example.com" onClose={() => undefined} /></MantineProvider>);
  const frame = await screen.findByTitle("The invite email");
  expect(frame.getAttribute("srcdoc")).toContain("dave@example.com invited you to Muxxy");
  fireEvent.click(screen.getByRole("button", { name: "Copy and open my mail app" }));
  await waitFor(() => expect(screen.getByTestId("invite-error").textContent).toContain("Select the email above, copy it, and paste it into a new message to pat@example.com."));
});

// A fetch that serves the words and records each send.
function serve(posts: string[], refuse = false) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posts.push(url);
      return Promise.resolve(refuse ? json({ detail: "pat@example.com has signed in already, so there is no invite to send" }, 409) : json({ email: "pat@example.com" }));
    }
    return Promise.resolve(json(WORDS));
  });
}

test("a browser that refuses the clipboard is named as the cause, not Muxxy, and no draft opens", async () => {
  const posts: string[] = [];
  serve(posts);
  vi.stubGlobal("navigator", { clipboard: { writeText: () => Promise.reject(new DOMException("Write permission denied.", "NotAllowedError")) } });
  const opened: unknown[][] = [];
  vi.stubGlobal("open", (...args: unknown[]) => { opened.push(args); return null; });
  render(<MantineProvider theme={theme}><InviteDialog email="pat@example.com" by="dave@example.com" onClose={() => undefined} /></MantineProvider>);
  await screen.findByTitle("The invite email");

  fireEvent.click(screen.getByRole("button", { name: "Copy and open Gmail" }));

  const said = (await screen.findByTestId("invite-error")).textContent ?? "";
  expect(said).toBe("This browser would not copy the email. Select the email above, copy it, and paste it into a new message to pat@example.com.");
  expect(said).not.toContain("could not be reached");
  expect(opened).toEqual([]);
  expect(posts).toEqual([]);
  expect(screen.queryByTestId("invite-copied")).toBeNull();
});

test("Copy and open Gmail copies the email and opens a Gmail draft in a new tab", async () => {
  const posts: string[] = [];
  serve(posts);
  const copied: string[] = [];
  vi.stubGlobal("navigator", { clipboard: { writeText: (text: string) => { copied.push(text); return Promise.resolve(); } } });
  const opened: unknown[][] = [];
  vi.stubGlobal("open", (...args: unknown[]) => { opened.push(args); return null; });
  render(<MantineProvider theme={theme}><InviteDialog email="pat@example.com" by="dave.thomas@example.com" byName="Dave" onClose={() => undefined} /></MantineProvider>);
  await screen.findByTitle("The invite email");

  fireEvent.click(screen.getByRole("button", { name: "Copy and open Gmail" }));

  expect((await screen.findByTestId("invite-copied")).textContent).toBe("Copied. A draft to pat@example.com is opening in Gmail, in a new tab. Paste the email into it and send.");
  expect(copied.length).toBe(1);
  expect(opened).toEqual([["https://mail.google.com/mail/?view=cm&fs=1&to=pat%40example.com&su=dave.thomas%40example.com%20invited%20you%20to%20Muxxy", "_blank", "noopener"]]);
  await waitFor(() => expect(posts).toEqual(["/v1/admin/users/pat%40example.com/invite-sent"]));

  // A second press records the send again.
  fireEvent.click(screen.getByRole("button", { name: "Copy and open Gmail" }));
  await waitFor(() => expect(posts).toHaveLength(2));
});

test("the dialog opened by Invite says the person can sign in now, and a refused record shows beside the buttons", async () => {
  const posts: string[] = [];
  serve(posts, true);
  vi.stubGlobal("navigator", { clipboard: { writeText: () => Promise.resolve() } });
  vi.stubGlobal("open", () => null);
  render(<MantineProvider theme={theme}><InviteDialog email="pat@example.com" by="dave@example.com" justInvited onClose={() => undefined} /></MantineProvider>);
  await screen.findByTitle("The invite email");
  expect(screen.getByText("pat@example.com can sign in now. Send them this email so they know.")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Copy and open Gmail" }));

  await waitFor(() => expect(screen.getByText(/has signed in already/)).toBeTruthy());
  expect(screen.getByTestId("invite-copied")).toBeTruthy();
});

test("the sysadmin edits the text, sees the email change as they type, and saves it", async () => {
  const asked: { method: string; body: unknown }[] = [];
  // The planner keeps what was saved, and a read after a save answers it.
  let kept: InviteWords = WORDS;
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method === "GET") return Promise.resolve(json(kept));
    const sent = init?.body ? JSON.parse(String(init.body)) : null;
    asked.push({ method, body: sent });
    kept = method === "PUT" ? { ...sent, shipped: false, saved_by: "dave@example.com", saved_at: "2026-11-29T16:00:00Z" } : WORDS;
    return Promise.resolve(json(kept));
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
  // The reason shows beside Save, which is given back, and what was typed stays.
  expect((await screen.findByTestId("action-failed")).textContent).toMatch(/\{invitor\} is not a name Muxxy fills in.*Nothing changed\./);
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(false);
  expect(body.value).toBe("Hello from {invitor}");
});

// Each send waits for `answer`, so a test sees the button while the send is out.
function held() {
  const sends: ((status: number, body: unknown) => void)[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    if ((init?.method ?? "GET") === "GET") return Promise.resolve(json({ ...WORDS, shipped: false, saved_by: "dave@example.com", saved_at: "2026-11-29T16:00:00Z" }));
    return new Promise<Response>((resolve) => sends.push((status, body) => resolve(json(body, status))));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><InviteEmailEditor /></MemoryRouter></MantineProvider>);
  return sends;
}

test.each([
  ["Save", "Saving…", () => fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Join us" } })],
  ["Use Muxxy's own text", "Restoring…", () => undefined],
])("%s is busy from the press, and a refusal shows under it", async (name, doing, before) => {
  const sends = held();
  await screen.findByLabelText("Subject");
  before();
  const button = screen.getByRole("button", { name });
  fireEvent.click(button);
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(button.textContent).toBe(doing);
  sends[0](409, { detail: "The planner turned it down." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The planner turned it down. Nothing changed.");
  expect(button.parentElement?.contains(failed)).toBe(true);
});

test("a save whose answer came back shows the saved text, though the read after it fails", async () => {
  let saved = false;
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    if ((init?.method ?? "GET") !== "GET") {
      saved = true;
      return Promise.resolve(json({ ...JSON.parse(String(init?.body)), shipped: false, saved_by: "dave@example.com", saved_at: "2026-11-29T16:00:00Z" }));
    }
    return Promise.resolve(saved ? json({ detail: "The planner is restarting." }, 503) : json(WORDS));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><InviteEmailEditor /></MemoryRouter></MantineProvider>);
  const body = (await screen.findByLabelText("Text of the email")) as HTMLTextAreaElement;
  fireEvent.change(body, { target: { value: "Welcome, {email}." } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  expect((await screen.findByTestId("invite-email-saved")).textContent).toBe("Saved. The next invite uses this text.");
  expect((screen.getByLabelText("Text of the email") as HTMLTextAreaElement).value).toBe("Welcome, {email}.");
  expect(screen.getByTestId("invite-email-source").textContent).toContain("Last saved by dave@example.com");
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
});

test("while Save is out, Undo and Use Muxxy's own text wait, and a refused save keeps the draft", async () => {
  const sends = held();
  fireEvent.change(await screen.findByLabelText("Subject"), { target: { value: "Join us" } });
  const undo = screen.getByRole("button", { name: "Undo my changes" }) as HTMLButtonElement;
  const restore = screen.getByRole("button", { name: "Use Muxxy's own text" }) as HTMLButtonElement;
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(undo.disabled).toBe(true);
  expect(restore.disabled).toBe(true);
  expect((screen.getByLabelText("Subject") as HTMLInputElement).readOnly).toBe(true);
  fireEvent.click(undo);
  fireEvent.click(restore);
  expect(sends.length).toBe(1);

  sends[0](409, { detail: "The planner turned it down." });
  expect((await screen.findByTestId("action-failed")).textContent).toContain("The planner turned it down. Nothing changed.");
  expect((screen.getByLabelText("Subject") as HTMLInputElement).value).toBe("Join us");
  expect(undo.disabled).toBe(false);
  expect(restore.disabled).toBe(false);
});
