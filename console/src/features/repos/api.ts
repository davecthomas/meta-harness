import { ApiError, query, read } from "../../client";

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
  goals: { id: string; title: string; status?: string }[];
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

// A pull request on the Activity tab: the one a task opened, with its review and fix runs.
export interface PullRequestCell {
  task_id: string;
  latest_run_id: string | null;
  title: string;
  repo: string;
  pr_url: string;
  opened_at: string;
  state: "in_review" | "waiting" | "blocked" | "left_open" | "merged" | "closed";
  state_at: string;
  fix_rounds: number;
}

// A repo on the Activity tab. contributed_at: when one of its pull requests was last opened, fixed, merged or
// closed. left_out: how many of its older pull requests prs leaves out.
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

// days: the days with activity. states: how many of the repo's pull requests are in each state, past the newest
// few hundred prs holds.
export interface RepoActivity {
  repo: string;
  contributed_at: string;
  total: number;
  left_out: number;
  days: ActivityDay[];
  states: Record<"blocked" | "waiting" | "in_review" | "left_open" | "merged" | "closed" | "held", number>;
}

// GET /v1/activity: the pull requests with a contribution in one calendar year, oldest first, each repo's newest
// few hundred, and their repos, the most recent contribution first. year: the year asked for; first_year: the
// year of the oldest task with a pull request the caller may see.
export interface PullRequests {
  days: number;
  year: number;
  first_year: number;
  total: number;
  left_out: number;
  repos: RepoActivity[];
  prs: PullRequestCell[];
}

export const reposApi = {
  pullRequests: (year: number) =>
    read<PullRequests>("/v1/activity" + query({ year, tz: Intl.DateTimeFormat().resolvedOptions().timeZone }), { on: ["task", "repo", "goal"] }, (found: PullRequests) => {
      // During a deploy, a planner from before this tab answers with no repos, or with the last days and no year.
      // Shown as it is, that would say there are no pull requests, or show another year's, so it is a failed read.
      if (!Array.isArray(found?.repos) || found.repos.some((r) => !r.states) || found.year !== year) throw new ApiError(502, "Muxxy is being updated");
      return found;
    }),
  reposHealth: () => read<ReposHealth>("/v1/repos/health", { on: ["repo"] }),
};
