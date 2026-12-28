import { Anchor, Popover, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconInfoCircle } from "@tabler/icons-react";
import { Fragment, useLayoutEffect, useRef, useState, type CSSProperties, type ReactElement, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { formal, say, sayServed, type Ref, type Served } from "../said";
import { TaskName } from "./TaskName";
import { CONTROLS, TicketText } from "./TicketText";
import { IssueLink, PrLink } from "./ui";
import { timeWithZone } from "../display";

// What a line says in place of a text the cleaning left nothing of, so it never ends at a colon. The text as written
// is one click away, as for any other sentence.
const SEE = "See the text as written";

// How text as written reads in a fold: its own line breaks kept, and a long word broken at the edge.
const WRITTEN: CSSProperties = { whiteSpace: "pre-wrap", overflowWrap: "anywhere" };

// What a person reads for a status change or a decision: the sentence the server wrote at the reader's voice
// (said.py `served`), with the text as written one click away. The one place a page draws server text about the
// state of work: docs/technical-design.md, "What Muxxy says", and the console's test of new cases (saidRules.test.ts).
// inline: the sentence sits inside a line of the page's own words, where a Details fold cannot go, so its fold is a
// small button after its words.
// lines: the most lines its words take, cut with an ellipsis. Only the words are cut: the fold stays after them, so
// a long sentence never hides the way to the text as written (WCAG 2.4.11). A lineClamp around Said would cut the
// button off with the words, so a page cuts them here. Inside a control, which draws no button, a cut around the
// whole line is fine.
export function Said({ served, raw, inline = false, lines }: { served?: Partial<Served> | null; raw?: string | null; inline?: boolean; lines?: number }) {
  const { text, refs, cause, rest } = chosen(served, raw);
  const folded = !!(cause || rest);
  if (!text && !folded) return null;
  const drawn = text ? withRefs(text, refs) : `${SEE}.`;
  if (inline) {
    const fold = folded && <InlineFold served={served} cause={cause} rest={rest} />;
    if (!lines) return <>{drawn}{fold}</>;
    // The cut words and the button side by side: the button sits on the last line shown, right of its words.
    return (
      <span style={CUT}>
        <Text span inherit lineClamp={lines} style={CUT_WORDS} data-testid="said-words">{drawn}</Text>
        {fold}
      </span>
    );
  }
  return (
    <>
      <Text size="sm" span lineClamp={lines}>{drawn}</Text>
      {folded && <Details><Unfolded served={served} cause={cause} rest={rest} /></Details>}
    </>
  );
}

// A line of cut words with its fold after them. A long word breaks at the edge, so the button is never pushed out.
const CUT: CSSProperties = { display: "flex", alignItems: "flex-end" };
const CUT_WORDS: CSSProperties = { minWidth: 0, overflowWrap: "anywhere" };

// The words with case, punctuation, contractions, refs and spacing taken out, to tell whether one text says more
// than another.
function plain(text: string, refs?: Ref[]): string {
  let out = text;
  for (const r of refs ?? []) if (r.label) out = out.split(r.label).join(" ");
  return formal(out).toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
}

// What Said draws: the one sentence shown, and what is left for the fold. A fuller sentence that holds the shown one
// takes its place, so the two never repeat each other. Raw text Muxxy wrote is left out once a sentence came from it;
// a record with no mark keeps the raw text unless it says what is drawn.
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
  } else if (full) {
    text = full;
    refs = served?.details?.refs;
  }
  const mine = served?.raw_by === "muxxy" && !!text;
  const said = plain(written);
  const rest = said && !mine && said !== plain(text) && said !== plain(cause) ? written : "";
  return { text, refs, cause, rest };
}

// What a fold holds for a sentence: the full sentence where it says more than what is drawn, then the text as
// written, each only when it says more than what is already drawn.
function Unfolded({ served, cause, rest }: { served?: Partial<Served> | null; cause: string; rest: string }) {
  return (
    <>
      {cause && <Text size="sm" component="div" data-testid="said-full">{withRefs(cause, served?.details?.refs)}</Text>}
      {rest}
    </>
  );
}

// The fold for a sentence inside a line: a small button after its words that opens the text as written in a popover,
// which fits inside a paragraph where a Details fold cannot. Whether it sits inside a control is read from the page
// before the first paint, so no caller has to say so.
function InlineFold({ served, cause, rest }: { served?: Partial<Served> | null; cause: string; rest: string }) {
  const at = useRef<HTMLSpanElement>(null);
  const [free, setFree] = useState(false);
  useLayoutEffect(() => setFree(!at.current?.closest(CONTROLS)), []);
  return (
    <span ref={at}>
      {free && (
        <Popover position="bottom-start" withArrow shadow="md" width={360}>
          <Popover.Target>
            <UnstyledButton aria-label={SEE} data-testid="said-fold" style={{ display: "inline-flex", verticalAlign: "-2px", marginLeft: 4, color: "var(--mantine-color-dimmed)" }}>
              <IconInfoCircle size={14} aria-hidden />
            </UnstyledButton>
          </Popover.Target>
          <Popover.Dropdown maw="calc(100vw - 32px)">
            <Text size="xs" c="dimmed" component="div" style={WRITTEN} data-testid="said-details"><Unfolded served={served} cause={cause} rest={rest} /></Text>
          </Popover.Dropdown>
        </Popover>
      )}
    </span>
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
  return parts.map((part, i) => <Fragment key={i}>{typeof part === "string" ? <TicketText>{part}</TicketText> : part}</Fragment>);
}

// The sentence with the time it names in UTC (rules._at) shown in the reader's own time zone.
function local(text: string, until?: string | null): string {
  if (!until || !text) return text;
  const at = new Date(until);
  if (Number.isNaN(at.getTime())) return text;
  const utc = `${String(at.getUTCHours()).padStart(2, "0")}:${String(at.getUTCMinutes()).padStart(2, "0")} UTC`;
  return text.replace(utc, timeWithZone(at));
}

// The one fold for text as written: a recorded reason, a model's id, an error's message. Closed until opened, unless
// open. drawn: the page draws what it holds, such as a finding's evidence, so that keeps its own size and color.
export function Details({ children, label = "Details", open = false, drawn = false }: { children: ReactNode; label?: string; open?: boolean; drawn?: boolean }) {
  return (
    <details data-testid="said-details" open={open} style={{ marginTop: 4 }}>
      <summary style={{ cursor: "pointer", fontSize: "var(--mantine-font-size-xs)", color: "var(--mantine-color-dimmed)" }}>{label}</summary>
      {drawn ? <Stack gap={4} mt={4}>{children}</Stack> : <Text size="xs" c="dimmed" component="div" style={WRITTEN}>{children}</Text>}
    </details>
  );
}

// Words shown as their author wrote them: a reviewer's own summary, a person's reason for dismissing a finding,
// an error as it was recorded, behind a control that opens it. Muxxy's own sentences go through Said.
export function AsWritten({ children }: { children: ReactNode }) {
  return <>{children}</>;
}
