import { Fragment, type ReactNode } from "react";
import { Text } from "@mantine/core";
import type { Goal, IssueLink as Issue } from "../../api";
import { IssueLink, PrLink } from "../../components/ui";
import { refLabel } from "../trackers/refs";
import { goalTypeWords } from "./SpecField";
import { SpecLink } from "./SpecView";

// The goal as its own page reads it, with its issues.
type Shown = Goal & { issues?: Issue[] };

// A piece of the heading. name: what the goal works on, which keeps its own case and links to it where it can.
type Piece = { text: string; name?: ReactNode };

// How many picked issues the heading names before it counts the rest.
const NAMED_ISSUES = 3;

// Joined as "a and b" or "a, b and c".
function joined(items: Piece[][]): Piece[] {
  return items.flatMap((item, i) => [...(i === 0 ? [] : [{ text: i === items.length - 1 ? " and " : ", " }]), ...item]);
}

const label = (name: string): Piece => ({ text: name, name });

// The issues a goal was made of: the ones with its label, the ones picked by hand, and the ones assigned to Muxxy.
// Picked ones a goal still waits to take are named too.
function issues(goal: Shown): Piece[] {
  const source = goal.source ?? [];
  const items: Piece[][] = goal.label ? [[{ text: "issues labeled " }, label(goal.label)]] : [];
  if (source.includes("picked issues") || !goal.label) {
    const taken = (goal.issues ?? []).filter((issue) => issue.picked).map((issue) => issue.ref);
    const refs = taken.length ? taken : goal.start_after_pending ?? [];
    items.push(...refs.slice(0, NAMED_ISSUES).map((ref) => [{ text: refLabel(ref), name: <IssueLink issueRef={ref} size="xs" /> }]));
    if (refs.length > NAMED_ISSUES) items.push([{ text: `${refs.length - NAMED_ISSUES} more` }]);
    else if (!refs.length && source.includes("picked issues")) items.push([{ text: "picked issues" }]);
  }
  if (source.includes("assigned issues")) items.push([{ text: "issues assigned to Muxxy" }]);
  return joined(items);
}

// What the goal works on, by name. Empty when the goal's row names nothing, so the heading says its general words.
function subject(goal: Shown): Piece[] {
  switch (goal.type) {
    case "spec":
      return goal.spec ? [{ text: goal.spec.name, name: <SpecLink goalId={goal.id} spec={goal.spec} size="xs" /> }] : [];
    case "pull_request":
      return goal.pull_request ? [{ text: `PR #${goal.pull_request.replace(/\/$/, "").split("/").pop()}`, name: <PrLink url={goal.pull_request} size="xs" named /> }] : [];
    case "watch":
      return goal.label ? [{ text: "the label " }, label(goal.label)] : [];
    case "self_healing":
      return goal.label ? [{ text: ", watching the label " }, label(goal.label)] : [];
    case "issues":
      return issues(goal);
    default:
      return [];
  }
}

// The heading's words: what the goal does and the document, label, issues or pull request it does it to. A goal with
// no type this console knows, as from an older planner during a deploy, says what it was created from.
function pieces(goal: Shown): Piece[] {
  const words = goal.type ? goalTypeWords(goal.type, goal.stop, goal.stages) : null;
  if (words) {
    const named = subject(goal);
    const rest = named.length ? named : words.what ? [{ text: words.what }] : [];
    return [{ text: ` - ${words.does}${rest.length && !rest[0].text.startsWith(",") ? " " : ""}` }, ...rest];
  }
  const sources = (goal.source ?? []).map((x) => x.trim()).filter(Boolean);
  return sources.length ? [{ text: " - Created from " }, ...joined(sources.map((x) => [label(x)]))] : [];
}

// The small heading over a goal's description. Named "Goal summary", so it is told apart from the narrative under it.
export function GoalHeading({ goal }: { goal: Shown }) {
  const found = pieces(goal);
  return (
    <Text
      size="xs"
      fw={650}
      c="dimmed"
      tt="uppercase"
      data-testid="goal-summary-heading"
      title={found.length ? "Goal summary" + found.map((piece) => piece.text).join("") : undefined}
      style={{ letterSpacing: 0.4, overflowWrap: "anywhere" }}
    >
      Goal summary
      {found.map((piece, i) => (piece.name ? <span key={i} style={{ textTransform: "none" }}>{piece.name}</span> : <Fragment key={i}>{piece.text}</Fragment>))}
    </Text>
  );
}
