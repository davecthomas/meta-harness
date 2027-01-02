import { isValidElement, type ReactElement, type ReactNode } from "react";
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

// What the reader can do about a notice. Every call says it, and there is no default: a notice without it does not
// compile. Nor does one whose control shows only sometimes, until it says what the reader does the rest of the time.
export type NoticeAction =
  // The notice's controls, the likeliest answer first: a button, a link, or rows that each have their own. The notice
  // draws them under its words, so every box has them in the same place.
  | ReactElement
  // An X, for a notice that only informs: what it sends, or what the page does to put the notice away
  // (useClosedNotice.ts keeps one closed in the browser). One that is still true and needs something has no X.
  | { close: (run: Run) => Promise<unknown> | unknown }
  // Nothing to press in the box, and why. Notice.test.tsx lists each one, and the list never grows.
  //   beside     the control that answers it is next to the box: the dialog's buttons, or the one whose press failed
  //   ends       it ends by itself: progress, a wait, an outage
  //   elsewhere  what changes it is not on the page: another person, another app, the deployment's settings
  | { none: "beside" | "ends" | "elsewhere" };

// Where the box sits and what names it. How it looks is the tone's, and its X the action's.
type Placed = Omit<AlertProps, "color" | "variant" | "children" | "classNames" | "styles" | "style" | "withCloseButton" | "onClose" | "closeButtonLabel"> & { role?: string; [data: `data-${string}`]: unknown };

// The X keeps its size beside words of any length, is busy until the page shows the result, and says beside it why a
// close failed.
export function Notice({ tone, action, children, ...placed }: Placed & { tone: Tone; action: NoticeAction; children?: ReactNode }) {
  return (
    <Alert color={TONES[tone]} {...placed}>
      {isValidElement(action) ? (
        <>
          {children}
          <Group gap="sm" mt={children ? "xs" : 0}>{action}</Group>
        </>
      ) : "close" in action ? (
        <Group gap="sm" wrap="nowrap" align="flex-start">
          <div style={{ flex: 1, minWidth: 0 }}>{children}</div>
          <ActionIconButton variant="subtle" color="gray" size="sm" label="Close" aria-label="Close" run={action.close}>
            <IconX size={16} />
          </ActionIconButton>
        </Group>
      ) : children}
    </Alert>
  );
}
