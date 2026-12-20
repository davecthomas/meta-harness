import { sending, sends, taken, type Given } from "../../commands";

// What a sysadmin does with a System health problem from its card's buttons, each as a command (see
// goals/goalCommands.ts). Each takes the problem's signature, which its card gives. The Health page's card and
// the needs list run these, so each send is named here and nowhere else (commands.test.ts).

const problem = (given: Given) => taken(given, "problem");

export const HEALTH = {
  file_issue: {
    ...sending("health.file_issue", { label: "File an issue for the System health problem", short: "File issue" }, "Files the System health problem as an issue in its tracker.", ["problem"], sends("fileProblem", (given) => [problem(given)])),
    area: "health",
  },
  // On a filed problem that waits for a sysadmin: its issue gets System health's label, so the self-healing goal fixes
  // it. With no goal watching the label, the page that pressed it opens New goal with the Self-healing system card.
  send: {
    ...sending("health.send", { label: "Send the System health problem to the self-healing goal", short: "Send to the self-healing goal" }, "Gives the System health problem's issue its label, so the self-healing goal fixes it.", ["problem"], sends("sendProblem", (given) => [problem(given)])),
    area: "health",
  },
};
