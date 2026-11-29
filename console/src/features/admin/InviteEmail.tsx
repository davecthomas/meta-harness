import { useState } from "react";
import { Button, Group, Modal, Stack, Text } from "@mantine/core";

// The invite an admin sends a new user. This deployment sends no email itself, so the invite goes out from
// the admin's own mailbox, from a person the invited user knows: the dialog shows the email as it will look,
// and one button copies it, formatted, and opens a draft addressed to the user. The admin pastes and sends.
//
// The email says what nothing else told a new user: what Muxxy is, where to sign in, and the two things to do
// before a first goal.

const PURPLE = "#670fdc";
const INK = "#0a0a14";
const SOFT = "#5c636a";

export const INVITE_SUBJECT = "You are invited to Muxxy";

const STEPS: [string, string][] = [
  ["Connect GitHub", "Your goals can then work in the repos you can push to. Muxxy works there as you."],
  ["Add a model key", "Your keys pay for the model calls made for your work."],
  ["Press New goal", "Say what you want built or fixed."],
];
const WHAT = "You say what you want done. Muxxy plans the work, writes the code, then reviews and fixes it until it can merge.";

const safe = (text: string): string => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

// The invite as plain text: what a mail program with no formatting shows, and what Copy invite copies.
export function inviteText(email: string, by: string, origin: string): string {
  return [
    `${by} invited you to Muxxy.`,
    WHAT,
    `Sign in at ${origin} with your Google account, ${email}.`,
    `After you sign in, open Settings:\n${STEPS.map(([title, says], i) => `${i + 1}. ${title}. ${says}`).join("\n")}`,
  ].join("\n\n");
}

// The invite as an email: tables and inline styles only, which is what mail programs keep. The mark is the
// console's own icon, read from the console's address. Every value from outside is escaped.
export function inviteHtml(email: string, by: string, origin: string): string {
  const font = "font-family:-apple-system,'Segoe UI',Helvetica,Arial,sans-serif";
  const steps = STEPS.map(
    ([title, says], i) =>
      `<tr><td valign="top" style="padding:0 12px 14px 0"><div style="width:26px;height:26px;line-height:26px;border-radius:13px;background:${PURPLE};color:#ffffff;text-align:center;${font};font-size:13px;font-weight:700">${i + 1}</div></td>` +
      `<td valign="top" style="padding:0 0 14px 0;${font};font-size:15px;line-height:22px;color:${INK}"><strong>${safe(title)}</strong><br><span style="color:${SOFT}">${safe(says)}</span></td></tr>`,
  ).join("");
  return (
    `<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f1fb;padding:24px 0"><tr><td align="center">` +
    `<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:12px;border:1px solid #e3dcf5">` +
    `<tr><td style="padding:28px 32px 8px 32px"><table role="presentation" cellpadding="0" cellspacing="0"><tr>` +
    `<td valign="middle"><img src="${safe(origin)}/icon-192.png" width="44" height="44" alt="" style="display:block;border-radius:10px"></td>` +
    `<td valign="middle" style="padding-left:12px;${font};font-size:28px;font-weight:800;letter-spacing:-0.5px;color:${PURPLE}">Muxxy</td>` +
    `</tr></table></td></tr>` +
    `<tr><td style="padding:16px 32px 0 32px;${font};font-size:20px;line-height:28px;font-weight:700;color:${INK}">${safe(by)} invited you to Muxxy</td></tr>` +
    `<tr><td style="padding:10px 32px 0 32px;${font};font-size:15px;line-height:23px;color:${INK}">${safe(WHAT)}</td></tr>` +
    `<tr><td style="padding:22px 32px 0 32px"><a href="${safe(origin)}" style="display:inline-block;background:${PURPLE};color:#ffffff;text-decoration:none;${font};font-size:15px;font-weight:700;padding:12px 22px;border-radius:8px">Sign in to Muxxy</a></td></tr>` +
    `<tr><td style="padding:10px 32px 0 32px;${font};font-size:13px;line-height:20px;color:${SOFT}">Use your Google account, ${safe(email)}.</td></tr>` +
    `<tr><td style="padding:24px 32px 6px 32px;${font};font-size:13px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;color:${SOFT}">After you sign in, open Settings</td></tr>` +
    `<tr><td style="padding:8px 32px 14px 32px"><table role="presentation" cellpadding="0" cellspacing="0">${steps}</table></td></tr>` +
    `</table></td></tr></table>`
  );
}

// A draft in the admin's own mail program, addressed and titled. A mailto link carries no formatting, so the
// body is pasted from the clipboard.
export const inviteDraft = (email: string): string => `mailto:${encodeURIComponent(email)}?subject=${encodeURIComponent(INVITE_SUBJECT)}`;

// Puts the email on the clipboard as formatted text, with the plain text beside it for a program that takes
// only that.
export async function copyInvite(html: string, text: string): Promise<void> {
  if (!navigator.clipboard) throw new Error("this browser does not let pages copy to the clipboard");
  if (typeof ClipboardItem === "undefined" || !navigator.clipboard.write) {
    await navigator.clipboard.writeText(text);
    return;
  }
  await navigator.clipboard.write([new ClipboardItem({ "text/html": new Blob([html], { type: "text/html" }), "text/plain": new Blob([text], { type: "text/plain" }) })]);
}

export function InviteDialog({ email, by, onClose }: { email: string; by: string; onClose: () => void }) {
  const origin = window.location.origin;
  const html = inviteHtml(email, by, origin);
  const [state, setState] = useState<"ready" | "copied">("ready");
  const [error, setError] = useState<string | null>(null);
  const send = async () => {
    setError(null);
    try {
      await copyInvite(html, inviteText(email, by, origin));
      setState("copied");
      window.location.href = inviteDraft(email);
    } catch (err) {
      setError(`The email could not be copied (${err instanceof Error ? err.message : String(err)}). Select the email below, copy it, and paste it into a new message to ${email}.`);
    }
  };
  return (
    <Modal opened onClose={onClose} title={`Invite ${email}`} size={640} data-testid="invite-dialog">
      <Stack gap="sm">
        {/* A frame of its own: the email's styles stay the email's, in light and dark alike. */}
        <iframe title="The invite email" srcDoc={html} sandbox="" style={{ width: "100%", height: 470, border: "1px solid var(--mantine-color-default-border)", borderRadius: 8, background: "#f4f1fb" }} />
        {error && <Text size="sm" c="red" data-testid="invite-error">{error}</Text>}
        {state === "copied" && <Text size="sm" data-testid="invite-copied">Copied. A draft to {email} is opening: paste the email into it and send.</Text>}
        <Group justify="flex-end" gap="xs">
          <Button variant="default" onClick={onClose}>Close</Button>
          <Button onClick={() => void send()}>{state === "copied" ? "Copy and open the draft again" : "Copy the email and open a draft"}</Button>
        </Group>
      </Stack>
    </Modal>
  );
}
