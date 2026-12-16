// Created by the meta-harness in run t-985626e1477c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { pageCommand, type Command } from "../../../commands";

// The Stuck follow-ups page has no entry in the navigation: the Issue trackers configuration links to it. Its
// command names the two sends of each row's buttons.
export const commands: Command[] = [
  pageCommand({ label: "Stuck follow-ups", to: "/trackers/stuck-follow-ups", names: ["moveFollowUp", "closeFollowUp"] }),
];
