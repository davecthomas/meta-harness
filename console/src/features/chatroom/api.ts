import { query, read, send, shows } from "../../client";
import type { CallProvenance } from "../../toolCalls";

export type PostKind = "message" | "insight" | "proposal";
export type Kind = PostKind | "decision";
export type Verdict = "accept" | "decline";
export interface Agent {
  seat: number;
  name: string;
  voice: string;
  skill?: string;
}

interface Balance {
  limit_usd: number | string;
  remaining_usd: number | string;
  resets_at: string;
}

export interface Room {
  revision: number;
  categories: string[];
  repos?: { repo_id: string; repo_name: string }[];
  agents_available: boolean;
  setup_failed?: boolean;
  activity?: "no_run" | "waiting" | "no_report" | "pending" | "quiet" | "unanswered" | "failed" | "unverified" | "answered" | null;
  enabled: boolean;
  generation: number;
  agents: Agent[];
  tasks: { id: string; repo: string; title: string }[];
  model: string | null;
  // The models the ADR agent tries, in order.
  decision_model?: string | null;
  day: Balance;
  month: Balance;
  next_check: string | null;
  problem: string | null;
}

export interface Pair {
  first_id: string;
  second_id: string;
  second_repo_id: string;
  second_repo_name: string;
  stopped_at: string | null;
}

export interface Entry {
  id: string;
  seq: number;
  at: string;
  repo_id: string;
  repo_name: string;
  root_id: string;
  parent_id: string | null;
  kind: Kind;
  text: string;
  evidence: string;
  alternative: string;
  why: string;
  subject: string | null;
  opening_line?: string;
  category: string | null;
  topic: string | null;
  verdict: Verdict | null;
  verdict_choices: Verdict[];
  state: "open" | "settled" | "accepted" | "declined" | null;
  proposal_id: string | null;
  replaces_id: string | null;
  replaced_by: string | null;
  seat: number | null;
  ask: number | null;
  pair: Pair | null;
  reply_state: string | null;
  // The agent who answers, once it is known.
  reply_seat?: number | null;
  task_id: string | null;
  source_role: "planner" | "plan reviewer" | "document reviewer" | "worker" | "reviewer" | null;
  note_type: string | null;
  // What the ADR agent wrote for this decision beside what stands and why, and its ID in the repo's ADR. Null for a
  // decision its owner typed, or one that is only in this room.
  title?: string | null;
  rule?: string | null;
  decision_id?: string | null;
  // The model call that wrote the post; null for a person's, and when it is not known.
  provenance?: CallProvenance | null;
  source?: {
    run_id?: string;
    task?: string;
    model?: string;
    at?: string;
    goal_id?: string;
    issue?: string;
    files?: string[];
    findings?: string[];
    // The model call of the run behind the record the post cites.
    provenance?: CallProvenance;
  };
}

export interface Page {
  entries: Entry[];
  proposal?: Entry;
  before: number | null;
  through: number;
  newer_count: number;
  thread_seq: number;
  revision: number;
}

export interface Filters {
  view: "discussions" | "log";
  repo_id?: string;
  category?: string;
  kind?: Kind;
  words?: string;
  thread_of?: string;
}

export interface CleanupThread extends Pick<Entry, "root_id" | "repo_name" | "at" | "kind" | "text" | "why" | "alternative"> {
  subject: string;
  seen: number;
  posts: number;
  personal: boolean;
  decision: boolean;
  draft: string;
  second_repo_name: string | null;
}

// What a deletion names a thread by. One that changed since is kept.
export type ThreadVersion = Pick<CleanupThread, "root_id" | "seen" | "draft" | "personal" | "decision">;

interface Post {
  repo: string;
  kind: PostKind;
  text: string;
  parent_id?: string;
  subject?: string;
  topic?: string;
  category?: string;
  evidence?: string;
  alternative?: string;
  why?: string;
  replaces_id?: string;
  // The author of the parent post answers if it's an agent. Otherwise the room picks one.
  ask_any?: boolean;
}

// A decision people made for a repo.
export interface Made {
  id: string;
  title: string;
  decided_at: string;
}

// What the ADR agent wrote for one post.
export interface Written {
  id: string;
  view: "ready" | "settle" | "decided";
  // What to settle first, for that view alone.
  question: string | null;
  title: string;
  stands: string;
  why: string;
  rule: string;
  // The heading of the rules file the rule goes under, or empty.
  heading: string;
  points: string[];
  // What says it already: a decision, or a line of the rules file.
  said_by: { decision?: Made; line?: string } | null;
  // What it goes against. replaced: the proposal takes that decision's place already.
  decisions: (Made & { replaced: boolean })[];
  lines: { number: number; text: string }[];
  file: string;
  // No coding task has read the repo's rules file yet, so the ADR agent wrote without it.
  unread: boolean;
  provenance?: CallProvenance | null;
}

// The decision form of one post.
export interface DecisionDraft {
  // Why the ADR agent can't write, and what to do. Null when it can.
  problem: string | null;
  // The models an ask tries, in order.
  model: string;
  // Whether the viewer may add a decision to the repo, and the name of its rules file.
  adds: boolean;
  file: string;
  draft: Written | null;
  writing: boolean;
  // Why the last ask gave nothing.
  failed: string | null;
}

// One decision that waits for its owner's approval, with the thread it came from.
export interface Offer {
  // The thread's first post.
  entry: Entry;
  posts: number;
  // The ADR agent is writing the decision, and `draft` is null until it has.
  writing: boolean;
  draft: Written | null;
  // Whether the viewer may add a decision to the repo, and the name of its rules file.
  adds: boolean;
  file: string;
  // The last post of the thread the draft was written for. A save sends it back.
  seen: number;
  thread: ThreadVersion;
}

// A decision names the ADR agent's draft, or has its owner's own words.
export type Ruling = { seen: number } & (
  | { verdict: Verdict; text: string; why: string }
  | { draft: string; add: boolean; replaces: string[]; lines: number[] }
);

const base = "/v1/chatroom";
const on = ["chatroom"] as const;
const changes = [{ kinds: on }];
const decisionChanges = [...changes, { kinds: ["decision"] as const }];
const room = () => read<Room>(`${base}/room`, { on: ["chatroom", "account", "config"] });
const setting = { changes, shows: shows(room(), (answer: Room) => answer) };
const of = (entry: string) => `${base}/entries/${encodeURIComponent(entry)}`;
const draft = (entry: string) => read<DecisionDraft>(`${of(entry)}/draft`, { on: ["chatroom", "account", "config"] });
const post = (body: object) => ({ method: "POST", body: JSON.stringify(body) });

export const chatroomApi = {
  chatRoom: room,
  chatOffers: (repo_id?: string) => read<{ offers: Offer[]; revision: number }>(`${base}/offers${query({ repo_id })}`, { on: ["chatroom", "account", "config"] }),
  chatCleanup: (repo_id?: string) => read<{ threads: CleanupThread[] }>(`${base}/cleanup${query({ repo_id })}`, { on }),
  deleteChatThreads: (threads: ThreadVersion[]) =>
    send<{ deleted: string[] }>(`${base}/cleanup`, post({ threads, confirm: true }), { changes: decisionChanges }),
  chatEntries: (filters: Filters, through?: number, before?: number) => {
    const { view, repo_id, category, kind, thread_of } = filters;
    const page = { view, repo_id, category, kind, thread_of, through, before };
    const words = filters.words?.trim().toLowerCase().replace(/\s+/g, " ");
    return words
      ? read<Page>(`${base}/search`, { on }, undefined, { ...page, words })
      : read<Page>(`${base}/entries${query(page)}`, { on });
  },
  postChatEntry: (entry: Post, request_id: string) =>
    send<Entry>(`${base}/entries`, post({ ...entry, request_id }), { changes }),
  chatDraft: draft,
  askAdrAgent: (entry: string, note: string, model: string, request_id: string) =>
    send<DecisionDraft>(`${of(entry)}/draft`, post({ note, model, request_id }), { changes, shows: shows(draft(entry), (answer: DecisionDraft) => answer) }),
  decideInChat: (entry: string, ruling: Ruling, request_id: string) =>
    send<{ decision: Entry; affected: Entry[] }>(`${of(entry)}/decision`, post({ ...ruling, request_id }), { changes: decisionChanges }),
  setChatAgents: (generation: number, model: string | null, request_id: string) =>
    send<Room>(`${base}/agents`, { method: "PUT", body: JSON.stringify(model ? { enabled: true, generation, model, request_id } : { enabled: false, generation }) }, setting),
  retryChatSetup: (generation: number, request_id: string) =>
    send<Room>(`${base}/agents/retry`, post({ generation, request_id }), setting),
  compareChatInsights: (first_id: string, second_id: string, request_id: string) =>
    send<Entry>(`${base}/comparisons`, post({ first_id, second_id, request_id }), { changes }),
  stopChatComparison: (root: string) =>
    send<Entry>(`${base}/comparisons/${encodeURIComponent(root)}/stop`, { method: "POST" }, { changes }),
};
