import { ApiError } from "./client";

// What a person reads for an error, and what the error said of itself. This file imports no component, so the
// store (data.ts) and the components that draw a failure (ReadFailed, ErrorAlert, Failed) all use it without an
// import cycle. Pages import these through components/ReadFailed.

export const UNREACHED = "Muxxy could not be reached. Try again.";

// What a person reads for an error: an API error's detail (the server keeps its remedy sentence whole), and for
// any other error a fixed sentence. The message of such an error is drawn under Details: by ErrorAlert, by
// Failed for a send, and by ReadFailed for a read.
export const errorText = (err: unknown): string => (err instanceof ApiError ? err.detail : UNREACHED);

// What an error that is no API answer says of itself, for a page to show under Details beside the fixed sentence.
export const errorMore = (err: unknown): string => (err instanceof ApiError ? "" : err instanceof Error ? err.message : String(err ?? ""));
