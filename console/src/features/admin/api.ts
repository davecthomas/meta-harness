import { call, query } from "../../client";

// One log entry, as the Logs page shows it, with the whole Cloud Logging entry.
export interface LogEntry {
  time: string;
  service: string;
  severity: string;
  message: string;
  entry: Record<string, unknown>;
}

// One of the console's users, as the Users page shows it.
export interface ConsoleUser {
  email: string;
  role: "admin" | "user";
  status: "invited" | "active" | "deprovisioned";
  invited_by: string;
  // The first name Google gave at the user's last sign-in; none until they sign in after it was first kept.
  first_name?: string | null;
  invited_at: string;
  last_sign_in_at: string | null;
}

// One reviewer's row on the Reviewers page (GET /v1/reviewers).
export interface ReviewerRow {
  reviewer: string;
  rounds: number;
  findings: number;
  fixed: number;
  not_fixed: number;
  dismissed: number;
  never_judged: number;
  cost_usd: string;
}

// The admin feature's calls; src/api.ts spreads them into `api`.
export const adminApi = {
  logs: (params: { unit?: string; severity?: string; minutes?: number; q?: string }) =>
    call<{ entries: LogEntry[]; units: string[] }>("/v1/admin/logs" + query(params)),
  deploys: () =>
    call<{ version: string; commit: string | null; revision: string | null; project?: string | null; region?: string | null; zone?: string | null }>(
      "/v1/admin/deploys",
    ),
  // The console's users: list them, invite one, set a role, end one's access.
  users: () => call<{ users: ConsoleUser[] }>("/v1/admin/users").then((r) => r.users),
  // The email domains a user may be invited from: read them, or replace them (at least one).
  inviteDomains: () => call<{ domains: string[] }>("/v1/admin/invite-domains").then((r) => r.domains),
  setInviteDomains: (domains: string[]) =>
    call<{ domains: string[] }>("/v1/admin/invite-domains", { method: "PUT", body: JSON.stringify({ domains }) }).then((r) => r.domains),
  inviteUser: (email: string, role: string) => call<ConsoleUser>("/v1/admin/users", { method: "POST", body: JSON.stringify({ email, role }) }),
  setUserRole: (email: string, role: string) =>
    call<ConsoleUser>(`/v1/admin/users/${encodeURIComponent(email)}`, { method: "PATCH", body: JSON.stringify({ role }) }),
  deprovisionUser: (email: string) => call<ConsoleUser>(`/v1/admin/users/${encodeURIComponent(email)}`, { method: "DELETE" }),
  reviewers: (days: number) => call<{ since: string; until: string; reviewers: ReviewerRow[] }>("/v1/reviewers" + query({ days })),
  // The names of the checks on the newest commit of a repo's default branch: what its deploy check is picked from.
  repoChecks: (repo: string) => call<{ repo: string; checks: string[] }>(`/v1/repos/${repo}/checks`),
  reposAvailable: () => call<{ repos: { name: string; private: boolean }[]; install_urls: string[] }>("/v1/repos/available"),
};
