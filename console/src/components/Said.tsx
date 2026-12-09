import { Anchor, Text } from "@mantine/core";
import { Fragment, type ReactElement, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { say, sayServed, type Ref, type Served } from "../said";
import { TaskName } from "./TaskName";
import { IssueLink, PrLink } from "./ui";

// What a person reads for a status change or a decision: the sentence the server wrote at the reader's voice
// (said.py `served`), with the text as written one click away. The one place a page draws server text about the
// state of work: docs/technical-design.md, "What Muxxy says", and the console's test of new cases (saidRules.test.ts).
export function Said({ served, raw, inline = false }: { served?: Partial<Served> | null; raw?: string | null; inline?: boolean }) {
  const { text, refs, cause, rest } = chosen(served, raw);
  if (!text) return null;
  // Inside a sentence the page draws the fold once, after its paragraph (SaidDetails).
  const drawn = withRefs(text, refs);
  if (inline) return <>{drawn}</>;
  return (
    <>
      <Text size="sm" span>{drawn}</Text>
      <Fold served={served} cause={cause} rest={rest} />
    </>
  );
}

// The words with case, punctuation, refs and spacing taken out, to tell whether one sentence holds another.
function plain(text: string, refs?: Ref[]): string {
  let out = text;
  for (const r of refs ?? []) if (r.label) out = out.split(r.label).join(" ");
  return out.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
}

// What Said and SaidDetails both draw: the one sentence shown, and what is left for the fold. A fuller sentence that
// holds the shown one takes its place, so the two never repeat each other. Raw text Muxxy wrote is left out once a
// sentence came from it; a record with no mark keeps the raw text unless it matches what is drawn.
function chosen(served?: Partial<Served> | null, raw?: string | null): { text: string; refs?: Ref[]; cause: string; rest: string } {
  const written = (served?.raw ?? raw ?? "").trim();
  // A record from before the server sent a sentence is cleaned here, inside Said only.
  let text = local(served?.wordings || served?.voices ? sayServed(served) : say(written), served?.until);
  let refs = served?.refs;
  let cause = "";
  const full = served?.details ? local(sayServed(served.details), served?.until) : "";
  if (text && full) {
    const shown = plain(text, refs);
    const wide = plain(full, served?.details?.refs);
    if (shown && wide.includes(shown)) {
      text = full;
      refs = served?.details?.refs;
    } else if (wide !== shown) cause = full;
  } else if (full) cause = full;
  const mine = served?.raw_by === "muxxy" && !!text;
  const rest = written && !mine && written !== text && written !== cause ? written : "";
  return { text, refs, cause, rest };
}

// What sits under Details for a sentence: the full sentence where it says more than what is drawn, then the text
// as written, each only when it says more than what is already drawn.
function Fold({ served, cause, rest }: { served?: Partial<Served> | null; cause: string; rest: string }) {
  if (!cause && !rest) return null;
  return (
    <Details>
      {cause && <Text size="sm" component="div" data-testid="said-full">{withRefs(cause, served?.details?.refs)}</Text>}
      {rest}
    </Details>
  );
}

// One ref drawn as the link its type has.
function RefLink({ r }: { r: Ref }) {
  if (r.type === "issue") return <IssueLink issueRef={r.address} />;
  if (r.type === "pull_request") return r.address ? <PrLink url={r.address} /> : <>{r.label}</>;
  if (r.type === "task") return <TaskName id={r.address.split("/").pop() ?? ""} />;
  return <Anchor component={Link} to={r.address} size="sm">{r.label}</Anchor>;
}

// Where the label stands in the text as a name of its own, never inside a longer word: -1 when it does not.
function whole(text: string, label: string): number {
  const wordy = /[\p{L}\p{N}_]/u;
  for (let at = text.indexOf(label); at >= 0; at = text.indexOf(label, at + 1)) {
    const before = text[at - 1] ?? "";
    const after = text[at + label.length] ?? "";
    if (!(wordy.test(label[0]) && wordy.test(before)) && !(wordy.test(label[label.length - 1]) && wordy.test(after))) return at;
  }
  return -1;
}

// The sentence with each ref it names drawn as a link, in place of the words that name it.
function withRefs(text: string, refs?: Ref[]): ReactNode {
  let parts: (string | ReactElement)[] = [text];
  for (const r of refs ?? []) {
    if (!r.label) continue;
    parts = parts.flatMap((part, i) => {
      if (typeof part !== "string") return [part];
      const at = whole(part, r.label);
      if (at < 0) return [part];
      return [part.slice(0, at), <RefLink key={`${r.type}-${r.label}-${i}`} r={r} />, part.slice(at + r.label.length)];
    });
  }
  return parts.map((part, i) => <Fragment key={i}>{part}</Fragment>);
}

// The sentence with the time it names in UTC (rules._at) shown in the reader's own time zone.
function local(text: string, until?: string | null): string {
  if (!until || !text) return text;
  const at = new Date(until);
  if (Number.isNaN(at.getTime())) return text;
  const utc = `${String(at.getUTCHours()).padStart(2, "0")}:${String(at.getUTCMinutes()).padStart(2, "0")} UTC`;
  return text.replace(utc, at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZoneName: "short" }));
}

// The fold for a sentence drawn inline: the text as written, when it says more than the sentence.
export function SaidDetails({ served, raw }: { served?: Partial<Served> | null; raw?: string | null }) {
  const { cause, rest } = chosen(served, raw);
  return <Fold served={served} cause={cause} rest={rest} />;
}

// The one fold for text as written: a recorded reason, a model's id, an error's message. Closed until opened.
export function Details({ children, label = "Details" }: { children: ReactNode; label?: string }) {
  return (
    <details data-testid="said-details" style={{ marginTop: 4 }}>
      <summary style={{ cursor: "pointer", fontSize: "var(--mantine-font-size-xs)", color: "var(--mantine-color-dimmed)" }}>{label}</summary>
      <Text size="xs" c="dimmed" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{children}</Text>
    </details>
  );
}

// Words shown as their author wrote them: a reviewer's own summary, a person's reason for dismissing a finding,
// an error as it was recorded, behind a control that opens it. Muxxy's own sentences go through Said.
export function AsWritten({ children }: { children: ReactNode }) {
  return <>{children}</>;
}
