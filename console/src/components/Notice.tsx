import type { ReactNode } from "react";
import { Alert, type AlertProps } from "@mantine/core";

// The one box every notice in the console is drawn in: something true now, a question, a warning, a failure. A page
// says what kind of notice it is (tone), never a color, so the same kind looks the same everywhere. No other file
// draws an Alert (Notice.test.tsx).
//
// A notice about something true for more than one page, such as an outage, is not drawn by a page at all: the
// planner serves it with what it affects, and NoticesFor.tsx draws it where that shows.

// What each kind of notice is, and its color.
const TONES = {
  // Something true that asks nothing: how it works, what is going on.
  info: "blue",
  // The same, quieter: a wait that ends by itself.
  quiet: "gray",
  // Something to know before going on: a number that leaves something out, a setting that changes nothing.
  warning: "yellow",
  // Something that waits for the reader.
  ask: "orange",
  // Something failed, or was refused.
  error: "red",
  // Something is in order.
  good: "teal",
  // Something reached its end, and the reader may take it further.
  ended: "cyan",
  // Someone reviews now: a person or an agent.
  review: "violet",
} as const;

export type Tone = keyof typeof TONES;

// Where the box sits and what names it. How it looks is the tone's.
type Placed = Omit<AlertProps, "color" | "variant" | "children" | "classNames" | "styles" | "style"> & { role?: string; [data: `data-${string}`]: unknown };

export function Notice({ tone, children, ...placed }: Placed & { tone: Tone; children?: ReactNode }) {
  return <Alert color={TONES[tone]} {...placed}>{children}</Alert>;
}
