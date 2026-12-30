import type { GoalMove, GoalStanding, Stage } from "../../api";
import type { Need } from "./needActions";

// Which part of a goal's page draws each need, so each need's buttons show there once. The needs come from the one
// list (needsYou.ts); this says only where on the goal's page a need is drawn. Several parts drew the same need:
// a goal that stopped after Improve showed "Plan this document" in its header, its Document review section and the
// planner's Needs you. needOwners.test.ts draws the page's parts and fails when a need shows twice.
//   standing  the line at the top of the page (GoalStanding.tsx): what Muxxy does now and what comes next, with the
//             buttons of a goal that stopped after a stage, and the button of the one need its standing names (the
//             merge of the pull request that fixes its document, a plan that waits for its owner)
//   document  the Document review section (DocumentReview.tsx): a review or a fix that waits on a decision about the
//             document, and a question the review asks
//   planner   the planner's Needs you (PlannerUpdates.tsx): every other need
export type NeedOwner = "standing" | "document" | "planner";

const OWNERS: Record<string, NeedOwner> = {
  improve_document: "standing",
  plan_document: "standing",
  build_plan: "standing",
  review_document: "document",
  answer_document: "document",
  improve_again: "document",
};

// The part of the goal's page that draws a need, by its action.
export function drawnBy(action: string | null | undefined): NeedOwner {
  return OWNERS[action ?? ""] ?? "planner";
}

// The part of the goal's page that draws this need: the line at the top for the need the goal's standing names
// (planner/goal_standing.py), matched by its key, else the part its action gives it (drawnBy).
export function ownerOf(need: Pick<Need, "action" | "key">, standing: Pick<GoalStanding, "need"> | null | undefined): NeedOwner {
  const named = standing?.need;
  if (named && (need.key ? need.key === named.key : need.action === named.action)) return "standing";
  return drawnBy(need.action);
}

// The goal moves (the header's buttons, planner/goal_moves.py) that a need drawn on the page already offers: the
// header leaves them out while the need is listed, so the buttons show once. A goal whose needs are not read yet
// keeps them in the header.
const COVERS: Record<string, GoalMove[]> = {
  improve_document: ["improve_document", "plan_document", "plan_build_document"],
  plan_document: ["plan_document", "plan_build_document"],
  build_plan: ["build"],
};

// The goal's moves the header shows: those no listed need offers.
export function headerMoves(moves: readonly GoalMove[], needs: readonly Pick<Need, "action">[]): GoalMove[] {
  const covered = new Set(needs.flatMap((need) => COVERS[need.action ?? ""] ?? []));
  return moves.filter((move) => !covered.has(move));
}

// A need that offers a button for each later stop of a goal that stopped after a stage (planner/stages.py _offers).
export type StopsNeed = Need & { stops?: Stage[] };

// The later stops a need offers, one button each; null for a need from a planner that serves none, which offers its
// one button.
export function stopsOf(need: Need): Stage[] | null {
  const stops = (need as StopsNeed).stops;
  return Array.isArray(stops) ? stops : null;
}

// The plan's own actions that a listed need already offers as a button: the plan panel leaves them out while the
// need is listed, so the button shows once.
const OFFERS: Record<string, string[]> = { fix_plan: ["replan"] };

// Whether a listed need already offers this plan action, so no other part of the page draws it again.
export function offeredByNeed(needs: readonly Pick<Need, "action">[], planAction: string): boolean {
  return needs.some((need) => (OFFERS[need.action ?? ""] ?? []).includes(planAction));
}
