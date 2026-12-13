import { sending, sends, taken, type Given } from "../../commands";

// What a sysadmin does with a System health problem from its card's buttons, each as a command (see
// goals/goalCommands.ts). Each takes the problem's signature, which its card gives. The Health page's card and
// the needs list run these, so each send is named here and nowhere else (commands.test.ts).

const problem = (given: Given) => taken(given, "problem");

export const HEALTH = {
  file_issue: {
    ...sending("health.file_issue", { label: "File an issue for the System health problem", short: "File issue" }, "Files the System health problem as an issue in its tracker.", ["problem"], sends("fileProblem", (given) => [problem(given)])),
    admin: true,
  },
  // Its button says File and fix it while the problem has no issue, as the planner names it (health/store.py).
  fix: {
    ...sending("health.fix", { label: "Start a goal that fixes the System health problem", short: "Fix it" }, "Starts a goal that fixes the System health problem, on its issue.", ["problem"], sends("fixProblem", (given) => [problem(given)])),
    admin: true,
  },
};
