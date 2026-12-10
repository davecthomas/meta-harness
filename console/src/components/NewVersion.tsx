import { useCallback, useEffect, useRef, useState } from "react";
import { useData } from "../data";
import { useNow } from "../clock";
import { Text } from "@mantine/core";
import { useLocation } from "react-router-dom";
import { api } from "../api";
import { anyUnsaved } from "./UnsavedChanges";

// A page open across a deploy keeps running the console it loaded, so new buttons and fixes stay out of it: an
// operator back at a tab left open overnight saw a page that two fixes had already changed. This shows the
// deployed commit from the store, which reads it again whenever the stream of changes opens again: a deploy
// restarts the service that sends it (api.version). A tab out of view reads it when it is shown again. Once it
// is not the one the page loaded with, the page loads the new console by itself. There is nothing to press: a button for it was one more thing
// asked of the operator. It waits only while loading would cost them something (an unsaved edit, a field being
// typed in, an open dialog), and says it updated in a line in the header that goes after a few seconds.

// Loads the console again. Kept apart so a test can see it asked.
export const reloader = { reload: () => window.location.reload() };

// Where a reload the page did by itself leaves the version it loaded, for the page that comes back to say so.
export const RELOADED_FOR = "mh:reloaded-for";

// Reloads by itself, leaving word for the page that loads next.
function reloadBySelf(version: string): void {
  try {
    window.sessionStorage.setItem(RELOADED_FOR, version || "new");
  } catch {
    // With no session storage the reload still happens; it is only not announced.
  }
  reloader.reload();
}

// The version a reload the page did by itself was for, read once and forgotten; null when there was none.
export function reloadedFor(): string | null {
  try {
    const version = window.sessionStorage.getItem(RELOADED_FOR);
    window.sessionStorage.removeItem(RELOADED_FOR);
    return version;
  } catch {
    return null;
  }
}

// How long the header says the page updated itself.
export const SAID_MS = 10_000;

// How often a held reload is tried again.
export const RETRY_MS = 5000;

// Whether loading the console again now would cost the operator something: an unsaved edit, a field they are
// typing in, or a dialog they have open.
export function busy(): boolean {
  if (anyUnsaved()) return true;
  const at = document.activeElement as HTMLElement | null;
  const typing = !!at && (at.tagName === "TEXTAREA" || at.isContentEditable || (at.tagName === "INPUT" && !["checkbox", "radio", "button", "submit"].includes((at as HTMLInputElement).type)));
  return typing || document.querySelector('[role="dialog"][aria-modal="true"]') !== null;
}

export function NewVersion() {
  const loaded = useRef<string | null>(null);
  const { data: running } = useData(api.version());
  if (running?.commit && loaded.current === null) loaded.current = running.commit;
  // The version now deployed, once it is not the one this page loaded: "" when the service names none.
  const newer = running?.commit && running.commit !== loaded.current ? running.version ?? "" : null;
  const where = useLocation();

  // A quiet line in the header for a few seconds: no box over the page, nothing to close.
  const [updated, setUpdated] = useState<string | null>(null);
  useEffect(() => {
    const version = reloadedFor();
    if (!version) return;
    setUpdated(version);
    const timer = setTimeout(() => setUpdated(null), SAID_MS);
    return () => clearTimeout(timer);
  }, []);

  // The new console loads by itself, with nothing to press, as soon as loading it would cost the operator
  // nothing: no unsaved edit, no field being typed in, no dialog open. Until then it looks again every few
  // seconds, and when the operator moves to another page.
  const now = useNow(newer !== null, RETRY_MS);
  // Whether the reload has been asked for: once is enough while the page goes.
  const reloading = useRef(false);
  const go = useCallback(() => {
    if (newer === null || reloading.current || document.hidden || busy()) return;
    reloading.current = true;
    reloadBySelf(newer);
  }, [newer]);
  useEffect(go, [go, where.key, now]);

  if (!updated) return null;
  return (
    <Text size="xs" c="teal" fw={500} role="status" data-testid="updated-note">
      {updated === "new" ? "Updated just now" : `Updated to version ${updated}`}
    </Text>
  );
}
