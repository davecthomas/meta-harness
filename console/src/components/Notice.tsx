import type { ReactNode } from "react";
import { Alert, Group, type AlertProps } from "@mantine/core";
import { IconX } from "@tabler/icons-react";
import type { Run } from "../action";
import { ActionIconButton } from "./ActionIconButton";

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

// close: what its X sends, for a notice the reader puts away. The X keeps its size beside words of any length, is busy
// until the page shows the result, and says beside it why a close failed. A notice with none stays while it is true.
export function Notice({ tone, close, children, ...placed }: Placed & { tone: Tone; close?: (run: Run) => Promise<unknown> | unknown; children?: ReactNode }) {
  return (
    <Alert color={TONES[tone]} {...placed}>
      {close ? (
        <Group gap="sm" wrap="nowrap" align="flex-start">
          <div style={{ flex: 1, minWidth: 0 }}>{children}</div>
          <ActionIconButton variant="subtle" color="gray" size="sm" label="Close" aria-label="Close" run={close}>
            <IconX size={16} />
          </ActionIconButton>
        </Group>
      ) : children}
    </Alert>
  );
}
