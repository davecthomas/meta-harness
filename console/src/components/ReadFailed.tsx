import { Box, Text } from "@mantine/core";
import { READS_AGAIN } from "../data";
import { errorText } from "../errorText";
import { Details } from "./Said";

// What a section shows when it could not read what it lists: that it failed, why, and what to do. A section
// never shows its empty state, or nothing at all, for a read that failed: "none" must mean there are none.
// more: what the error said of itself (the read's `more`), one click away under Details, as a failed send shows it.
// retries: what happens next, when it is not the store's own next read (READS_AGAIN).
export function ReadFailed({ what, error, more, retries }: { what: string; error: string; more?: string; retries?: string }) {
  return (
    <Box mb="sm" role="alert" data-testid="read-failed">
      <Text size="sm" c="red">
        Could not read {what}: {error.replace(/\.$/, "")}. {retries ?? READS_AGAIN}
      </Text>
      {more && <Details>{more}</Details>}
    </Box>
  );
}

export { UNREACHED, errorText, errorMore } from "../errorText";

// A reason with no final period, for a sentence that goes on after it.
export const openText = (text: string): string => text.replace(/\.$/, "").replace(/\. Try again$/, "");

// The error's text with no final period, for a sentence that goes on after it.
export const errorOpen = (err: unknown): string => openText(errorText(err));
