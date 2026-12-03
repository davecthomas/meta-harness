import { Text } from "@mantine/core";
import type { ReactNode } from "react";
import { say, sayServed, type Served } from "../said";

// What a person reads for a status change or a decision: the sentence the server wrote at the reader's voice
// (said.py `served`), with the text as written one click away. The one place a page draws server text about the
// state of work: docs/specs/what-muxxy-says.md, and the console's test of new cases (saidRules.test.ts).
export function Said({ served, raw, inline = false }: { served?: Partial<Served> | null; raw?: string | null; inline?: boolean }) {
  const written = (served?.raw ?? raw ?? "").trim();
  // A record from before the server sent a sentence is cleaned here, inside Said only.
  const text = local(served?.voices ? sayServed(served) : say(written), served?.until);
  if (!text) return null;
  // Inside a sentence the page draws the fold once, after its paragraph (SaidDetails).
  if (inline) return <>{text}</>;
  const body = written && written !== text ? <Details>{written}</Details> : null;
  return (
    <>
      <Text size="sm" span>{text}</Text>
      {body}
    </>
  );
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
  const written = (served?.raw ?? raw ?? "").trim();
  const text = local(served?.voices ? sayServed(served) : say(written), served?.until);
  return written && written !== text ? <Details>{written}</Details> : null;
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
