import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button, Loader, type ButtonProps } from "@mantine/core";

// A button whose click sends something to a service. From the click until the service answers it takes no second
// click, shows a spinner and says what it is doing ("Pausing…"), so a click never looks lost and is never sent
// twice. What the answer means, and any failure, is the caller's `run` to say: it resolves once the page shows
// the new state. A button that sends without it fails ActionButton.test.tsx's scan of the console's source.
export function ActionButton(props: ButtonProps & {
  // What the button sends, and what the page does with the answer.
  run: () => Promise<unknown>;
  // What the button says while it runs, in the present tense: "Pausing…", "Retrying…", "Saving…".
  doing: string;
  children: ReactNode;
  "aria-label"?: string;
}) {
  const { run, doing, children, leftSection, disabled, ...button } = props;
  const [busy, setBusy] = useState(false);
  const mounted = useRef(true);
  useEffect(() => () => void (mounted.current = false), []);
  async function go() {
    if (busy) return;
    setBusy(true);
    try {
      await run();
    } finally {
      if (mounted.current) setBusy(false);
    }
  }
  return (
    <Button
      {...button}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      leftSection={busy ? <Loader size={14} /> : leftSection}
      onClick={() => void go()}
    >
      {busy ? doing : children}
    </Button>
  );
}
