// Created by the meta-harness in run t-985626e1477c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { read, send, shows } from "../../../client";
import { refInPath } from "../refs";

// An open follow-up issue Muxxy filed that is not in its project's pick-up status.
export interface StuckFollowUp {
  ref: string;
  title: string;
  // Where a person reads the issue; null when its tracker gives no address.
  url: string | null;
  status: string;
  filed_at: string | null;
  pickup_status: string;
}

// GET /v1/trackers/stuck-follow-ups. unread: how many issues the tracker would not answer for, so the list may
// be missing some.
export interface StuckFollowUps {
  issues: StuckFollowUp[];
  unread: number;
}

const without = (ref: string) => (_answer: { ref: string }, shown: StuckFollowUps | null): StuckFollowUps | null =>
  shown && { ...shown, issues: shown.issues.filter((issue) => issue.ref !== ref) };

export const stuckFollowUpsApi = {
  // The tracker holds each issue's status and no event of Muxxy's names a change made there, so the page reads
  // again when it opens and after each send, which shows its answer at once.
  stuckFollowUps: () => read<StuckFollowUps>("/v1/trackers/stuck-follow-ups", { on: ["issue", "config"] }),
  // Each answer is that the issue left the list, which every part showing it shows at once.
  moveFollowUp: (ref: string) =>
    send<{ ref: string; moved: boolean }>(`/v1/trackers/stuck-follow-ups/${refInPath(ref)}/ready`, { method: "POST" }, { changes: [{ kinds: ["issue"] }], shows: shows(stuckFollowUpsApi.stuckFollowUps(), without(ref)) }),
  closeFollowUp: (ref: string) =>
    send<{ ref: string; closed: boolean }>(`/v1/trackers/stuck-follow-ups/${refInPath(ref)}/close`, { method: "POST" }, { changes: [{ kinds: ["issue"] }], shows: shows(stuckFollowUpsApi.stuckFollowUps(), without(ref)) }),
};
