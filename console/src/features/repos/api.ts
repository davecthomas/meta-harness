import type { GoalShown } from "../../api";
import { ApiError, query, read } from "../../client";
import { viewerZone } from "../../display";
import type { CallProvenance } from "../../toolCalls";

// One thing people decided about a repo, from GET /v1/repo-decisions (planner/decisions.py). `rule` is its line for the
// repo's rules file, and `place` says where that line is. waiting: no pull request has it yet, and every run is still
// given it. replaced: another decision took this one's place.
export interface RepoDecision {
  id: string;
  title: string;
  stands: string;
  why: string;
  rule: string;
  heading: string;
  lines: string[];
  decided_by: string;
  decided_at: string;
  place: "waiting" | "pull_request" | "in_file" | "taken_out" | "replaced";
  // The pull request that has the rule. Empty in any other place, or when its task could not be read.
  pr_url: string;
  replaces: { id: string; title: string }[];
  replaced_by: { id: string; title: string } | null;
  // The model call that wrote it, or null when none is known.
  provenance: CallProvenance | null;
  // The post in Agent Chat it was made from. Empty unless the viewer made the decision.
  post: string;
}

// A repo's decisions, newest first. file: the rules file it uses, AGENTS.md or CLAUDE.md.
export interface RepoDecisions {
  repo: string;
  file: string;
  decisions: RepoDecision[];
}

// One repo's health, from GET /v1/repos/health: how its base stands, how long its checks usually take and which
// were re-run for failing by chance, the work there, what went live last, and its settings.
export interface RepoHealth {
  repo: string;
  registered: boolean;
  default_checks: string[];
  deploy_check: string;
  // True when no setting names the deploy job and Muxxy found it among the default branch's GitHub checks.
  deploy_check_found?: boolean;
  base: {
    // stopped: every check that did not pass stopped before it finished where the code is not to blame, and none
    // failed. Only failing counts as failing (planner/repo_health.py).
    state: "passing" | "failing" | "stopped";
    commit: string;
    checks: { command: string; passed: boolean; on: "sandbox" | "code_host" }[];
    failing: string[];
    // The checks that stopped, apart from those that failed, each with the server's sentence for how. Absent from an
    // older planner.
    stopped?: { command: string; said: string }[];
    goal_id: string;
    // The goal whose task ran the failing check, by its title.
    found_by: string;
  } | null;
  // The outside system that was down when the base's checks failed; null when none was. A base held this way
  // asks nothing of anyone: its checks run again once the system is back.
  held_by?: string | null;
  // The fix for a failing base: asked of its goal's operator, or a task under way.
  fix: { asked: boolean; goal_id: string; ref: string; task_id: string; open: boolean } | null;
  usual_seconds: number | null;
  reruns: { check: string; times: number }[];
  // Each open goal in the repo, with when it started and how it ended, so its status reads as everywhere (goalStatus).
  goals: ({ id: string; title: string; status?: string } & Partial<Omit<GoalShown, "status">>)[];
  tasks: number;
  pulls: number;
  live: { task_id: string; title: string; at: string; deploy_check: string } | null;
  // The deploy job's run on the default branch's newest commit, whoever merged it: what last went live. stopped: it
  // did not finish, which is no failure of the change it deploys.
  deployed?: { check: string; state: "passed" | "failed" | "stopped" | "running"; at: string; url: string; sha: string; title: string } | null;
  // How many of its security alerts were filed as issues.
  alerts?: number;
}

export interface ReposHealth {
  repos: RepoHealth[];
  // How many repos' base fails its checks. A base whose checks only stopped is not counted.
  failing: number;
}

// A repo on the Activity tab. contributed_at: when one of its pull requests was last opened, fixed, merged or
// closed.
// One day of a repo's activity, dated in the viewer's zone. Only days with activity are listed.
export interface ActivityDay {
  date: string;
  pushes: number;
  opened: number;
  merged: number;
  closed: number;
  reviews: number;
  goals_met: number;
}

// days: the days with activity.
export interface RepoActivity {
  repo: string;
  contributed_at: string;
  total: number;
  days: ActivityDay[];
}

// GET /v1/activity: the repos with a pull request that has a contribution in one calendar year, the most recent
// contribution first. year: the year asked for; first_year: the
// year of the oldest task with a pull request the caller may see.
export interface PullRequests {
  days: number;
  year: number;
  first_year: number;
  total: number;
  repos: RepoActivity[];
  // A newer answer is being built, and the store reads it a moment later (data.ts). Merged pull requests say it too.
  renewing?: boolean;
}

// GET /v1/activity/merged: the pull requests Muxxy has merged, in every repo and all time. The buckets run from the
// day the first one merged (from) to today (to), a day, a week or a month each by how long that is. Each repo has
// its count in each bucket, the repos most merged first.
export interface MergedPullRequests {
  total: number;
  bucket: "day" | "week" | "month";
  from: string;
  to: string;
  buckets: string[];
  repos: { repo: string; total: number; merged: number[] }[];
  renewing?: boolean;
}

export const reposApi = {
  pullRequests: (year: number, mine = false) =>
    read<PullRequests>("/v1/activity" + query({ year, tz: viewerZone(), mine: mine ? "true" : undefined }), { on: ["task", "repo", "goal"] }, (found: PullRequests) => {
      // During a deploy, a planner from before this tab answers with no repos, or with the last days and no year.
      // Shown as it is, that would say there are no pull requests, or show another year's, so it is a failed read.
      if (!Array.isArray(found?.repos) || found.repos.some((r) => !r.days) || found.year !== year) throw new ApiError(502, "Muxxy is being updated");
      return found;
    }),
  // mine: only the goals the asker owns (a sysadmin's Only mine); the read sends it only when on.
  // A merge is a task's event, so a change of a task reads it again.
  merged: (mine = false) =>
    read<MergedPullRequests>("/v1/activity/merged" + query({ tz: viewerZone(), mine: mine ? "true" : undefined }), { on: ["task"] }, (found: MergedPullRequests) => {
      // During a deploy, a planner from before this read answers with something else: a failed read, not a chart of nothing.
      if (!Array.isArray(found?.repos) || !Array.isArray(found?.buckets)) throw new ApiError(502, "Muxxy is being updated");
      return found;
    }),
  reposHealth: () => read<ReposHealth>("/v1/repos/health", { on: ["repo"] }),
  // What people decided about each repo the viewer can read, for the ADR tab. replaced: with the replaced ones.
  decisions: (replaced = false) =>
    read<RepoDecisions[]>("/v1/repo-decisions" + query({ replaced: replaced ? "true" : undefined }), { on: ["decision"] }, (found: { repos: RepoDecisions[] }) => found.repos),
};
