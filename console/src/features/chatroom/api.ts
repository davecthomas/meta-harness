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
  activity?: "no_run" | "waiting" | "no_report" | "pending" | "quiet" | "failed" | "unverified" | "answered" | null;
  enabled: boolean;
  generation: number;
  agents: Agent[];
  tasks: { id: string; repo: string; title: string }[];
  model: string | null;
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
  ask?: number;
  // One reply from any agent.
  ask_any?: boolean;
}

interface Decision {
  verdict: Verdict;
  text: string;
  why: string;
  seen: number;
}

const base = "/v1/chatroom";
const on = ["chatroom"] as const;
const changes = [{ kinds: on }];
const room = () => read<Room>(`${base}/room`, { on: ["chatroom", "account", "config"] });
const setting = { changes, shows: shows(room(), (answer: Room) => answer) };
const post = (body: object) => ({ method: "POST", body: JSON.stringify(body) });

export const chatroomApi = {
  chatRoom: room,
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
  decideChatProposal: (id: string, decision: Decision, request_id: string) =>
    send<{ decision: Entry; affected: Entry[] }>(`${base}/proposals/${encodeURIComponent(id)}/decision`, post({ ...decision, request_id }), { changes }),
  setChatAgents: (generation: number, model: string | null, request_id: string) =>
    send<Room>(`${base}/agents`, { method: "PUT", body: JSON.stringify(model ? { enabled: true, generation, model, request_id } : { enabled: false, generation }) }, setting),
  retryChatSetup: (generation: number, request_id: string) =>
    send<Room>(`${base}/agents/retry`, post({ generation, request_id }), setting),
  compareChatInsights: (first_id: string, second_id: string, request_id: string) =>
    send<Entry>(`${base}/comparisons`, post({ first_id, second_id, request_id }), { changes }),
  stopChatComparison: (root: string) =>
    send<Entry>(`${base}/comparisons/${encodeURIComponent(root)}/stop`, { method: "POST" }, { changes }),
};
