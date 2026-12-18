// Created by the meta-harness in run t-5f6f9e6d59ca:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { read } from "../../client";

// A project's pick-up state, from GET /v1/trackers/{scheme}/pickup. no_status: the tracker has no statuses, so an
// open issue is ready. unset: the project has statuses and nobody chose its pick-up status. chosen: `status` is
// the status an issue must be in. said: with unset, what the tracker says of it.
export interface Pickup {
  state: "no_status" | "unset" | "chosen";
  status: string;
  said: string;
}

export const setupApi = {
  // A sysadmin's choice of pick-up status changes no event the console hears, so no change makes it out of date.
  pickup: (scheme: string, project: string) =>
    read<Pickup>(`/v1/trackers/${encodeURIComponent(scheme)}/pickup?project=${encodeURIComponent(project)}`, { on: [] }),
};
