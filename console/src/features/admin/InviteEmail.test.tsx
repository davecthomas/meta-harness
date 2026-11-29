import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { INVITE_SUBJECT, InviteDialog, copyInvite, inviteDraft, inviteHtml, inviteText } from "./InviteEmail";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const ORIGIN = "https://console.example";

test("the invite says who invited them, what Muxxy does, where to sign in and what to do first", () => {
  const text = inviteText("pat@example.com", "dave@example.com", ORIGIN);
  expect(text).toContain("dave@example.com invited you to Muxxy.");
  expect(text).toContain("Sign in at https://console.example with your Google account, pat@example.com.");
  expect(text).toContain("1. Connect GitHub.");
  expect(text).toContain("2. Add a model key. Your keys pay for the model calls made for your work.");
  expect(text).toContain("3. Press New goal.");
});

test("the email is branded and formatted, and nothing from outside is read as markup", () => {
  const html = inviteHtml("pat@example.com", '<img src=x onerror="alert(1)">', ORIGIN);
  expect(html).toContain('src="https://console.example/icon-192.png"');
  expect(html).toContain(">Muxxy</td>");
  expect(html).toContain("#670fdc");
  expect(html).toContain('<a href="https://console.example"');
  expect(html).toContain("Sign in to Muxxy");
  expect(html).toContain("Use your Google account, pat@example.com.");
  expect(html).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt; invited you to Muxxy");
  expect(html).not.toContain("<img src=x");
  // What mail programs keep: tables and inline styles, no style sheet and no script.
  expect(html).not.toMatch(/<style|<script|class=/);
});

test("the draft is addressed and titled, and carries no body: the formatted email is pasted", () => {
  expect(inviteDraft("pat+x@example.com")).toBe(`mailto:pat%2Bx%40example.com?subject=${encodeURIComponent(INVITE_SUBJECT)}`);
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

test("the dialog shows the email, and a browser that refuses the clipboard says what to do", async () => {
  vi.stubGlobal("navigator", {});
  render(<MantineProvider theme={theme}><InviteDialog email="pat@example.com" by="dave@example.com" onClose={() => undefined} /></MantineProvider>);
  const frame = await screen.findByTitle("The invite email");
  expect(frame.getAttribute("srcdoc")).toContain("dave@example.com invited you to Muxxy");
  fireEvent.click(screen.getByRole("button", { name: "Copy the email and open a draft" }));
  await waitFor(() => expect(screen.getByTestId("invite-error").textContent).toContain("Select the email below, copy it, and paste it into a new message to pat@example.com."));
});
