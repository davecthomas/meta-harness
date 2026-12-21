// How a change to Muxxy's own repo that waits for a person reads: on its task's page (ChangeApproval.tsx), on the
// task's timeline (path.ts) and in a Muxxy dev's trust record (features/admin/TrustRecord.tsx).

// Why it was held, by the reason the gate gave (planner/change_authors.py Standing.need).
const WHYS: Record<string, string> = {
  new_dev: "New dev",
  not_trusted: "Not trusted yet",
  spot_check: "Spot check",
  protected_file: "Protected file",
  sysadmin_goal: "In a sysadmin's goal",
  unknown_author: "Unknown author",
  outside_push: "Pushed outside Muxxy",
};

// The reason as a page names it; one with no name here as it is, so a new one is never hidden.
export const whyHeld = (why: string | null | undefined): string => (why ? WHYS[why] ?? why.replace(/_/g, " ") : "");

// Who may approve it, by what the change needs (said.py approvers), and "" while the service does not say.
export const approvers = (needs: string | null | undefined): string => (needs === "trusted" ? "A sysadmin or a trusted Muxxy dev" : needs ? "A sysadmin" : "");
