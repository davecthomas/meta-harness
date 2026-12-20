import { pageCommand, type Command } from "../../commands";

// Two parts of the Configuration page a sysadmin opens often, each at its own address. The page itself is a
// navigation entry, so it has a command already.
export const commands: Command[] = [
  pageCommand({ label: "Repositories", to: "/config?kind=repos", area: "repos" }),
  pageCommand({ label: "Issue trackers", to: "/config?kind=trackers", area: "trackers" }),
];
