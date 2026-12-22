import { useState } from "react";
import { Button, Group, Modal, Paper, SimpleGrid, Stack, Text, TextInput, Textarea } from "@mantine/core";
import { api, type InviteWords } from "../../api";
import { useData } from "../../data";
import { ErrorAlert } from "../../components/ui";
import { copyText } from "../../components/copyText";
import { TAGLINE } from "../../brand/Splash";
import { ActionButton } from "../../components/ActionButton";
import { useAction } from "../../action";
import { Failed } from "../../components/Failed";
import { useMayChange } from "../../access";
import { date } from "../../display";

// The invite an admin sends a new user. This deployment sends no email itself, so the invite goes out from
// the admin's own mailbox, from a person the invited user knows: the dialog shows the email as it will look,
// and one button copies it, formatted, and opens a draft addressed to the user. The admin pastes and sends.
//
// The sysadmin writes the email's subject and body on the Invites tab of the Users page (InviteEmailEditor), the body in
// Markdown, with a preview beside it. The logo, the Muxxy name and the sign-in button are drawn around the
// text here and are not part of it. Names in braces are filled in for each invite: {inviter},
// {inviter-firstname}, {email} and {link}. {button}, on a line of its own, is where the Sign in button goes.

const PURPLE = "#670fdc";
const INK = "#0a0a14";
const SOFT = "#5c636a";
const FONT = "font-family:-apple-system,'Segoe UI',Helvetica,Arial,sans-serif";

// The invite's words as the planner keeps them, read and saved through api.ts.
export type { InviteWords };

const safe = (text: string): string => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

// Who an invite is from and to, and where they sign in: what the names in braces become.
export interface Invite {
  inviter: string;
  // The inviter's first name, for the sign-off.
  "inviter-firstname": string;
  email: string;
  link: string;
}

export function fill(text: string, invite: Invite): string {
  return text.replace(/\{(inviter-firstname|inviter|email|link)\}/g, (_, name: keyof Invite) => invite[name]);
}

// A person's first name: the one Google gave when they signed in, or, before they have, the first part of
// their address ("dave.thomas@example.com" is Dave).
export function firstName(email: string, known?: string | null): string {
  if (known?.trim()) return known.trim();
  const part = email.split("@")[0].split(/[._+-]/)[0];
  return part ? part[0].toUpperCase() + part.slice(1) : email;
}

// The text before and after the line that says where the Sign in button goes. With no such line, the button
// follows all of the text.
export function aroundButton(body: string): [string, string] {
  const lines = body.replace(/\r\n?/g, "\n").split("\n");
  const at = lines.findIndex((line) => line.trim() === "{button}");
  return at < 0 ? [body, ""] : [lines.slice(0, at).join("\n"), lines.slice(at + 1).join("\n")];
}

// Code between two grave accents. Written by its character code: a grave accent in this file would open a
// template string for the test that reads the console's strings (tests/outbound/test_fixed_strings.py).
const CODE = new RegExp("\\u0060([^\\u0060]+)\\u0060", "g");

// A link's address as an email may carry it: http, https or mailto, and nothing that runs.
const linkable = (href: string): boolean => /^(https?:\/\/|mailto:)/i.test(href.trim());

// Bold, italics, code and links inside one line. The text is escaped first, so nothing typed is read as markup.
function inline(text: string): string {
  return safe(text)
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (whole, label: string, href: string) => (linkable(href.replace(/&amp;/g, "&")) ? `<a href="${href}" style="color:${PURPLE}">${label}</a>` : whole))
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
    .replace(CODE, '<code style="font-family:Menlo,Consolas,monospace;font-size:13px">$1</code>');
}

// The body's Markdown as an email's HTML: headings, paragraphs, numbered and bulleted lists, bold, italics and
// links, each with its style written on it, which is what mail programs keep. Anything else stays as text.
export function markdownToEmail(markdown: string): string {
  const out: string[] = [];
  const text = `font-size:15px;line-height:23px;color:${INK};${FONT}`;
  let list: { numbered: boolean; items: string[] } | null = null;
  let para: string[] = [];
  const endPara = () => {
    if (para.length) out.push(`<p style="margin:0 0 14px 0;${text}">${para.map(inline).join("<br>")}</p>`);
    para = [];
  };
  const endList = () => {
    if (!list) return;
    const numbered = list.numbered;
    const rows = list.items
      .map((item, i) => {
        const mark = numbered
          ? `<div style="width:26px;height:26px;line-height:26px;border-radius:13px;background:${PURPLE};color:#ffffff;text-align:center;${FONT};font-size:13px;font-weight:700">${i + 1}</div>`
          : `<div style="width:8px;height:8px;margin:8px 9px 0 9px;border-radius:4px;background:${PURPLE}"></div>`;
        return `<tr><td valign="top" style="padding:0 12px 12px 0">${mark}</td><td valign="top" style="padding:0 0 12px 0;${text}">${inline(item)}</td></tr>`;
      })
      .join("");
    out.push(`<table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 0 6px 0">${rows}</table>`);
    list = null;
  };
  for (const raw of markdown.replace(/\r\n?/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    const heading = /^(#{1,3})\s+(.*)$/.exec(line);
    const numbered = /^\s*\d+[.)]\s+(.*)$/.exec(line);
    const bullet = /^\s*[-*]\s+(.*)$/.exec(line);
    if (!line.trim()) {
      endPara();
      endList();
    } else if (heading) {
      endPara();
      endList();
      const size = heading[1].length === 1 ? "22px;line-height:30px" : heading[1].length === 2 ? "20px;line-height:28px" : "16px;line-height:24px";
      out.push(`<p style="margin:0 0 10px 0;font-size:${size};font-weight:700;color:${INK};${FONT}">${inline(heading[2])}</p>`);
    } else if (numbered || bullet) {
      endPara();
      const isNumbered = !!numbered;
      if (list && list.numbered !== isNumbered) endList();
      const open: { numbered: boolean; items: string[] } = list ?? { numbered: isNumbered, items: [] };
      open.items.push((numbered ?? bullet)![1]);
      list = open;
    } else if (list && /^\s+\S/.test(raw)) {
      // An indented line under a list item is more of that item.
      list.items[list.items.length - 1] += ` ${line.trim()}`;
    } else {
      endList();
      para.push(line.trim());
    }
  }
  endPara();
  endList();
  return out.join("");
}

// The body as plain text: its Markdown marks taken out, for a mail program that shows no formatting.
export function markdownToText(markdown: string): string {
  return markdown
    .replace(/\r\n?/g, "\n")
    .replace(/^#{1,3}\s+/gm, "")
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, "$1 ($2)")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1$2")
    .replace(CODE, "$1")
    .trim();
}

// The invite as plain text: what Copy invite copies, and what goes beside the formatted email on the clipboard.
export function inviteText(words: InviteWords, invite: Invite): string {
  const [before, after] = aroundButton(fill(words.body, invite));
  const signIn = `Sign in at ${invite.link} with your Google account, ${invite.email}.`;
  return [markdownToText(before), signIn, markdownToText(after)].filter(Boolean).join("\n\n");
}

// The invite as an email. The header and the sign-in button are fixed; the words between them are the
// sysadmin's. Tables and inline styles only. The mark is the console's own icon, read from the console's address.
export function inviteHtml(words: InviteWords, invite: Invite): string {
  const [before, after] = aroundButton(fill(words.body, invite));
  return (
    `<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f1fb;padding:24px 0"><tr><td align="center">` +
    `<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:12px;border:1px solid #e3dcf5">` +
    `<tr><td style="padding:28px 32px 8px 32px"><table role="presentation" cellpadding="0" cellspacing="0"><tr>` +
    `<td valign="middle"><img src="${safe(invite.link)}/logo-44.png" width="44" height="44" alt="" style="display:block;border-radius:10px"></td>` +
    `<td valign="middle" style="padding-left:12px;${FONT};font-size:28px;font-weight:800;letter-spacing:-0.5px;color:${PURPLE}">Muxxy</td>` +
    `</tr></table></td></tr>` +
    `<tr><td style="padding:2px 32px 0 32px;${FONT};font-size:12px;line-height:16px;font-weight:600;color:${SOFT}">${safe(TAGLINE)}</td></tr>` +
    `<tr><td style="padding:18px 32px 0 32px">${markdownToEmail(before)}</td></tr>` +
    `<tr><td style="padding:8px 32px 0 32px"><a href="${safe(invite.link)}" style="display:inline-block;background:${PURPLE};color:#ffffff;text-decoration:none;${FONT};font-size:15px;font-weight:700;padding:12px 22px;border-radius:8px">Sign in to Muxxy</a></td></tr>` +
    `<tr><td style="padding:10px 32px ${after.trim() ? "0" : "28px"} 32px;${FONT};font-size:13px;line-height:20px;color:${SOFT}">Use your Google account, ${safe(invite.email)}.</td></tr>` +
    (after.trim() ? `<tr><td style="padding:20px 32px 14px 32px">${markdownToEmail(after)}</td></tr>` : "") +
    `</table></td></tr></table>`
  );
}

// A draft in the admin's own mail program, addressed and titled. A mailto link carries no formatting, so the
// body is pasted from the clipboard.
export const inviteDraft = (email: string, subject: string): string => `mailto:${encodeURIComponent(email)}?subject=${encodeURIComponent(subject)}`;

// The same draft in Gmail, in the browser, for an admin whose mail is there and not in a mail program.
export const gmailDraft = (email: string, subject: string): string => `https://mail.google.com/mail/?view=cm&fs=1&to=${encodeURIComponent(email)}&su=${encodeURIComponent(subject)}`;


// The email as it will arrive, in a frame of its own: its styles stay its own, in light and dark alike.
function Preview({ html, height = 470 }: { html: string; height?: number }) {
  return <iframe title="The invite email" srcDoc={html} sandbox="" style={{ width: "100%", height, border: "1px solid var(--mantine-color-default-border)", borderRadius: 8, background: "#f4f1fb" }} />;
}

// justInvited: the dialog opens right after Invite, so it says the person can sign in now. Each Copy press records the
// send (api.markInviteSent), which the Users page shows on their row and which ends the need to send it.
export function InviteDialog({ email, by, byName, justInvited, onClose }: { email: string; by: string; byName?: string | null; justInvited?: boolean; onClose: () => void }) {
  const invite: Invite = { inviter: by, "inviter-firstname": firstName(by, byName), email, link: window.location.origin };
  const { data: words, error: unread } = useData(api.inviteEmail());
  const [state, setState] = useState<"ready" | "gmail" | "mail">("ready");
  const [copyError, setError] = useState<string | null>(null);
  const record = useAction();
  const error = copyError ?? (unread && !words ? `The invite email could not be read: ${unread}. Close this and press Email invite again.` : null);
  const html = words ? inviteHtml(words, invite) : "";
  const send = async (where: "gmail" | "mail") => {
    if (!words) return;
    setError(null);
    // The formatted email, with the plain text beside it for a program that takes only that. A draft opens only
    // once it is on the clipboard, since there is nothing to paste into it otherwise.
    if (!(await copyText(inviteText(words, invite), html))) {
      setError(`This browser would not copy the email. Select the email above, copy it, and paste it into a new message to ${email}.`);
      return;
    }
    setState(where);
    // Not awaited: an await before window.open lets the browser block the Gmail tab.
    void record.act((run) => run(api.markInviteSent(email)));
    const subject = fill(words.subject, invite);
    if (where === "gmail") window.open(gmailDraft(email, subject), "_blank", "noopener");
    else window.location.href = inviteDraft(email, subject);
  };
  return (
    <Modal opened onClose={onClose} title={`Invite ${email}`} size={640} data-testid="invite-dialog">
      <Stack gap="sm">
        {justInvited && <Text size="sm">{email} can sign in now. Send them this email so they know.</Text>}
        {words && <Preview html={html} />}
        {error && <Text size="sm" c="red" data-testid="invite-error">{error}</Text>}
        {state !== "ready" && (
          <Text size="sm" data-testid="invite-copied">
            Copied. A draft to {email} is opening in {state === "gmail" ? "Gmail, in a new tab" : "your mail app"}. Paste the email into it and send.
          </Text>
        )}
        {record.failed && <Failed failure={record.failed} />}
        <Group justify="flex-end" gap="xs">
          <Button variant="default" onClick={onClose}>Close</Button>
          <Button variant="default" disabled={!words} onClick={() => void send("mail")}>Copy and open my mail app</Button>
          <Button data-autofocus disabled={!words} onClick={() => void send("gmail")}>Copy and open Gmail</Button>
        </Group>
      </Stack>
    </Modal>
  );
}

// Who the preview is written to: an example, since the email is the same for everyone but for these names.
const EXAMPLE: Omit<Invite, "link"> = { inviter: "you@example.com", "inviter-firstname": "You", email: "new.person@example.com" };

// Where the sysadmin writes the invite email: its subject and its body, with the email as it will look beside
// them, changing as they type. The body is plain text, and Markdown in it is drawn: a heading, bold, a
// numbered list, a link.
export function InviteEmailEditor() {
  const { data: saved, error } = useData(api.inviteEmail());
  // What the sysadmin typed, or null where they typed nothing since the last save: that shows the saved words.
  const [draft, setDraft] = useState<{ subject: string | null; body: string | null }>({ subject: null, body: null });
  const [done, setDone] = useState<string | null>(null);
  // While one send is out, nothing else on the form changes: the draft stays as it was sent.
  const saving = useAction();
  const restoring = useAction();
  // A reader reads the words and the preview, and changes nothing (access.ts Holds).
  const changes = useMayChange();
  const sending = saving.busy || restoring.busy;
  if (!saved) return <ErrorAlert error={error && `The invite email could not be read: ${error}`} />;
  const subject = draft.subject ?? saved.subject;
  const body = draft.body ?? saved.body;
  const invite: Invite = { ...EXAMPLE, link: window.location.origin };
  const changed = subject !== saved.subject || body !== saved.body;
  // Each send's answer is the words as they now stand, which the page shows before the draft goes.
  const settle = (said: string) => {
    setDraft({ subject: null, body: null });
    setDone(said);
  };
  return (
    <Paper p="md" withBorder data-testid="invite-email-editor">
      <ErrorAlert error={error} />
      <SimpleGrid cols={{ base: 1, md: 2 }} spacing="lg">
        <Stack gap="sm">
          <TextInput label="Subject" value={subject} readOnly={sending || !changes} onChange={(e) => setDraft({ ...draft, subject: e.currentTarget.value })} maxLength={150} />
          <Textarea
            label="Text of the email"
            description="Plain text. Markdown works: ## for a heading, **bold**, 1. for a numbered list, [words](https://address) for a link."
            value={body}
            readOnly={sending || !changes}
            onChange={(e) => setDraft({ ...draft, body: e.currentTarget.value })}
            autosize
            minRows={14}
            maxRows={26}
            styles={{ input: { fontFamily: "var(--mantine-font-family-monospace)", fontSize: 13 } }}
          />
          <Text size="xs" c="dimmed">
            Muxxy fills these in for each invite. {"{inviter}"} is the sender&apos;s address and {"{inviter-firstname}"} their first name. {"{email}"} is the invited person&apos;s address, and {"{link}"} is where they sign in. Put {"{button}"} on a line of its own where the Sign in button goes. Muxxy adds the logo and the tagline.
          </Text>
          <Group gap="xs">
            <ActionButton
              action={saving}
              doing="Saving…"
              disabled={!changed || !subject.trim() || !body.trim() || restoring.busy}
              run={async (run) => {
                setDone(null);
                await run(api.saveInviteEmail(subject, body));
                settle("Saved. The next invite uses this text.");
              }}
            >
              Save
            </ActionButton>
            {changed && <Button variant="default" disabled={sending} onClick={() => setDraft({ subject: null, body: null })}>Undo my changes</Button>}
            {!saved.shipped && (
              <ActionButton
                action={restoring}
                disabled={saving.busy}
                variant="default"
                doing="Restoring…"
                run={async (run) => {
                  setDone(null);
                  await run(api.resetInviteEmail());
                  settle("The email is back to the text Muxxy came with.");
                }}
              >
                Use Muxxy&apos;s own text
              </ActionButton>
            )}
          </Group>
          {done && <Text size="sm" data-testid="invite-email-saved">{done}</Text>}
          <Text size="xs" c="dimmed" data-testid="invite-email-source">
            {saved.shipped ? "This is the text Muxxy came with." : `Last saved by ${saved.saved_by}${saved.saved_at ? ` on ${date(saved.saved_at)}` : ""}.`}
          </Text>
        </Stack>
        <Stack gap={4}>
          <Text size="sm" fw={600}>Preview</Text>
          <Text size="xs" c="dimmed">Subject: {fill(subject, invite)}</Text>
          <Preview html={inviteHtml({ subject, body }, invite)} height={560} />
        </Stack>
      </SimpleGrid>
    </Paper>
  );
}
