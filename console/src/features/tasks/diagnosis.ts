import { moneyText } from "../../money";

// What went wrong with a task, for a developer: what happened in a sentence, why, and what to do about it.
// The control plane records a failure as one line of text (a task's status_reason); this reads that line and
// says the same thing plainly, with the fix. The recorded line stays available as `detail`, cleaned of the
// wrappers each layer added, for when the reader needs the exact error.

// What the reader can do from where the message is shown.
//   retry        send the task back to the queue
//   retry_more   the same, with a higher spend limit, since the last one was used up
//   task         open the task: its runs, its review, its budget hold
//   config       open Configuration
//   issue        open the issue on GitHub, to edit it
export type Remedy = "retry" | "retry_more" | "task" | "config" | "issue";

export interface Diagnosis {
  // The kind of failure: tasks that failed the same way share it, so a list can group them.
  kind: string;
  // What happened, as a short sentence with no period: "The run could not start".
  summary: string;
  // Why, in a sentence or two.
  cause: string;
  // What to do about it, as an instruction.
  fix: string;
  remedies: Remedy[];
  // The recorded error, without the wrappers around it.
  detail: string;
}

export interface Failure {
  status: string | null;
  reason: string | null;
  // "budget" while a running task is held for budget.
  waitingOn?: string | null;
  // Why the planner refused the issue, when it did.
  refused?: string | null;
}

// The wrappers the workflow and Temporal put around the error that matters.
function unwrap(reason: string): string {
  let text = reason.trim();
  text = text.replace(/^TaskFailed:\s*/, "");
  text = text.replace(/^run \d+ on \S+ ended for good:\s*/, "");
  text = text.replace(/^run_harness failed \((\w+)\):\s*(?:\1:\s*)?/, "");
  return text;
}

const usdText = (amount: string) => `$${Number(amount).toLocaleString("en-US", { minimumFractionDigits: 2 })}`;

interface Rule {
  kind: string;
  test: RegExp;
  write: (match: RegExpMatchArray, detail: string) => Omit<Diagnosis, "kind" | "detail">;
}

const CLEAN_CONFLICT = {
  summary: "The review passed, but the pull request conflicts with the branch it merges into",
  cause: "Resolving the conflict takes a fix round, and the task had used all of its fix rounds. The review itself passed.",
  fix: "Press Merge. Muxxy resolves the conflict first, then runs the checks and a new review. The pull request merges once that review is clean.",
  remedies: ["task", "retry"] as Remedy[],
};

// A task whose last review was clean and still ended unresolved: only a conflict with its base keeps a clean
// review from merging. Task records written before the workflow said so carry "used its N fix rounds".
export function cleanButConflicting(diagnosis: Diagnosis): Diagnosis {
  return { ...diagnosis, kind: "clean_conflict", ...CLEAN_CONFLICT };
}

// Checked in order: the first that matches the recorded reason wins.
const RULES: Rule[] = [
  {
    kind: "grant_spend_limit",
    test: /refused the run grant \(422\).*spend_limit_usd.*'input': '([0-9.]+)'/s,
    write: (m) => ({
      summary: "The task's run could not start: the HTTP Gateway refused its spend limit",
      cause: `The run asked for a ${usdText(m[1])} spend limit, and the HTTP Gateway allows at most $999,999.99. Under the track budget policy, Muxxy asked for one dollar too many. That bug is fixed. No model was called and nothing was spent.`,
      fix: "Retry the task. If it fails the same way, this Muxxy deployment is older than the fix. Ask an admin to check the last deploy.",
      remedies: ["retry"],
    }),
  },
  {
    kind: "grant_refused",
    test: /refused the run grant \((\d+)\)/,
    write: (m) => ({
      summary: "The task's run could not start: the HTTP Gateway refused it",
      cause: `The HTTP Gateway answered ${m[1]} when the run asked for permission to call a model, so no model was called. The recorded error says which field it refused.`,
      fix: "Check that the HTTP Gateway serves the engine and model set for the tier, then retry the task.",
      remedies: ["retry", "config"],
    }),
  },
  {
    kind: "config",
    test: /HarnessConfigError/,
    write: (_, detail) => ({
      summary: "The task's run could not start: a setting is wrong",
      cause: `The run service refused to start the run: ${detail.slice(0, 200)}`,
      fix: "Fix the setting the error names (a profile, a tier or the worker's environment), then retry the task.",
      remedies: ["config", "retry"],
    }),
  },
  {
    kind: "spend_limit",
    test: /spent its (\$[0-9.,]+) spend limit|spend_limit/,
    write: (m) => ({
      summary: `The task used up its ${m[1] ?? "spend limit"}`,
      cause: "Its runs together reached the task's spend limit before the work was finished. What they changed is on the task's page.",
      fix: "Retry with a higher spend limit, or split the issue into smaller ones if it is too large for one task.",
      remedies: ["retry_more", "task"],
    }),
  },
  {
    kind: "no_change",
    test: /pi changed nothing/,
    write: (_, detail) => {
      // A second model read the base branch and found the work missing: what it found is the thing to act on.
      const missing = detail.match(/the base branch does not have the work yet: (.+)$/s)?.[1]?.trim();
      return missing
        ? {
            summary: "The task's run changed no files, and the work is still not done",
            cause: `The agent ended its run without changing the repo. A second model then read the branch the task works from and found the work missing: ${missing}`,
            fix: "Say in the issue what to change, with the file when you know it, then retry. If the issue is too large, split it.",
            remedies: ["issue", "task", "retry"],
          }
        : {
            summary: "The task's run finished without changing any file",
            cause: "The agent ended its run without changing the repo, so there is no pull request. No second model checked whether the work is already done.",
            fix: "Read the run's last turn on the task's page. Close the issue if it is done; otherwise say in the issue what to change, then retry.",
            remedies: ["task", "issue", "retry"],
          };
    },
  },
  {
    kind: "limit",
    test: /\((turn_limit|time_limit|max_turns|max_minutes|timeout)\)|TimeoutError|timed out/i,
    write: () => ({
      summary: "The task's run stopped at its turn or time limit before it finished",
      cause: "The profile's turn or time limit ended the run before it finished. Nothing from the run was published.",
      fix: "Retry the task. If it stops again, the issue is too large for one run: split it, or raise the profile's max_turns or max_minutes.",
      remedies: ["retry", "config"],
    }),
  },
  {
    kind: "model",
    test: /every candidate failed|model_error|none of the \d+ attempts finished/,
    write: () => ({
      summary: "Every model tried for the task failed",
      cause: "Each model's run ended on a model or provider error, so there were no models left to try. The usual cause is a provider outage or a rate limit.",
      fix: "Retry the task once the provider answers again. If it keeps failing, check the HTTP Gateway's health on the Overview.",
      remedies: ["retry", "task"],
    }),
  },
  {
    kind: "infrastructure",
    test: /harness_error|server_shutdown|sandbox|worker|container/i,
    write: () => ({
      summary: "The sandbox or harness of the task's run stopped",
      cause: "The run ended on an infrastructure error (the sandbox, the harness server or a worker restart), not on the task's work.",
      fix: "Retry the task. If it fails again, its page links the warnings and errors logged for it.",
      remedies: ["retry", "task"],
    }),
  },
  {
    // The review passed, and the merge found the pull request conflicting with its base, with no fix round
    // left to resolve it: what is left is the conflict, not the review.
    kind: "clean_conflict",
    test: /came back clean.*conflicts with its base/,
    write: () => CLEAN_CONFLICT,
  },
  {
    kind: "fix_rounds",
    test: /used its (\d+) fix rounds/,
    write: (m) => ({
      summary: `The review still asked for changes after ${m[1]} fix rounds`,
      cause: "The pull request is open, and the findings from the last review are not fixed. Muxxy stops after that many fix rounds to limit what the task spends.",
      fix: "Read the last review on the task's page. Then merge the pull request as it is, retry for another set of rounds, or fix the findings on the branch yourself.",
      remedies: ["task", "retry"],
    }),
  },
  {
    kind: "no_verdict",
    test: /got no verdict|the review loop stopped/,
    write: () => ({
      summary: "A review run ended without a verdict",
      cause: "The pull request is open, but its review did not finish, so Muxxy does not know whether it can merge.",
      fix: "Retry to review it again, or review the pull request yourself on the task's page.",
      remedies: ["retry", "task"],
    }),
  },
];

const NO_CHECKS = /no ## Acceptance checks/;

// What is wrong with a goal's issue or a task, and what to do. Null when nothing is.
export function diagnose(failure: Failure): Diagnosis | null {
  if (failure.refused) {
    const noChecks = NO_CHECKS.test(failure.refused);
    return {
      kind: noChecks ? "refused_no_checks" : "refused",
      summary: noChecks ? "Not started: the issue names no acceptance checks" : "Not started: the Goal Planner refused the issue",
      cause: noChecks
        ? "A task needs commands that prove its work. The issue lists none, and the repo has no default checks in Configuration."
        : `The Goal Planner did not make a task for it: ${failure.refused}.`,
      fix: noChecks
        ? "Add an \"## Acceptance checks\" section to the issue with one command per line, or give the repo default checks in Configuration. Muxxy reads the issue again the next time it checks the goal's issues, and makes a task for it."
        : "Edit the issue to fix that. Muxxy reads it again the next time it checks the goal's issues.",
      remedies: noChecks ? ["issue", "config"] : ["issue"],
      detail: failure.refused,
    };
  }
  if (failure.waitingOn === "budget") {
    return {
      kind: "budget_hold",
      summary: "Paused: the task reached its spend limit",
      cause: "The run is paused and its work so far is kept. It continues as soon as it has more to spend.",
      fix: "Open the task and raise its spend limit to carry on, or end it there.",
      remedies: ["task"],
      detail: moneyText(failure.reason) ?? "",
    };
  }
  if (failure.status !== "failed" && failure.status !== "review_unresolved") return null;
  const recorded = failure.reason ?? "";
  const detail = moneyText(unwrap(recorded)) ?? "";
  for (const rule of RULES) {
    const match = recorded.match(rule.test);
    if (match) return { kind: rule.kind, detail, ...rule.write(match, detail) };
  }
  const unresolved = failure.status === "review_unresolved";
  return {
    kind: `other:${detail}`,
    summary: unresolved ? "The review loop ended without a clean review" : "The task failed",
    cause: detail ? `Muxxy recorded: ${detail.slice(0, 240)}` : "No reason was recorded.",
    fix: unresolved
      ? "Read the last review on the task's page, then merge, retry or fix it yourself."
      : "Open the task for its runs and their logs. Retry it once the cause is fixed.",
    remedies: ["task", "retry"],
    detail,
  };
}

// The diagnosis in one line, for a list with no room for more: what happened, then what to do.
export function oneLine(diagnosis: Diagnosis): string {
  return `${diagnosis.summary}. ${diagnosis.fix}`;
}
