import { Text } from "@mantine/core";
import { ApiError } from "../client";

// What a section shows when it could not read what it lists: that it failed, why, and what to do. A section
// never shows its empty state, or nothing at all, for a read that failed: "none" must mean there are none.
export function ReadFailed({ what, error, retries }: { what: string; error: string; retries?: string }) {
  return (
    <Text size="sm" c="red" mb="sm" role="alert" data-testid="read-failed">
      Could not read {what}: {error.replace(/\.$/, "")}. {retries ?? "Reload the page to try again."}
    </Text>
  );
}

export const UNREACHED = "Muxxy could not be reached. Try again.";

// What a person reads for an error: an API error's detail (the server keeps its remedy sentence whole), and for
// any other error a fixed sentence. The message of such an error is drawn by ErrorAlert under Details.
export const errorText = (err: unknown): string => (err instanceof ApiError ? err.detail : UNREACHED);
