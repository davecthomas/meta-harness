import { Box, Text } from "@mantine/core";
import type { Read } from "../client";
import { READ_AGAIN_MS, READS_AGAIN } from "../data";
import { errorText } from "../errorText";
import { Details } from "./Said";

// What a section shows when it could not read what it lists: that it failed, why, and what to do. A section
// never shows its empty state, or nothing at all, for a read that failed: "none" must mean there are none.
// more: what the error said of itself (the read's `more`), one click away under Details, as a failed send shows it.
// retries: what happens next, when it is not the store's own next read (READS_AGAIN, or retriesOf for a read with
// a pace of its own).
export function ReadFailed({ what, error, more, retries, stale }: { what: string; error: string; more?: string; retries?: string; stale?: boolean }) {
  return (
    <Box mb="sm" role="alert" data-testid="read-failed">
      <Text size="sm" c="red">
        Could not read {what}: {openText(error)}. {stale && "The last result may be out of date. "}{retries ?? READS_AGAIN}
      </Text>
      {more && <Details>{more}</Details>}
    </Box>
  );
}

// When the page reads a failed read again, in the store's words. The store reads it again READ_AGAIN_MS after it
// failed, and a read with a pace of its own is read on that pace all the while (data.ts `retime`), so a pace
// faster than that is the time to say. A read with none says READS_AGAIN.
export function retriesOf<T>(described: Read<T>): string {
  const every = described.about.every?.ms ?? 0;
  if (!every || every >= READ_AGAIN_MS) return READS_AGAIN;
  const seconds = Math.max(1, Math.round(every / 1000));
  return `The page tries again in ${seconds} ${seconds === 1 ? "second" : "seconds"}.`;
}

export { UNREACHED, errorText, errorMore } from "../errorText";

// A reason with no final period, for a sentence that goes on after it.
export const openText = (text: string): string => text.replace(/\.$/, "").replace(/\. Try again$/, "");

// The error's text with no final period, for a sentence that goes on after it.
export const errorOpen = (err: unknown): string => openText(errorText(err));
