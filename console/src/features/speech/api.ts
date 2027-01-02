import { read, send } from "../../client";

// Whether a microphone records, and which keys turn it on (GET /v1/me/speech).
export interface Speech {
  // Whether a press records: the user has a key for a provider with speech to text.
  enabled: boolean;
  // The providers with speech to text, and whether the user has each one's key.
  providers: { provider: string; name: string; set: boolean }[];
  // The longest recording taken, in seconds.
  max_seconds: number;
}

// Whether this person can talk with Muxxy, and what turns it on (GET /v1/me/talk).
export interface Talk {
  // Whether a press starts a conversation: a model is chosen, and the person has a key for its provider.
  enabled: boolean;
  // Whether a model is chosen for the job "Talk with Muxxy". With none, nobody can talk.
  chosen: boolean;
  // The provider the chosen model runs on, and whether the person has its key.
  providers: { provider: string; name: string; set: boolean }[];
}

// One thing Muxxy understood in a conversation: what kind of thing it was, what it was about, and how it ended. It
// holds none of the person's words.
export interface TalkLine {
  at: string;
  kind: "question" | "change" | "page" | "form" | "stop" | "reply";
  // What it was about in a few words, such as "Goal" or "Your goals", without the title.
  subject: string;
  // The goal or the task it was about, "" for neither.
  about_kind: string;
  about_id: string;
  about_title: string;
  ended: "ran" | "asked" | "refused" | "failed" | "answered" | "unclear" | "missed";
  // Why it did not happen, "" when it did.
  reason: string;
  // All of it in one sentence, as the open conversation shows it.
  says: string;
}

// What Muxxy understood in the person's own conversations, newest first, each with its lines in order
// (GET /v1/me/talk/log).
export interface TalkLog {
  conversations: { conversation: string; lines: TalkLine[] }[];
}

// The speech feature's reads and sends; src/api.ts spreads them into `api`.
export const speechApi = {
  // A key set or removed changes the person's account, and the model chosen for the job is the deployment's
  // configuration.
  talk: () => read<Talk>("/v1/me/talk", { on: ["account", "config"] }),
  // No event names a line of a conversation. The page that holds the conversation hears of each one on its socket, and
  // the section that shows the log reads it then (UnderstoodSection.tsx).
  talkLog: () => read<TalkLog>("/v1/me/talk/log", { on: [] }),
  // A key set or removed changes the person's account, in this tab or another. The providers with speech to text
  // and the longest recording are the deployment's configuration.
  speech: () => read<Speech>("/v1/me/speech", { on: ["account", "config"] }),
  // What a recording says, as text. It changes nothing a page shows.
  speechHeard: (audio: Blob) =>
    send<{ text: string }>("/v1/me/speech", { method: "POST", body: audio, headers: { "Content-Type": audio.type || "audio/webm" } }),
};
